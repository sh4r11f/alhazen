"""Validated configuration models.

Every model forbids unrecognized keys (``extra="forbid"``) so a typo in a
YAML file fails loudly at load time instead of silently falling back to a
default. Units are part of field names (``_px``, ``_cm``, ``_ms``, ``_hz``,
``_dva``) so a bare ``size`` or ``timeout`` is never ambiguous.

Durations are frames-first citizens: anywhere a duration is configured, it
may be given in milliseconds *or* in display frames (`Duration`), and is
resolved once against the measured refresh rate — never ad-hoc ``ms2fr``
arithmetic inside task code.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_serializer,
    model_validator,
)

from alhazen.config.command_keys import CommandBindings, compile_keymap
from alhazen.config.sections import section
from alhazen.errors import ConfigError


class Model(BaseModel):
    """Base for all config models: unknown keys are errors, values frozen
    after validation (a session's config must not drift mid-run — runtime
    parameter changes are events, not config mutations)."""

    model_config = ConfigDict(extra="forbid", frozen=True)


# How far below a half a frame count may land and still round up. A count is
# seconds divided by a period, and floating point puts an exact half a hair
# either side of it (0.5 s / (1/165 s) is 82.50000000000001 or
# 82.49999999999999, depending on how the period was computed), which would
# make the answer depend on arithmetic noise. A billionth of a frame is far
# below any real duration's resolution and far above that noise.
_HALF_FRAME_SLACK = 1e-9


def whole_frames(seconds: float, frame_period_s: float) -> int:
    """``seconds`` as whole display frames: the nearest, half a frame up.

    The one rounding in the library. ``Duration.n_frames`` uses it, and so
    does ``TrialContext.time_up``, which is how every timed phase decides
    when it ends — so a phase given ``Duration.seconds(hz)`` is on screen for
    exactly ``Duration.n_frames(hz)`` frames.

    Nearest, because the frame period is a *measured* refresh rate that is
    never exactly the nominal one: at 120.01 Hz, 600 ms is 72.006 frames,
    and rounding up would make it 73 where nearest keeps it 72; and because a
    jittered duration rounded to the nearest frame stays centred where it was
    drawn. Half up, because an exact half is equally near both counts and the
    longer one is never short of what was asked (at 165 Hz every odd multiple
    of 100 ms is an exact half). docs/architecture.md §2.3 has the reasoning.

    Raises ValueError for a duration that is not a finite number of seconds
    >= 0, or a period that is not a finite number > 0: either would silently
    give a frame count that means nothing, and a NaN would end no phase ever.
    """
    if not (math.isfinite(seconds) and seconds >= 0):
        raise ValueError(f"a duration is a finite number of seconds >= 0, got {seconds!r}")
    if not (math.isfinite(frame_period_s) and frame_period_s > 0):
        raise ValueError(
            f"a frame period is a finite number of seconds > 0, got {frame_period_s!r}"
        )
    return math.floor(seconds / frame_period_s + 0.5 + _HALF_FRAME_SLACK)


class Duration(Model):
    """A duration expressed in exactly one of milliseconds or display frames.

    ``frames`` is exact by construction; ``ms`` is resolved to the nearest
    whole frame, half a frame up (``whole_frames``), when frame counts are
    needed. Both resolutions require the display's *measured* refresh rate,
    so they happen at session build time, not at config load time.

    Every duration is shown under Timing on the Run page (``section``).
    """

    model_config = ConfigDict(json_schema_extra=section("timing"))

    ms: float | None = Field(default=None, allow_inf_nan=False)
    frames: int | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> Duration:
        if (self.ms is None) == (self.frames is None):
            raise ValueError("give exactly one of 'ms' or 'frames'")
        if self.ms is not None and self.ms < 0:
            raise ValueError("ms must be >= 0")
        if self.frames is not None and self.frames < 0:
            raise ValueError("frames must be >= 0")
        return self

    def seconds(self, refresh_rate_hz: float) -> float:
        if self.ms is not None:
            return self.ms / 1000.0
        assert self.frames is not None
        return self.frames / refresh_rate_hz

    def n_frames(self, refresh_rate_hz: float) -> int:
        """Whole display frames. A millisecond duration rounds to the nearest
        frame, half a frame up, by ``whole_frames`` — the function every
        timed phase ends by — so every consumer of the same config agrees on
        the same frame count, a phase's frames on screen included.

        Before 2.5 an exact half rounded to the even count (Python's
        ``round``): at 165 Hz, 500 ms was 82 frames and 700 ms 116."""
        if self.frames is not None:
            return self.frames
        assert self.ms is not None
        return whole_frames(self.ms / 1000.0, 1.0 / refresh_rate_hz)


class Foreperiod(Model):
    """How long a wait before an event lasts, trial by trial: one value, or a
    draw from a stated distribution. All in seconds; the phase that uses it
    shows the draw to the nearest whole frame and records both the draw and
    what was shown (``task.phases.HoldFixation``).

    - ``fixed``: ``duration_s`` on every trial.
    - ``uniform``: uniform on ``[min_s, max_s]``. The chance the event comes
      in the next moment, given that it has not yet, rises through the wait.
    - ``exponential``: ``min_s`` plus an exponential with time constant
      ``mean_s``, never longer than ``max_s``. Below ``max_s`` the hazard is
      flat at ``1 / mean_s``: having waited tells the subject nothing about
      when the event will come. ``at_max`` says what happens to the draws the
      exponential puts past ``max_s``, and has no default because the two are
      different designs: ``"clip"`` shows them at ``max_s`` (the hazard stays
      exactly flat below ``max_s``, and a fraction ``exp(-(max_s - min_s) /
      mean_s)`` of trials last exactly ``max_s``); ``"redraw"`` renormalises
      the distribution on ``[min_s, max_s]`` (no pile at ``max_s``, and the
      hazard rises as ``max_s`` nears; nearly flat only while ``max_s - min_s``
      is several ``mean_s``). ``mean_s`` is the exponential's own mean, not
      the mean of what is shown: ``expected_s()`` gives that.
    - ``list``: one of ``values_s``, each equally likely, drawn independently
      on every trial (with replacement). A value listed twice is twice as
      likely.
    """

    kind: Literal["fixed", "uniform", "exponential", "list"]
    duration_s: float | None = Field(default=None, allow_inf_nan=False)
    min_s: float | None = Field(default=None, allow_inf_nan=False)
    max_s: float | None = Field(default=None, allow_inf_nan=False)
    mean_s: float | None = Field(default=None, allow_inf_nan=False)
    at_max: Literal["clip", "redraw"] | None = None
    values_s: tuple[float, ...] | None = None

    @model_validator(mode="after")
    def _says_what_it_is(self) -> Foreperiod:
        needs = {
            "fixed": {"duration_s"},
            "uniform": {"min_s", "max_s"},
            "exponential": {"min_s", "max_s", "mean_s", "at_max"},
            "list": {"values_s"},
        }[self.kind]
        every = ("duration_s", "min_s", "max_s", "mean_s", "at_max", "values_s")
        given = {name for name in every if getattr(self, name) is not None}
        if given != needs:
            missing, extra = sorted(needs - given), sorted(given - needs)
            parts = [f"needs {', '.join(missing)}"] if missing else []
            if extra:
                parts.append(f"does not read {', '.join(extra)}")
            raise ValueError(f"a {self.kind} foreperiod {' and '.join(parts)}")
        if self.kind == "fixed" and self.duration_s < 0:  # type: ignore[operator]
            raise ValueError("duration_s must be >= 0")
        if self.kind in ("uniform", "exponential"):
            assert self.min_s is not None and self.max_s is not None
            if self.min_s < 0:
                raise ValueError("min_s must be >= 0")
            if self.max_s < self.min_s:
                raise ValueError(f"max_s {self.max_s} is below min_s {self.min_s}")
        if self.kind == "exponential":
            assert self.mean_s is not None and self.max_s is not None and self.min_s is not None
            if self.mean_s <= 0:
                raise ValueError("mean_s must be > 0")
            if self.max_s <= self.min_s:
                raise ValueError("an exponential foreperiod needs max_s above min_s")
        if self.kind == "list":
            assert self.values_s is not None
            if not self.values_s:
                raise ValueError("values_s must hold at least one duration")
            if any(not (math.isfinite(v) and v >= 0) for v in self.values_s):
                raise ValueError("values_s must be finite durations >= 0")
        return self

    def sample(self, rng: Any) -> float:
        """One trial's foreperiod in seconds, drawn from ``rng`` (a NumPy
        Generator). ``fixed`` draws nothing."""
        if self.kind == "fixed":
            assert self.duration_s is not None
            return float(self.duration_s)
        if self.kind == "list":
            assert self.values_s is not None
            return float(self.values_s[int(rng.integers(len(self.values_s)))])
        assert self.min_s is not None and self.max_s is not None
        if self.kind == "uniform":
            if self.max_s == self.min_s:
                return float(self.min_s)
            return float(rng.uniform(self.min_s, self.max_s))
        assert self.mean_s is not None
        span = self.max_s - self.min_s
        if self.at_max == "clip":
            return float(self.min_s + min(float(rng.exponential(self.mean_s)), span))
        # Inverse CDF of the exponential renormalised on [0, span]: one
        # uniform draw per trial, whatever the cut-off.
        u = float(rng.uniform(0.0, 1.0))
        cut = -math.expm1(-span / self.mean_s)
        return float(self.min_s + min(-self.mean_s * math.log1p(-u * cut), span))

    def bounds_s(self) -> tuple[float, float]:
        """The shortest and longest value it can draw."""
        if self.kind == "fixed":
            assert self.duration_s is not None
            return self.duration_s, self.duration_s
        if self.kind == "list":
            assert self.values_s is not None
            return min(self.values_s), max(self.values_s)
        assert self.min_s is not None and self.max_s is not None
        return self.min_s, self.max_s

    def expected_s(self) -> float:
        """The mean of what it draws, before rounding to frames."""
        if self.kind == "fixed":
            assert self.duration_s is not None
            return self.duration_s
        if self.kind == "list":
            assert self.values_s is not None
            return sum(self.values_s) / len(self.values_s)
        assert self.min_s is not None and self.max_s is not None
        if self.kind == "uniform":
            return (self.min_s + self.max_s) / 2
        assert self.mean_s is not None
        span = self.max_s - self.min_s
        tail = math.exp(-span / self.mean_s)
        if self.at_max == "clip":
            return self.min_s + self.mean_s * (1 - tail)
        return self.min_s + self.mean_s - span * tail / (1 - tail)


# Where the inter-trial interval is counted from. "trial_end": the trial's
# TRIAL_END on the session clock, so the gap between trials is the interval
# whatever the bookkeeping after the trial took (a gap the bookkeeping
# outlasts is waited no further, and says so in the record).
# "after_bookkeeping": the wait starts once the row is written and the pay is
# done, so the gap is the interval plus that work; what every session did
# before the interval was recorded.
ITI_TIMED_FROM: tuple[str, ...] = ("trial_end", "after_bookkeeping")

# Which trials an error timeout follows. A trial the rig lost (dropped
# frames, a tracker that stopped), one the experimenter skipped and a pause
# never get one: none of those is the subject's error.
ERROR_TIMEOUT_AFTER: tuple[str, ...] = ("incorrect", "not_completed", "incorrect_or_not_completed")


class ErrorTimeout(Model):
    """Extra time added to the inter-trial interval after an error.

    ``after`` says what counts as one, and has no default: ``incorrect`` is
    a completed trial whose outcome is not a success (a wrong answer),
    ``not_completed`` a trial the subject did not finish (a fixation break, a
    response that never came), ``incorrect_or_not_completed`` both. Judged on
    what the subject did: a trial frame QA recycled is judged on the outcome
    it had before, and a trial lost to a device fault, skipped by the
    experimenter or paused is never an error.
    """

    duration: Duration
    after: Literal["incorrect", "not_completed", "incorrect_or_not_completed"]

    def applies(self, *, completed: bool, success: bool | None) -> bool:
        if not completed:
            return self.after in ("not_completed", "incorrect_or_not_completed")
        return success is False and self.after in ("incorrect", "incorrect_or_not_completed")


class MonitorConfig(Model):
    """One physical display: pixel grid, physical size, viewing distance."""

    width_px: int
    height_px: int
    width_cm: float
    distance_cm: float
    refresh_rate_hz: float
    screen_index: int = 0
    fullscreen: bool = True
    # The name this panel is registered under in PsychoPy's per-machine
    # monitor database (`alhazen monitor register`), which is also the name
    # Monitor Center and any other PsychoPy script on this machine look it up
    # by. Two rig configs sharing a name share one registration and overwrite
    # each other's geometry, so a rig loaded from a file is named after the
    # file (``load_rig``: `rig-lab.yaml` registers as `rig-lab`) unless the
    # file says otherwise. The default here is what a config built in code
    # gets.
    name: str = "alhazen"
    # How degrees and pixels convert (display/screen.py). "linear" is the
    # model every run so far used: one px_per_deg for the whole screen.
    # "tangent" is the exact flat-screen model, for placement and readback
    # alike. It is recorded with the run (this block is in the snapshot), so
    # analysis reads a run back with the model that placed its stimuli.
    visual_angle: Literal["linear", "tangent"] = "linear"

    @model_validator(mode="after")
    def _positive(self) -> MonitorConfig:
        for field in ("width_px", "height_px", "width_cm", "distance_cm", "refresh_rate_hz"):
            if getattr(self, field) <= 0:
                raise ValueError(f"{field} must be > 0")
        # The name becomes a file inside PsychoPy's monitor folder, so a path
        # separator in it would write somewhere else entirely, and surrounding
        # whitespace makes two names that look identical in a config file
        # resolve to two different monitors.
        if not self.name or self.name != self.name.strip():
            raise ValueError("monitor name must be non-empty and free of surrounding whitespace")
        if any(bad in self.name for bad in ("/", "\\")) or self.name in (".", ".."):
            raise ValueError(f"monitor name must be a plain name, not a path: {self.name!r}")
        return self


class FrameQAConfig(Model):
    """What to do about dropped frames.

    A frame is "dropped" when its measured interval exceeds the nominal frame
    period by more than ``tolerance`` frame periods (0.5 = halfway to the
    next vsync). Every policy records every interval in the frame log and
    counts each trial's drops; they differ in how the live session reacts:

    - ``log``: the per-trial drop line goes to the debug log only.
    - ``warn``: one warning line per trial that dropped frames.
    - ``mark_trial``: also count them on the trial record
      (``n_dropped_frames``, 0 for a clean trial) so an analysis can exclude
      or weight.
    - ``recycle_trial``: also end the trial as ``DROPPED_FRAMES`` — a reserved
      outcome with ``completed=False`` — when more than
      ``max_dropped_fraction`` of its frames were dropped, so the scheduler
      re-serves the condition exactly as it re-serves a fixation break. A
      fraction rather than a count because trials differ in length: three
      drops are a tenth of a 30-frame trial and a rounding error in a
      350-frame one. The trial's own outcome and the reason are kept on the
      record (``outcome_before_frame_qa``, ``frame_qa_reason``).
    - ``abort_run``: also raise ``FrameQAError`` once more than
      ``max_dropped_per_trial`` frames drop in one trial.

    **Set these thresholds from the frame log, not from what the policy
    did.** ``frames.csv`` holds every interval and whether it was over
    budget: that is the measurement. A recycle count, a run of aborts, the
    number of ``DROPPED_FRAMES`` rows — those are decisions made from the
    measurement under whatever thresholds were in force at the time, so
    tuning the thresholds from them tunes a number against itself. Read the
    intervals, decide what fraction of a trial's frames the design can
    tolerate, then write that here.

    ``recycle_trial`` has a floor under it: a display that is persistently
    bad would otherwise recycle every trial forever and the session would
    never end, with a subject in the chin rest. Once
    ``max_consecutive_recycles`` trials in a row have been recycled the run
    aborts with ``FrameQAError`` naming the display, because at that point
    the panel is not holding its refresh rate and no scheduler can fix that.

    A threshold the chosen policy never reads is a config error, not a
    default: ``max_dropped_per_trial: 3`` under ``mark_trial`` reads like a
    tolerance and does nothing, and a silent no-op in a rig file is exactly
    what this module exists to refuse.
    """

    policy: Literal["log", "warn", "mark_trial", "recycle_trial", "abort_run"] = "warn"
    tolerance: float = 0.5
    # abort_run only: how many dropped frames one trial may have before the
    # run stops.
    max_dropped_per_trial: int = 3
    # recycle_trial only: the fraction of a trial's frames that may drop
    # before the trial is recycled, and how many recycled trials in a row
    # turn "a bad trial" into "a bad display" and abort the run.
    max_dropped_fraction: float = 0.10
    max_consecutive_recycles: int = 5
    # What the two budgets above count. ``missed_refreshes``: refreshes that
    # passed with no new frame, as a fraction of the refreshes the trial
    # spanned, so a single stall of five frames is four. ``late_flips``: flips
    # that came later than the tolerance, as a fraction of the trial's flips,
    # so that stall is one; it is what both budgets counted before this key
    # existed, kept for a rig that set its thresholds in those terms. The
    # trial row carries both whichever is chosen (``n_missed_refreshes``,
    # ``n_dropped_frames``) and the longest interval
    # (``longest_frame_interval_s``).
    count: Literal["missed_refreshes", "late_flips"] = "missed_refreshes"

    @model_validator(mode="after")
    def _valid(self) -> FrameQAConfig:
        if not 0.0 < self.tolerance < 1.0:
            raise ValueError("tolerance must be in (0, 1) — fractions of one frame period")
        if self.max_dropped_per_trial < 0:
            raise ValueError("max_dropped_per_trial must be >= 0")
        if not 0.0 < self.max_dropped_fraction < 1.0:
            raise ValueError(
                "max_dropped_fraction must be in (0, 1) — a fraction of the trial's frames"
            )
        if self.max_consecutive_recycles < 1:
            raise ValueError("max_consecutive_recycles must be >= 1")
        # ``model_fields_set`` holds only the keys the YAML (or the caller)
        # actually supplied, so a default that does not apply stays silent
        # while a threshold someone typed under a policy that ignores it does
        # not — the same rule EyeTrackerConfig applies to backend-only fields.
        read_by = {
            "max_dropped_per_trial": "abort_run",
            "max_dropped_fraction": "recycle_trial",
            "max_consecutive_recycles": "recycle_trial",
        }
        for name, policy in read_by.items():
            if name in self.model_fields_set and self.policy != policy:
                raise ValueError(
                    f"{name} only applies under policy {policy!r}; under {self.policy!r} it "
                    f"would be ignored, and a threshold that does nothing is a config error. "
                    f"Remove it or change the policy."
                )
        return self


class PhotodiodeConfig(Model):
    """A luminance patch in one screen corner, flipped white on exactly the
    frames whose flip carries one of ``events``.

    That is the same flip the event's timestamp and its sync pulse mark, so a
    photodiode taped over the patch and a TTL line recorded on the same
    device measure the same instant — which is what makes the software
    timestamp auditable after the fact. ``events`` are the experiment's own
    declared event names, validated against its EventSchema at build time.
    """

    corner: Literal["tl", "tr", "bl", "br"] = "br"
    size_px: int = 60
    events: list[str] = []

    @model_validator(mode="after")
    def _valid(self) -> PhotodiodeConfig:
        if self.size_px <= 0:
            raise ValueError("size_px must be > 0")
        return self


class HighBitDepthConfig(Model):
    """A VIEWPixx high-bit-depth video mode for the session's window
    (display/bit_depth.py). Absent, the default, the window and its output
    are the ordinary ones.

    A mode that cannot be set up stops the launch: it never falls back to
    the ordinary window.
    """

    # M16: 16-bit greyscale. C48: 16 bits per gun at half the horizontal
    # resolution.
    mode: Literal["M16", "C48"]
    # The libdpx device whose video mode is set: DPxSelectDevice's name for
    # it, and with the default shader the name of its class in
    # pypixxlib.viewpixx. The DATAPixx3 is selected again after each step.
    device: str = "VIEWPixx"
    # The function that puts VPixx's PsychoPy shader on the window. None,
    # the default, is the route VPixx's M16 and C48 examples document:
    # pypixxlib.shaders.setUpShaderAndWindow(device, window), with
    # pypixxlib's own object for ``device``. A rig may instead name its own
    # adapter as "module:function", called as function(window, mode).
    shader: str | None = None
    # Optional "module:function" called as function(window) before the
    # window closes, for a shader that has something to undo.
    shader_teardown: str | None = None
    # What to do with the rig's gamma file. A gamma applied through the
    # graphics card's ramp scrambles the mode's bytes, so it cannot be
    # applied that way. "refuse" (the default) stops the launch when the rig
    # has a gamma file; "identity" runs on the identity ramp with the file
    # recorded as not applied, for a rig whose shader or task linearises.
    gamma: Literal["refuse", "identity"] = "refuse"

    @model_validator(mode="after")
    def _valid(self) -> HighBitDepthConfig:
        for name in ("shader", "shader_teardown"):
            entry = getattr(self, name)
            if entry is None:
                continue
            module, sep, function = entry.partition(":")
            if not sep or not module.strip() or not function.isidentifier():
                raise ValueError(f'{name} must be "module:function", got {entry!r}')
        if not self.device.strip():
            raise ValueError("device must name a VPixx device")
        return self


class DisplayConfig(Model):
    backend: Literal["psychopy", "simulated"] = "psychopy"
    frame_qa: FrameQAConfig = FrameQAConfig()
    # None = no patch drawn at all, which is the default. A rig with a
    # photodiode attached names the corner it is taped over and the events it
    # should mark.
    photodiode: PhotodiodeConfig | None = None
    # Warm-up flips before trial 1, used to measure the actual refresh rate.
    # The measured value is what frame math uses; a mismatch beyond
    # refresh_tolerance_hz versus the monitor's nominal rate is a loud error
    # (a 240 Hz panel silently running at 60 Hz invalidates every duration).
    warmup_flips: int = 30
    # After that short check, the frame period is measured over this many
    # flips (2 s at 120 Hz) and that period, with its spread, is the one the
    # session uses and session.json records (display_timing). 0 keeps the
    # short check's rate, as every session did before; the record says which.
    refresh_measurement_flips: int = Field(default=240, ge=0)
    refresh_tolerance_hz: float = 5.0
    # Sound a tone with trial feedback (task/phases TrialFeedback): a high
    # one for a good trial, a low one for a bad one. Off for a rig with no
    # audio, or a task whose feedback must be silent.
    feedback_beeps: bool = True
    # States of the display this rig will not run a session in: any of
    # "windowed", "compositor", "variable_refresh". Each is recorded in
    # session.json (display) either way; naming one here makes it an error
    # before trial 1 unless it is known to be off (display/record.py). Empty,
    # the default, refuses nothing.
    refuse: tuple[Literal["windowed", "compositor", "variable_refresh"], ...] = ()
    # Whether the panel's refresh follows the frames (G-Sync, FreeSync), as
    # set in the graphics driver. No portable query reports it, so the rig
    # says; None is "not stated" and is recorded as unknown.
    variable_refresh: Literal["on", "off"] | None = None
    # A VIEWPixx high-bit-depth mode (M16 or C48) for the session's window.
    # None, the default, leaves the window and its output as they were.
    high_bit_depth: HighBitDepthConfig | None = None


class LiveMonitorConfig(Model):
    """The local, between-trial live monitor in the browser.

    It is opt-in so existing rig files and unattended sessions never start a
    server unexpectedly.  Port zero asks the OS for an unused local port.
    """

    enabled: bool = False
    auto_open: bool = True
    port: int = 0
    # How many of the most recent trials and events each between-trial update
    # carries. Every update serialises what it sends, so sending the whole
    # history each time makes a session's publishing cost grow with the square
    # of its length — a 2000-trial session spends real time on it between
    # trials. Totals travel alongside, and the state saved at teardown is
    # always complete.
    max_rows: int = 1000
    # The two live streams the operator can also switch on the page, as each
    # session starts: the Trial view's gaze traces and the eye camera image.
    # A slow machine can start with either off; off means the session never
    # produces that stream (live_monitor/runtime.py, STREAMS), not that the
    # page hides it. Neither changes the stimulus, the trial logic, fixation,
    # calibration or what the tracker records. Separate from
    # eyetracker.camera_image, which turns the TRACKPixx3's image off at the
    # device for every reader.
    gaze_traces: bool = True
    camera: bool = True

    @model_validator(mode="after")
    def _valid(self) -> LiveMonitorConfig:
        if self.port != 0 and not 1024 <= self.port <= 65535:
            raise ValueError("live monitor port must be 0 or between 1024 and 65535")
        if self.max_rows < 1:
            raise ValueError("max_rows must be >= 1")
        return self


class DatabaseConfig(Model):
    """The queryable SQLite mirror of this rig's runs.

    ``artifact_max_bytes`` bounds what is copied *into* the database. Every
    file a run produced is recorded with its path, size and sha256 whatever
    its size — that is what makes it identifiable later — but a file over the
    cap keeps its bytes only where they already are, in the run directory,
    with a log line saying so. Without a cap an EyeLink EDF silently doubles
    a session's footprint, and a season of recording turns into a database
    nobody can move.
    """

    enabled: bool = True
    artifact_max_bytes: int = 10_000_000

    @model_validator(mode="after")
    def _valid(self) -> DatabaseConfig:
        if self.artifact_max_bytes < 0:
            raise ValueError("artifact_max_bytes must be >= 0 (0 stores no file contents)")
        return self


# Which fields on EyeTrackerConfig belong to which backend. A field set on
# the wrong backend is a config error, not a harmless extra: the experimenter
# who wrote it believes they configured something, and nothing at runtime
# would ever tell them otherwise. Fields absent from both maps are shared.
EYELINK_ONLY_FIELDS = ("host_ip", "edf_host_filename", "eyelink_read_variables")
VIEWPIXX_ONLY_FIELDS = (
    "species",
    "species_mismatch",
    "led_intensity",
    "camera_image",
    "iris_size_px",
    "pupil_threshold",
    "calibration_fixation_check",
    "calibration_fixation_tolerance_deg",
    "sample_time",
    "max_sample_age_ms",
    "recording_path",
    "camera_left_is",
    "calibration_max_fit_error_deg",
    "calibration_requires_reflection",
    "clear_search_limits",
)

# The TRACKPixx3's expected iris size, in camera px: from 1 up to the height of
# the camera image it is searched for in (512 px, pypixxlib's TPxGetEyeImage),
# since an iris cannot be larger than the image. The rig config, the backend
# and the live monitor server all check against these same bounds.
IRIS_SIZE_RANGE_PX = (1, 512)

# The TRACKPixx3 infrared illuminator, in its own levels. VPixx's TRACKPixx3
# device settings (docs.vpixx.com, LabMaestro, "Infrared Intensity") give the
# range per species optimization: 0-8 for humans, 0-15 for non-human
# primates, whose mode "should not be used with human participants". 0 turns
# the lamp off, which no session wants. LED_INTENSITY_RANGE is the human
# range, and the one in force everywhere unless BOTH the rig says ``species:
# nhp`` and the session's subject is declared a monkey (led_intensity_range).
LED_INTENSITY_RANGE = (1, 8)
LED_INTENSITY_RANGE_NHP = (1, 15)
# The task's ``subject_kind`` (task/subject_kind.py) the non-human-primate
# range is for. A string, not the enum: this module is below the task's.
NHP_SUBJECT_KIND = "monkey"


def led_intensity_rig_range(species: str | None) -> tuple[int, int]:
    """The IR illuminator levels a rig FILE of this ``species`` may write.

    What a file may say, not what a session may apply: a rig file does not
    know who will sit in front of it (led_intensity_range does).
    """
    return LED_INTENSITY_RANGE_NHP if species == "nhp" else LED_INTENSITY_RANGE


def led_intensity_range(species: str | None, subject_kind: str | None) -> tuple[int, int]:
    """The IR illuminator levels a session may put on the device.

    Above the human range only when the rig says ``species: nhp`` AND the
    session's subject is declared a monkey. A human, and a subject whose
    kind nobody declared, get the human range whatever the rig says.
    """
    if species == "nhp" and subject_kind == NHP_SUBJECT_KIND:
        return LED_INTENSITY_RANGE_NHP
    return LED_INTENSITY_RANGE


def ir_refusal(species: str | None, subject_kind: str | None, level: int | None) -> str | None:
    """Why this session may not put IR ``level`` on the device, or None when
    it may (or the rig asks for none)."""
    if level is None:
        return None
    low, high = led_intensity_range(species, subject_kind)
    if low <= level <= high:
        return None
    _, human_high = LED_INTENSITY_RANGE
    if level > human_high and level <= LED_INTENSITY_RANGE_NHP[1]:
        who = (
            f"the subject_kind is {subject_kind}"
            if subject_kind is not None
            else "the task declares no subject_kind"
        )
        rig = "the rig says species: nhp" if species == "nhp" else f"the rig's species is {species}"
        return (
            f"IR intensity {level} is above the human range (1-{human_high}) and is allowed "
            f"only when the rig says species: nhp and the task's subject_kind is "
            f"{NHP_SUBJECT_KIND}; here {rig} and {who}. Nothing was sent to the device."
        )
    return f"IR intensity must be a whole number in [{low}, {high}], got {level!r}"


# The TRACKPixx3 fixed pupil threshold, LabMaestro's "pupil black level
# threshold": the grey level under which the camera image may be pupil. 0 means
# automatic (the device chooses, its default; TPxDisableFixedPupilThreshold).
# VPixx documents no range for TPxSetFixedPupilThreshold(unsigned int); 255, the
# top of an 8-bit camera image, is an assumption, not a documented limit.
PUPIL_THRESHOLD_RANGE = (0, 255)

# Target layouts alhazen can lay out itself, for backends whose calibration
# it drives (viewpixx). The EyeLink accepts more of them, but its Host PC
# owns the grid, so alhazen never has to enumerate the positions.
SELF_DRIVEN_CALIBRATION_TYPES = ("HV5", "HV9", "HV13")
# The layout a viewpixx rig with `species: human` gets when it names none
# (EyeTrackerConfig._fill_in_the_sample_gap). Every other rig keeps HV5.
HUMAN_VIEWPIXX_CALIBRATION_TYPE = "HV13"
# The layouts the EyeLink Host PC accepts for its ``calibration_type``
# command. Checked at load time: the Host PC would otherwise report the bad
# name on its own screen, in another room, with the subject already seated.
EYELINK_CALIBRATION_TYPES = ("H3", "HV3", "HV5", "HV9", "HV13")

# Dropout detection: the fields only a tracker that streams samples to this
# machine reads. The stand-ins (mouse_sim, scripted) have no stream that could
# stop, so either field set on one of them would do nothing — a config error,
# like every other field the chosen backend ignores.
STREAMING_ONLY_FIELDS = ("max_sample_gap_ms", "max_consecutive_dropouts")
# Which eye a real tracker reads, and whether it tracks only that eye. Both
# real backends take them (the EyeLink only with monocular: _valid_eye_choice);
# a stand-in has one cursor or one replayed trajectory and no eyes to choose.
EYE_CHOICE_FIELDS = ("eye", "monocular")
# The calibration target: only a backend that draws one reads it.
TARGET_DRAWING_ONLY_FIELDS = ("calibration_target",)
# The live monitor's camera-setup opt-in: only a real tracker has camera
# actions that could be unverified.
CAMERA_SETUP_FIELDS = ("camera_bench_actions",)
# The fields each eye tracker backend has no use for. The simulated backends
# have no hardware fields at all, no eyes to choose, and stream nothing that
# could drop out. The mouse stand-in draws the calibration target; the
# scripted replay does not (TARGET_DRAWING_BACKENDS).
EYETRACKER_IGNORED_FIELDS: dict[str, tuple[str, ...]] = {
    "eyelink": VIEWPIXX_ONLY_FIELDS,
    "viewpixx": EYELINK_ONLY_FIELDS,
    "mouse_sim": EYELINK_ONLY_FIELDS
    + VIEWPIXX_ONLY_FIELDS
    + STREAMING_ONLY_FIELDS
    + EYE_CHOICE_FIELDS
    + CAMERA_SETUP_FIELDS,
    "scripted": EYELINK_ONLY_FIELDS
    + VIEWPIXX_ONLY_FIELDS
    + STREAMING_ONLY_FIELDS
    + TARGET_DRAWING_ONLY_FIELDS
    + EYE_CHOICE_FIELDS
    + CAMERA_SETUP_FIELDS,
}
# The layouts the mouse stand-in walks: it lays its grid out itself, as the
# viewpixx backend does, with the same positions (viewpixx.calibration_targets).
MOUSE_SIM_CALIBRATION_TYPES = SELF_DRIVEN_CALIBRATION_TYPES

# How long, in ms, a real tracker may go without delivering a new sample
# mid-trial before its recording is called dead (the tracker health check's
# stale-sample signal; docs/eye-tracker.md). Per backend, because the two
# live paths are different kinds of thing:
#
# - eyelink: link samples stream from the Host PC at its recording rate —
#   250 Hz at the slowest an EyeLink records, 2000 Hz at the fastest — so 50
#   ms is 12 to 100 samples missing in a row. Kept short on purpose: until the
#   check fires, the last sample is what the phases see (repeated, with the
#   same time), so the limit is also how long a dead recording can pass for
#   a still eye.
# - viewpixx: the backend's own reader thread polls the device over USB
#   every 4 ms, and on the rig one poll in five took 20-40 ms (viewpixx.py,
#   GazeReader). 100 ms is the age at which the backend already stopped
#   treating a report as a position before dropout detection existed.
DEFAULT_MAX_SAMPLE_GAP_MS = {"eyelink": 50.0, "viewpixx": 100.0}
# The shortest limit each backend accepts: long enough that ordinary
# delivery never looks like a dropout. eyelink: five samples at the slowest
# rate an EyeLink records at (250 Hz, 4 ms apart). viewpixx: past one slow
# USB read (40 ms at worst, measured on the rig) with room to spare.
#
# There is no sample rate in this config to check the limit against: the
# EyeLink's is set on its Host PC and the TRACKPixx3's by VPixx's own tools,
# and a rate written here that nothing sets or reads back would be a claim
# nobody checks. So the floor is the slowest delivery each backend can have.
MIN_SAMPLE_GAP_MS = {"eyelink": 20.0, "viewpixx": 50.0}
# The longest either accepts. Past a second, a trial whose tracker died has
# run that long on a frozen or missing gaze position before the check says
# so — long enough for a fixation phase to have ended it as the subject's
# failure already — so the check would no longer protect the subject.
MAX_SAMPLE_GAP_MS = 1000.0
# How many trials in a row the tracker may drop out on before the session
# pauses with a fault heading. Three: one dropout is a cable nudged, two in a
# row is suspicious, and at three the session would otherwise go on serving
# the same trial into a dead tracker, paying its fault reward every time.
DEFAULT_MAX_CONSECUTIVE_DROPOUTS = 3


# What the calibration target looks like and how it moves: two choices
# independent of each other and of the target layout (`calibration_type`),
# which they never change. docs/eye-tracker.md, "The calibration target".
CALIBRATION_APPEARANCES = ("standard", "images", "random_images")
CALIBRATION_MOTIONS = ("still", "pulse", "ring_shrink", "ring_knock")
# The backends that draw a calibration target at all: the two real trackers,
# and the mouse stand-in, whose calibration walks the same targets with
# nothing to fit (user decision, 2026-10-15) so a rehearsal shows the
# subject's screen the rig would. The scripted replay has no window to draw
# in, so a target configured on it would do nothing.
TARGET_DRAWING_BACKENDS = ("eyelink", "viewpixx", "mouse_sim")
# Bounds on the pulse. The rate stays at or below 2 Hz: a pulse is a slow
# swell that draws the eye, and anything faster starts to read as flicker
# (and nears the 3 Hz floor of the photosensitive range). The scale is a
# multiple of the still size, between half and twice it, and must actually
# change: a pulse from 1.0 to 1.0 is a still target, said as `motion: still`.
PULSE_RATE_RANGE_HZ = (0.1, 2.0)
PULSE_SCALE_RANGE = (0.5, 2.0)
MIN_PULSE_SWING = 0.05
# A picture's size, in degrees of visual angle, along its longer side when
# still. Up to 10 deg: a calibration target is something to fixate.
IMAGE_SIZE_RANGE_DVA = (0.1, 10.0)
STANDARD_TARGET_DIAMETER_PX = 24.0
STANDARD_TARGET_COLOR = "#000000"


class CalibrationPulseConfig(Model):
    """How a pulsating calibration target swells and shrinks.

    The target's size at time ``t`` after it appears is its still size times
    ``min_scale + (max_scale - min_scale) * (1 - cos(2*pi*rate_hz*t)) / 2``:
    it appears at ``min_scale``, reaches ``max_scale`` half a cycle later and
    returns smoothly, its centre never moving. Time is the session clock, not
    a frame count, so the rate is the same on a 60 Hz and a 240 Hz display.
    The defaults are Realtime RDK's (1 Hz, 1.0 to 1.4 times the size).
    """

    rate_hz: float = 1.0
    min_scale: float = 1.0
    max_scale: float = 1.4

    @model_validator(mode="after")
    def _valid(self) -> CalibrationPulseConfig:
        low, high = PULSE_RATE_RANGE_HZ
        if not (math.isfinite(self.rate_hz) and low <= self.rate_hz <= high):
            raise ValueError(
                f"calibration_target.pulse.rate_hz {self.rate_hz:g} must be in {low:g}-{high:g} "
                "Hz: a slow swell, not a flicker"
            )
        low, high = PULSE_SCALE_RANGE
        for name in ("min_scale", "max_scale"):
            value = getattr(self, name)
            if not (math.isfinite(value) and low <= value <= high):
                raise ValueError(
                    f"calibration_target.pulse.{name} {value:g} must be in {low:g}-{high:g} "
                    "(a multiple of the target's still size)"
                )
        if self.max_scale - self.min_scale < MIN_PULSE_SWING:
            raise ValueError(
                f"calibration_target.pulse: max_scale ({self.max_scale:g}) must exceed min_scale "
                f"({self.min_scale:g}) by at least {MIN_PULSE_SWING:g}; for a target that does "
                "not change size, set `motion: still`"
            )
        return self


# A ring drawn around the target (motion: ring_shrink, ring_knock). Its
# scales are multiples of the target's still size: 1 is a ring on the
# target's edge. The line's width is in degrees of visual angle, so it is the
# same thickness to the subject on any monitor at any distance.
RING_RATE_RANGE_HZ = (0.1, 5.0)
RING_SCALE_RANGE = (1.0, 6.0)
MIN_RING_SWING = 0.1
RING_LINE_RANGE_DVA = (0.02, 1.0)
RING_MOTIONS = ("ring_shrink", "ring_knock")


def _check_ring(block: str, rate_hz: float, line_width_dva: float) -> None:
    low, high = RING_RATE_RANGE_HZ
    if not (math.isfinite(rate_hz) and low <= rate_hz <= high):
        raise ValueError(
            f"calibration_target.{block}.rate_hz {rate_hz:g} must be in {low:g}-{high:g} Hz"
        )
    low, high = RING_LINE_RANGE_DVA
    if not (math.isfinite(line_width_dva) and low <= line_width_dva <= high):
        raise ValueError(
            f"calibration_target.{block}.line_width_dva {line_width_dva:g} must be in "
            f"{low:g}-{high:g} degrees: a thin outline"
        )


def _check_ring_scale(block: str, name: str, value: float) -> None:
    low, high = RING_SCALE_RANGE
    if not (math.isfinite(value) and low <= value <= high):
        raise ValueError(
            f"calibration_target.{block}.{name} {value:g} must be in {low:g}-{high:g} "
            "(a multiple of the target's size; 1 is the target's edge)"
        )


class CalibrationRingShrinkConfig(Model):
    """A thin ring that closes in on the target, again and again.

    The ring is an outline only, centred on the target, which is drawn as it
    is when still. Its diameter at time ``t`` after the target appears is the
    target's size times ``start_scale - (start_scale - end_scale) * frac(
    rate_hz * t)``: it appears at ``start_scale``, shrinks at a steady speed
    to ``end_scale`` and starts again from ``start_scale``. Time is the
    session clock, as the pulse's. The defaults are the legacy primate
    calibration's: from 2.5 times the target down to its edge, three times a
    second, a line 0.1 deg wide (4 px at 40 px per degree).
    """

    start_scale: float = 2.5
    end_scale: float = 1.0
    rate_hz: float = 3.0
    line_width_dva: float = 0.1

    @model_validator(mode="after")
    def _valid(self) -> CalibrationRingShrinkConfig:
        _check_ring("ring_shrink", self.rate_hz, self.line_width_dva)
        for name in ("start_scale", "end_scale"):
            _check_ring_scale("ring_shrink", name, getattr(self, name))
        if self.start_scale - self.end_scale < MIN_RING_SWING:
            raise ValueError(
                f"calibration_target.ring_shrink: start_scale ({self.start_scale:g}) must "
                f"exceed end_scale ({self.end_scale:g}) by at least {MIN_RING_SWING:g}"
            )
        return self


class CalibrationRingKnockConfig(Model):
    """A thin ring that swells out from the target's edge and comes back,
    with a knock each time it is back, until the target is fixated.

    The ring's diameter at time ``t`` after the target appears is the
    target's size times ``1 + (max_scale - 1) * (1 - cos(2*pi*rate_hz*t)) /
    2``: on the target's edge at onset, at ``max_scale`` half a cycle later,
    back on the edge at a whole cycle, where the knock sounds. ``knock`` off
    keeps the ring and plays nothing; ``knock_volume`` is 0 to 1. The ring
    and the knock stop for a target once gaze is seen on it or it is accepted
    (docs/eye-tracker.md says which, per tracker and procedure).
    """

    max_scale: float = 2.0
    rate_hz: float = 1.0
    line_width_dva: float = 0.1
    knock: bool = True
    knock_volume: float = Field(default=0.5, ge=0, le=1, allow_inf_nan=False)

    @model_validator(mode="after")
    def _valid(self) -> CalibrationRingKnockConfig:
        _check_ring("ring_knock", self.rate_hz, self.line_width_dva)
        _check_ring_scale("ring_knock", "max_scale", self.max_scale)
        if self.max_scale - 1.0 < MIN_RING_SWING:
            raise ValueError(
                f"calibration_target.ring_knock.max_scale ({self.max_scale:g}) must be at "
                f"least {1.0 + MIN_RING_SWING:g}: the ring starts on the target's edge"
            )
        return self


class CalibrationTargetConfig(Model):
    """What a calibration target looks like and how it moves.

    ``appearance``:

    - ``standard``: a disc with a hole. ``dot_size_px`` is its diameter
      before any pulse scaling, and ``dot_color`` is an sRGB hex color.
      The default is the original 24 px black target.
    - ``images``: the pictures named in ``images``, one per target shown, in
      the order listed (and round again). One name shows that picture every
      time.
    - ``random_images``: a random picture per target shown, from ``images``
      or, when that is empty, from all of alhazen's calibration pictures. The
      order is a shuffled deck dealt without replacement, re-shuffled when it
      runs out, never the same picture twice in a row (unless there is only
      one); it comes from the session seed's own stream (core/rng.py,
      ``calibration_target``), so it never shifts the trial order, and every
      target's picture is recorded with the calibration.

    ``image_size_dva`` is a picture's longer side when still; its aspect and
    transparency are kept. ``motion: pulse`` makes the target, standard or
    picture, swell and shrink about its centre (``pulse``); ``still`` keeps
    it the size it is. ``motion: ring_shrink`` and ``ring_knock`` leave the
    target as it is when still and draw a thin ring around it: one that
    closes in on it again and again (``ring_shrink``), or one that swells out
    from its edge and comes back with a knock, until the target is fixated
    (``ring_knock``). No choice changes where the targets go, how many there
    are, or how gaze is sampled and fitted.
    """

    appearance: Literal["standard", "images", "random_images"] = "standard"
    dot_size_px: float = Field(default=STANDARD_TARGET_DIAMETER_PX, gt=0, allow_inf_nan=False)
    dot_color: str = Field(default=STANDARD_TARGET_COLOR, pattern=r"^#[0-9a-fA-F]{6}$")
    images: tuple[str, ...] = ()
    image_size_dva: float = 2.5
    motion: Literal["still", "pulse", "ring_shrink", "ring_knock"] = "still"
    pulse: CalibrationPulseConfig = CalibrationPulseConfig()
    ring_shrink: CalibrationRingShrinkConfig = CalibrationRingShrinkConfig()
    ring_knock: CalibrationRingKnockConfig = CalibrationRingKnockConfig()

    @model_validator(mode="after")
    def _valid(self) -> CalibrationTargetConfig:
        from alhazen.config.calibration_images import image_names, unknown_names

        given = self.model_fields_set
        if self.appearance == "standard":
            ignored = sorted({"images", "image_size_dva"} & given)
            if ignored:
                raise ValueError(
                    f"calibration_target: the standard target ignores {', '.join(ignored)} — "
                    "remove it, or choose `appearance: images` or `random_images`"
                )
        else:
            # Full run snapshots include default fields for either appearance.
            ignored = [
                name
                for name, default in (
                    ("dot_color", STANDARD_TARGET_COLOR),
                    ("dot_size_px", STANDARD_TARGET_DIAMETER_PX),
                )
                if getattr(self, name) != default
            ]
            if ignored:
                raise ValueError(
                    f"calibration_target: pictures ignore {', '.join(ignored)} — "
                    "remove it, or choose `appearance: standard`"
                )
            low, high = IMAGE_SIZE_RANGE_DVA
            if not (math.isfinite(self.image_size_dva) and low <= self.image_size_dva <= high):
                raise ValueError(
                    f"calibration_target.image_size_dva {self.image_size_dva:g} must be in "
                    f"{low:g}-{high:g} degrees"
                )
            if self.appearance == "images" and not self.images:
                raise ValueError(
                    "calibration_target: `appearance: images` needs the pictures to show in "
                    "`images` (one or more names); for a random picture each time, use "
                    "`appearance: random_images`"
                )
            unknown = unknown_names(self.images)
            if unknown:
                raise ValueError(
                    f"calibration_target.images: {', '.join(map(repr, unknown))} "
                    f"{'is' if len(unknown) == 1 else 'are'} not among alhazen's calibration "
                    f"pictures; choose from {', '.join(image_names())}"
                )
            repeated = sorted({name for name in self.images if self.images.count(name) > 1})
            if repeated:
                raise ValueError(
                    f"calibration_target.images names {', '.join(repeated)} more than once"
                )
        if self.motion == "still" and "pulse" in given:
            raise ValueError(
                "calibration_target: a still target ignores `pulse` — remove it, or set "
                "`motion: pulse`"
            )
        # A block set to its defaults says nothing (a full run snapshot
        # carries every block); one that changes a motion not chosen is a
        # setting that would do nothing.
        for name, default in (
            ("ring_shrink", CalibrationRingShrinkConfig()),
            ("ring_knock", CalibrationRingKnockConfig()),
        ):
            if self.motion != name and getattr(self, name) != default:
                raise ValueError(
                    f"calibration_target: `{name}` is set but motion is {self.motion} — "
                    f"remove it, or set `motion: {name}`"
                )
        return self

    @property
    def is_standard_dot(self) -> bool:
        return (
            self.appearance == "standard"
            and self.dot_size_px == STANDARD_TARGET_DIAMETER_PX
            and self.dot_color == STANDARD_TARGET_COLOR
        )

    @property
    def is_default(self) -> bool:
        """The standard target, still: what every calibration drew before
        the choice existed."""
        return self.is_standard_dot and self.motion == "still"

    def describe(self) -> str:
        """In words, for a log line, a result and the live monitor."""
        if self.appearance == "standard":
            what = (
                "standard target"
                if self.is_standard_dot
                else f"{self.dot_size_px:g} px dot ({self.dot_color})"
            )
        elif self.appearance == "images":
            what = f"pictures {', '.join(self.images)} in turn ({self.image_size_dva:g} deg)"
        else:
            pool = f"{len(self.images)} chosen" if self.images else "all"
            what = f"random pictures from {pool} ({self.image_size_dva:g} deg)"
        if self.motion == "still":
            return f"{what}, still"
        if self.motion == "ring_shrink":
            s = self.ring_shrink
            return (
                f"{what}, with a ring shrinking {s.start_scale:g}-{s.end_scale:g}x at "
                f"{s.rate_hz:g} Hz"
            )
        if self.motion == "ring_knock":
            k = self.ring_knock
            knock = "a knock" if k.knock and k.knock_volume > 0 else "no knock"
            return (
                f"{what}, with a ring out to {k.max_scale:g}x and back at {k.rate_hz:g} Hz "
                f"and {knock}, until fixated"
            )
        p = self.pulse
        return f"{what}, pulsating {p.min_scale:g}-{p.max_scale:g}x at {p.rate_hz:g} Hz"


class EyeTrackerConfig(Model):
    """Which eye tracker this rig has, and how it is set up.

    Four backends, selected by ``backend``:

    - ``eyelink`` drives a real SR Research EyeLink over the tracker subnet,
      via a Host PC that writes its own EDF;
    - ``viewpixx`` drives a VPixx TRACKPixx3 inside the display chassis,
      which has no Host PC and streams into the DATAPixx3's own buffer;
    - ``mouse_sim`` fakes gaze with the mouse cursor on a machine with no
      tracker;
    - ``scripted`` is a deterministic replay double that only a test can
      supply a trajectory to — session build and ``check-rig`` both reject it
      (devices/eyetracker/__init__.py).

    Most fields belong to exactly one backend, and setting one that the
    chosen backend ignores is rejected below rather than quietly dropped.
    The shared ones describe the calibration procedure itself, which every
    backend runs the same way from the experimenter's side: a target grid of
    ``calibration_type`` layout covering ``calibration_area`` of the screen,
    walked by hand or automatically (``calibration_advance``), then checked
    (``validate_after_calibration``) against ``accuracy_max_deg``.
    """

    backend: Literal["eyelink", "viewpixx", "mouse_sim", "scripted"]
    host_ip: str = "100.1.1.1"  # EyeLink Host PC, on the isolated tracker subnet
    calibration_type: str = "HV5"  # target layout (5-point horizontal/vertical)
    calibration_area: float = 0.6  # fraction of the screen the target grid spans
    # How the calibration moves from one target to the next. "manual": the
    # experimenter watches the subject and presses SPACE to accept each
    # target — the safe default, because a target accepted while the subject
    # looked elsewhere fits the gaze model to the wrong point and every
    # sample in the session inherits the error. "auto": the tracker accepts a
    # target by itself once gaze has settled on it (the EyeLink's own
    # automatic calibration; alhazen's walk for the TRACKPixx3), for a
    # subject who cannot be waited on — an animal that will not hold a
    # fixation long enough for a hand on the keyboard to catch it.
    # Which task events' tracker messages say which trial they are in, their
    # number and their offset from the event's own time (the flip's, for an
    # event queued on a flip): devices/eyetracker/messages.py. On an EyeLink
    # the tag is written after the text
    # (``stim_on ## trial=7 event=12 offset_ms=3.412``), which changes what
    # an analysis or Data Viewer matching the text sees; a TRACKPixx3 keeps
    # the text and adds columns to its message file.
    # "auto": only messages alhazen names itself (the event's name
    # lowercased); a message the task's own message map supplies is sent
    # exactly as given. true: every message. false: none, as before the tag
    # existed. A message SR Research's tools read (TRIALID, TRIAL_RESULT,
    # "!V ...") is never tagged. An untagged message has only the time it
    # was written, not the flip's.
    message_tags: Literal["auto"] | bool = "auto"
    # When a task event's message is handed to the tracker. "inline", the
    # default: as the event is emitted, ahead of its sync pulse and its row.
    # "after_frame": an event queued on a flip is messaged once that flip's
    # sync marks and records are done. "thread": every message goes to a
    # worker thread; only for a tracker that says its messages may be sent
    # from one (not the EyeLink). The offset each message carries is read as
    # it is sent, so it stays true in every mode.
    message_delivery: Literal["inline", "after_frame", "thread"] = "inline"
    calibration_advance: Literal["manual", "auto"] = "manual"
    # The automated routine (``calibration_advance: auto``, or chosen for one
    # calibration on the live monitor): a target is accepted, and the next one
    # shown, once the eye has stayed on it this long. Counted after the first
    # ``calibration_auto_settle_ms``, which are ignored as the saccade to the
    # target. The EyeLink paces its own automatic calibration on the Host PC,
    # so these two apply to the walks alhazen draws (TRACKPixx3, mouse_sim,
    # validation and drift correction).
    # Bounded so a target can always be accepted: the fixation has to span
    # several display frames, and settle plus fixation has to fit well inside
    # the ten seconds a walk waits before recording a target as missed.
    calibration_auto_fixation_ms: float = Field(default=500.0, ge=100, le=5000, allow_inf_nan=False)
    calibration_auto_settle_ms: float = Field(default=500.0, ge=0, le=2000, allow_inf_nan=False)
    # The TRACKPixx3 walk's fixation check. A target is handed to the device
    # only once the eye has been on it: at least ``calibration_auto_settle_ms``
    # after it appeared (VPixx: no sooner than about 500 ms; their own demo
    # waits 950), and with the camera's raw eye vector steady for the 300 ms
    # before the sample — within ``calibration_fixation_tolerance_deg``, once
    # the walk has sampled enough targets to know what a degree is in raw
    # units. In the manual routine a SPACE pressed too early waits for the
    # fixation rather than sampling a saccade; in the automated one it is
    # required on top of the eye being in the camera image. Off restores the
    # walk that samples the instant the key is pressed.
    calibration_fixation_check: bool = True
    calibration_fixation_tolerance_deg: float = Field(default=1.0, gt=0, le=10, allow_inf_nan=False)
    # Run a validation right after every calibration that took — not one the
    # experimenter aborted, nor one the tracker itself called bad, since there
    # is nothing to measure against then: the same targets shown again, gaze
    # measured against them, and the errors reported on the live monitor. Off
    # only for a rig that validates some other way.
    validate_after_calibration: bool = True
    # The validation after a calibration waits for the operator's Validate
    # (V, or Validate on the live monitor) instead of starting by itself; its
    # targets then advance as the routine in force says (Automatically or By
    # hand). Trials still wait for it when validate_after_calibration is on:
    # at the request before trial 1 they start once it passes. Off restores
    # the validation that runs straight after the calibration.
    validation_on_command: bool = False

    @model_validator(mode="before")
    @classmethod
    def _eyelink_validation_default(cls, values: Any) -> Any:
        if isinstance(values, dict) and values.get("backend") == "eyelink":
            return {"validation_on_command": True, **values}
        return values

    # An EyeLink calibration opens on the camera image (as Show camera does),
    # so the eye can be checked before the first target; Resume starts the
    # targets. Off starts the targets at once, as before.
    calibration_opens_camera: bool = True
    # Run a validation when the operator reuses the previous calibration at
    # the request before trial 1, and hold trials until it passes or the
    # operator accepts it as it is (recorded). A reused model was fitted in
    # another run: whether it still measures this subject, seated now, is
    # what the validation answers. Off only for a rig that validates a
    # reuse some other way; the reuse is then recorded with no validation.
    validate_reused_calibration: bool = True
    # A calibration older than this many hours is not offered for reuse.
    # None (the default) sets no limit: the age is shown beside the request
    # and the operator decides.
    calibration_reuse_max_age_h: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    # Which physical tracker this is (a serial number, an asset label) and
    # how it tracks (say "pupil-CR, 1000 Hz"), as the lab names them. Free
    # text, compared exactly: a calibration recorded under another value of
    # either is not offered for reuse. None: not stated, and the request
    # says it could not be compared.
    device_id: str | None = None
    tracking_mode: str | None = None
    # A validation passes when its MEAN target error is at most
    # ``accuracy_max_deg`` degrees of visual angle and its WORST target is at
    # most ``accuracy_worst_max_deg`` — twice the mean limit when left out.
    # VPixx calls a calibration under 1 deg good; the worst target still has
    # a limit, because one corner the model gets wrong is one region of the
    # screen the whole session gets wrong. Until 3.17 the worst target was
    # held to ``accuracy_max_deg`` itself; a rig that wants that rule sets
    # ``accuracy_worst_max_deg`` equal to ``accuracy_max_deg``. The limits
    # in force and where they came from go on every VALIDATION event and
    # calibration ledger record (``accuracy_limits``).
    accuracy_max_deg: float = 1.0
    accuracy_worst_max_deg: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    # What a validation or drift-correction target needs before it counts as
    # measured (devices/eyetracker/procedures.py). The tracker's newest
    # sample is read once per display frame, and a read is not proof of a new
    # sample: a link that stalled goes on returning its last position. So
    # only UNIQUE samples count — a repeat of a sample already read is not
    # data — and the window must hold at least
    # ``validation_min_unique_samples`` of them, with a position (not a
    # blink, not a lost eye) in at least ``validation_min_valid_fraction`` of
    # its reads. A target short of either is a miss, never a pass, and no
    # drift correction is applied from it. Raise the count on a fast display
    # with a long window; lower either only for a subject who cannot hold a
    # fixation that long, and say so in the methods.
    # Where a validation's targets go (devices/eyetracker/procedures.py
    # validation_plan). "calibration", the default and the rule before the
    # key existed: the calibration's own grid, which measures the fit where
    # it was fitted. "held_out": eight points inside the calibrated field
    # that no HV5, HV9 or HV13 calibration uses (data_quality.py), so the
    # error is the fit's between its points and comparable across layouts.
    # "HV5", "HV9", "HV13": that layout, whatever the calibration walked.
    # The accuracy limits above are held to whichever set is chosen, and
    # every VALIDATION event says which it was and, per target, whether the
    # calibration used that point.
    validation_targets: Literal["calibration", "held_out", "HV5", "HV9", "HV13"] = "calibration"
    # More validation points, in degrees from the screen centre (x right, y
    # up), measured after the set above: where the task shows its stimuli.
    # A task's own (Task.validation_points_deg) are added after these.
    validation_extra_points_deg: tuple[tuple[float, float], ...] = ()
    validation_min_unique_samples: int = Field(default=5, ge=1)
    validation_min_valid_fraction: float = Field(default=0.8, gt=0, le=1, allow_inf_nan=False)
    # A drift correction is refused when the measured offset exceeds this.
    # A drift is a small shift from a headrest settling or a camera nudge; a
    # larger offset is a calibration that no longer applies, and shifting
    # the whole gaze model by it would only hide that: the refusal says to
    # recalibrate. Left out (None), the limit is the accuracy limit,
    # ``accuracy_max_deg`` (``drift_limit_deg``): an offset the validation
    # would not have accepted is not absorbed either. Until review 2.3 the
    # default was 3.0; a rig that wants that rule writes ``drift_max_deg:
    # 3.0``, and a number written here means what it always did. The limit
    # in force and where it came from go on every DRIFT_CORRECTION event.
    drift_max_deg: float | None = Field(default=None, allow_inf_nan=False)
    # EyeLink. The first two characters of its stem start the name of every
    # EDF on the Host PC; the rest of that name is made anew for each connect
    # (devices/eyetracker/host_files.py), so the name written here is itself
    # never opened. Until that change it was the one name every session
    # opened, which is why a file of this name is never opened again.
    edf_host_filename: str = "alhazen.EDF"
    # EyeLink: the Host PC variables read back for the run's record of the
    # tracker's settings (session.json, ``eyetracker.reported``), in order.
    # None reads alhazen's own list (devices/eyetracker/eyelink.py
    # READ_VARIABLES). The first variable the Host PC does not answer ends
    # the read, because a late answer could not be told from the next
    # variable's; a Host PC that lacks one of the default names lists the
    # ones it has here. An empty list reads none.
    eyelink_read_variables: tuple[str, ...] | None = None
    # Which eye the session reads. The TRACKPixx3 always images both eyes and
    # a GazeSample carries one position, so on it this is always stated rather
    # than guessed; "average" needs both eyes tracked (devices/eyetracker/
    # viewpixx.py explains why). On a TRACKPixx3 whose rig file sets
    # `camera_left_is` this is the SUBJECT's eye; without it, it is the side
    # of the camera image, which is what VPixx's own "left" and "right" mean
    # (devices/eyetracker/eye_naming.py). On the EyeLink the Host PC chooses
    # the eye unless `monocular` is on, so `eye` is set there only together
    # with it.
    eye: Literal["left", "right", "average"] = "left"
    # TRACKPixx3: which of the subject's eyes is on the LEFT of the camera
    # image. VPixx's "left" and "right" are the sides of that image, in the
    # device's arrays, its calibration and its recording. "subject_right": it
    # is the subject's right eye (a camera facing the subject, which VPixx
    # calls typical for tabletop and MEG setups). "subject_left": it is the
    # subject's left eye (the camera sees a mirror image). None: not tested
    # on this rig; `eye` and every label then name the camera's side, and
    # each session, check-rig, the live monitor and the dashboard say so.
    # The test is scripts/trackpixx_eye_order.py --guided.
    camera_left_is: Literal["subject_right", "subject_left"] | None = None
    # Track ONE eye, `eye`, end to end: the tracker is told to calibrate only
    # that eye, the session's validation, drift correction, fixation windows
    # and live monitor read only it, and the run records that it was
    # monocular. For a subject with one eye that tracks badly (a droopy lid,
    # a reflection, an amblyopic eye), whose other eye would otherwise hold up
    # every calibration.
    #   - EyeLink: alhazen sends `binocular_enabled = NO` and
    #     `active_eye = LEFT|RIGHT` to the Host PC over the link, before every
    #     calibration and at session set-up, and refuses a trial whose
    #     recording the Host PC reports on any other eye.
    #   - TRACKPixx3: the camera still images both eyes (the device has no
    #     one-eye mode), but its calibration verifies only `eye` (VPixx's
    #     "Calibration Mode: Left Eye Only / Right Eye Only", which are sides
    #     of the camera image: `eye` is converted through `camera_left_is`
    #     when the rig sets it), so the other eye
    #     is never fitted and can never hold up a target. Its samples stay in
    #     the device's CSV, uncalibrated, and the run is marked so that
    #     analysis/io/viewpixx.py refuses to read that eye.
    # False (the default) leaves both trackers exactly as before.
    monocular: bool = False
    # TRACKPixx3 species optimization: "human" is the standard mode; "nhp"
    # (non-human primate) widens the IR illuminator range from 0-8 to 0-15
    # and relaxes the device's limit on pupil size relative to iris width,
    # and VPixx says it "should not be used with human participants". None
    # leaves the device in whatever mode it is in, which this library cannot
    # read back (TPxSpecies only sets): the run's record then says the mode
    # is not known (session.json, ``eyetracker``).
    species: Literal["human", "nhp"] | None = None
    # What a session does when ``species`` and the task's ``subject_kind``
    # disagree (nhp with a human, human with a monkey). "warn": logged as a
    # warning before trial 1 and recorded in session.json, and the session
    # runs. "refuse": the session does not start. Decided when the session
    # is built, never once it runs.
    species_mismatch: Literal["warn", "refuse"] = "warn"
    # TRACKPixx3 IR illuminator: 1-8, or 1-15 on a rig that says ``species:
    # nhp``. A level above 8 is applied only in a session whose task
    # declares ``subject_kind: monkey`` (led_intensity_range); any other
    # session on such a rig is refused before the tracker is opened, and the
    # level is never lowered for it. None leaves whatever VPixx's own tools
    # set on the device — the same division of labour as the EyeLink, whose
    # camera setup lives on its Host PC and not in this file.
    led_intensity: int | None = None
    # Show the TRACKPixx3's camera image on the live monitor's eye-tracker
    # panel, read while the session is paused or calibrating. The EyeLink's
    # camera lives on its Host PC, which has its own screen for it.
    camera_image: bool = True
    # TRACKPixx3 expected iris size, in camera px: the diameter the device
    # searches its camera image for when it fits each eye's pupil, the setting
    # LabMaestro adjusts from its camera view. When an eye keeps dropping out
    # of tracking, this is the setting to try first. None leaves whatever the
    # device holds; the live monitor's camera panel can change it during a
    # session, and every change is recorded as a TRACKER_SETTING event.
    iris_size_px: int | None = None
    # TRACKPixx3: the largest fitted (in-sample) error, in degrees, a target
    # may have for an eye the session reads. A calibration with a target
    # over it is failed, with the target named. VPixx's guideline for this
    # error: under 1 good, under 0.5 great, under 0.2 excellent; their own
    # routine fails a calibration with any target over its threshold. None
    # (the default) holds a calibration to no such limit; the errors are
    # recorded either way.
    calibration_max_fit_error_deg: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    # TRACKPixx3: refuse a calibration target while the device reports no
    # corneal reflection for an eye the session reads, the way a missing
    # pupil is refused. Off by default: what the reflection read returns for
    # a lost reflection is not yet verified on hardware.
    calibration_requires_reflection: bool = False
    # TRACKPixx3: clear the camera's search limits at the start of each
    # calibration walk. Off by default: search limits are an operator's
    # deliberate camera set-up (VPixx recommends them against extra
    # reflections) and are kept, logged and recorded.
    clear_search_limits: bool = False
    # TRACKPixx3 fixed pupil threshold (LabMaestro's pupil black level
    # threshold), 1-255, or 0 for automatic. Raise it when the pupil is lost
    # because it looks too light; lower it when dark lashes or shadows are
    # taken for pupil. None leaves the device as it is. The live monitor's
    # camera panel changes it too, recorded as a TRACKER_SETTING event.
    pupil_threshold: int | None = None
    # The live monitor's Camera setup: offer the camera actions nobody has
    # verified on this rig yet, for a bench check with an operator at the
    # tracker (docs/live_monitor.md, "Verifying camera actions on a rig").
    # Off, those controls stay grey ("Not verified on this rig"). On, each is
    # sent when clicked and reported as "sent, not verified": the operator
    # compares it with the tracker's own screen. It never enables CR-only
    # tracking and never sets the species. eyelink and viewpixx only.
    camera_bench_actions: bool = False
    # Dropout detection (docs/eye-tracker.md, "When the tracker drops out"):
    # how long the tracker may go without delivering a new sample mid-trial
    # before its recording is called dead and the trial ends as a system
    # fault (`fault: tracker_stopped`). Left out of the rig file, it is the
    # backend's own default (DEFAULT_MAX_SAMPLE_GAP_MS) — written into the
    # config when it loads (_fill_in_the_sample_gap), so the run's snapshot
    # records the number the session actually ran with, not a null that a
    # later default could reinterpret. eyelink and viewpixx only.
    max_sample_gap_ms: float | None = None
    # How many trials in a row the tracker may drop out on before the session
    # pauses, headed with what the tracker said, so the experimenter looks at
    # the tracker instead of the session serving the same trial into a dead
    # one again and again. eyelink and viewpixx only.
    max_consecutive_dropouts: int = DEFAULT_MAX_CONSECUTIVE_DROPOUTS
    # TRACKPixx3: what a gaze sample's time is. "device": the timestamp the
    # device returns with each gaze read, mapped to the session clock by a
    # running fit of the two clocks (devices/eyetracker/trackpixx_clock.py);
    # a sample with no timestamp, or read before the fit has pairs, keeps its
    # read time and is labelled so. "read": the session clock when the
    # backend read the report, as before the device time was used; later
    # than the sample by the tracker's delay and the wait to be read.
    sample_time: Literal["device", "read"] = "device"
    # TRACKPixx3: a sample older than this, by its own time, is no position
    # (get_gaze() returns None, as for a blink). None keeps the age at which
    # a report already stopped counting (100 ms, or just past
    # max_sample_gap_ms when that is longer), now measured from the sample's
    # time and not from its read. A few display frames is the intent (25 ms
    # is three frames at 120 Hz), but one USB read in five took 20-40 ms on
    # the rig, so a limit that short turns slow reads into missing samples;
    # choose it from the sample-age distribution each run records
    # (<base>_gaze-report.json), and give gaze phases a missing_grace_s.
    max_sample_age_ms: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    # TRACKPixx3: how the samples are recorded. "schedule": VPixx's schedule
    # calls (TPxSetupSchedule, TPxReadTPxData), with the frames written to
    # <base>_gaze.csv by alhazen and lost samples and ring overflow counted
    # (devices/eyetracker/trackpixx_recording.py). "legacy_csv": pypixxlib's
    # TRACKPixx3.saveBufferedData (TPxSaveToCSV), which pypixxlib itself
    # prints is not implemented and which reports neither; for a rig whose
    # pypixxlib refuses the schedule path at session start.
    recording_path: Literal["schedule", "legacy_csv"] = "schedule"
    # What the calibration target looks like and whether it pulsates
    # (CalibrationTargetConfig). Left out, it is the standard target, still:
    # exactly what calibration drew before the setting existed. eyelink,
    # viewpixx and mouse_sim, the backends that draw a target.
    calibration_target: CalibrationTargetConfig = CalibrationTargetConfig()

    @model_validator(mode="before")
    @classmethod
    def _fill_in_the_sample_gap(cls, data: Any) -> Any:
        """Write the backend's own ``max_sample_gap_ms`` in when the rig file
        leaves it out (or says null), before validation.

        Filled in rather than resolved later, so the value the session runs
        with is the value its snapshot records. Only for the backends that
        read it: on a stand-in it stays None, and one typed there is refused
        below like any other field the backend ignores.
        """
        if isinstance(data, dict):
            backend = data.get("backend")
            if backend in DEFAULT_MAX_SAMPLE_GAP_MS and data.get("max_sample_gap_ms") is None:
                data = {**data, "max_sample_gap_ms": DEFAULT_MAX_SAMPLE_GAP_MS[backend]}
            # The layout a TRACKPixx3 rig gets when it names none: HV13 for
            # a rig that declares `species: human`, HV5 (the field default)
            # otherwise. Written in here so the snapshot records the layout
            # the session ran with. A rig that names a layout keeps it.
            if (
                backend == "viewpixx"
                and data.get("species") == "human"
                and data.get("calibration_type") is None
            ):
                data = {**data, "calibration_type": HUMAN_VIEWPIXX_CALIBRATION_TYPE}
        return data

    @model_validator(mode="after")
    def _valid(self) -> EyeTrackerConfig:
        if not 0.0 < self.calibration_area <= 1.0:
            raise ValueError("calibration_area must be in (0, 1] — a fraction of the screen")
        if self.accuracy_max_deg <= 0.0:
            raise ValueError("accuracy_max_deg must be > 0 (degrees of visual angle)")
        if self.drift_max_deg is not None and self.drift_max_deg <= 0.0:
            raise ValueError("drift_max_deg must be > 0 (degrees of visual angle)")
        self._reject_other_backends_fields()
        self._valid_eye_choice()
        if self.backend == "eyelink":
            self._valid_edf_filename()
            self._valid_eyelink_layout()
        if self.backend == "viewpixx":
            self._valid_viewpixx()
        for point in self.validation_extra_points_deg:
            if not all(math.isfinite(v) for v in point):
                raise ValueError(
                    f"validation_extra_points_deg: {point!r} is not a position — each point is "
                    f"[x, y] in degrees from the screen centre"
                )
        if self.backend == "mouse_sim" and self.calibration_type not in MOUSE_SIM_CALIBRATION_TYPES:
            # The mouse walks its own grid (mouse_sim.py), laid out as the
            # viewpixx backend lays out its: checked here, not at the key.
            raise ValueError(
                f"calibration_type {self.calibration_type!r} is not one alhazen can lay out "
                f"for the mouse_sim backend — use one of "
                f"{', '.join(MOUSE_SIM_CALIBRATION_TYPES)}"
            )
        if self.backend in DEFAULT_MAX_SAMPLE_GAP_MS:
            self._valid_dropout_detection()
        return self

    @property
    def accuracy_worst_limit_deg(self) -> float:
        """The worst-target limit a validation is held to:
        ``accuracy_worst_max_deg``, or twice ``accuracy_max_deg`` when the rig
        does not say."""
        if self.accuracy_worst_max_deg is not None:
            return self.accuracy_worst_max_deg
        return 2.0 * self.accuracy_max_deg

    @property
    def accuracy_limit_rule(self) -> str:
        """Where the worst-target limit came from, for the record."""
        if self.accuracy_worst_max_deg is not None:
            return "accuracy_max_deg/accuracy_worst_max_deg"
        return "default 2x"

    def accuracy_limits(self) -> dict[str, Any]:
        """The limits a validation on this rig is held to, as recorded."""
        return {
            "mean_threshold_deg": self.accuracy_max_deg,
            "worst_threshold_deg": self.accuracy_worst_limit_deg,
            "limit_rule": self.accuracy_limit_rule,
        }

    @property
    def drift_limit_deg(self) -> float:
        """The largest offset a drift correction applies: ``drift_max_deg``,
        or ``accuracy_max_deg`` when the rig does not say."""
        if self.drift_max_deg is not None:
            return self.drift_max_deg
        return self.accuracy_max_deg

    @property
    def drift_limit_rule(self) -> str:
        """Where the drift limit came from, for the record."""
        return "drift_max_deg" if self.drift_max_deg is not None else "default accuracy_max_deg"

    @property
    def sample_gap_limit_s(self) -> float:
        """``max_sample_gap_ms`` in seconds: what a backend's dropout check
        compares its newest sample's age with.

        Falls back to the backend's default for a config built without
        validation (``model_construct``), which is the only way the field can
        still be None on a streaming backend. A stand-in has no limit to ask
        for, and asking is a programming error, said so rather than answered
        with a number that means nothing.
        """
        gap = self.max_sample_gap_ms
        if gap is None:
            if self.backend not in DEFAULT_MAX_SAMPLE_GAP_MS:
                raise ValueError(
                    f"eyetracker backend {self.backend!r} streams no samples, so it has no "
                    f"sample-gap limit to ask for"
                )
            gap = DEFAULT_MAX_SAMPLE_GAP_MS[self.backend]
        return gap / 1000.0

    def _valid_dropout_detection(self) -> None:
        """The dropout limit must sit between ordinary delivery and "too late
        to protect the subject" for this backend, and the pause needs at
        least one dropout to count to."""
        gap = self.max_sample_gap_ms
        assert gap is not None  # filled in before validation (_fill_in_the_sample_gap)
        floor = MIN_SAMPLE_GAP_MS[self.backend]
        if gap < floor:
            why = (
                "five samples at the slowest rate an EyeLink records at (250 Hz)"
                if self.backend == "eyelink"
                else "one slow USB read of the gaze report (20-40 ms, measured on the rig)"
            )
            raise ValueError(
                f"max_sample_gap_ms {gap:g} is too short for the {self.backend} backend: it "
                f"must be at least {floor:g} ms — {why} — or ordinary delivery would read as "
                f"a dropout and abort trials on a tracker that is working"
            )
        if gap > MAX_SAMPLE_GAP_MS:
            raise ValueError(
                f"max_sample_gap_ms {gap:g} is too long: at most {MAX_SAMPLE_GAP_MS:g} ms. A "
                f"dropout detected later than that has let the trial run on a frozen or "
                f"missing gaze position for so long that a fixation phase has usually ended "
                f"it as the subject's failure first"
            )
        if self.max_consecutive_dropouts < 1:
            raise ValueError(
                "max_consecutive_dropouts must be >= 1: it is how many trials in a row the "
                "tracker may drop out on before the session pauses"
            )

    def _valid_eyelink_layout(self) -> None:
        if self.calibration_type not in EYELINK_CALIBRATION_TYPES:
            raise ValueError(
                f"calibration_type {self.calibration_type!r} is not one the EyeLink accepts — "
                f"use one of {', '.join(EYELINK_CALIBRATION_TYPES)}"
            )

    def _reject_other_backends_fields(self) -> None:
        """Refuse a field that the chosen backend has no use for.

        ``model_fields_set`` is what makes this possible: it holds only the
        keys the YAML actually supplied, so a default that happens not to
        apply (every mouse_sim rig carries the EyeLink's default host_ip)
        stays silent, while a value someone typed on purpose does not.
        """
        wrong = EYETRACKER_IGNORED_FIELDS[self.backend]
        named = sorted(set(wrong) & self.model_fields_set)
        if named:
            raise ValueError(
                f"eyetracker backend {self.backend!r} ignores {', '.join(named)} — "
                f"remove {'them' if len(named) > 1 else 'it'}, or change the backend"
            )

    def _valid_eye_choice(self) -> None:
        """``monocular`` names one eye, and the EyeLink takes ``eye`` only with it.

        Monocular tracking of "average" is a contradiction: the average needs
        both eyes. On the EyeLink, ``eye`` without ``monocular`` would be a
        setting nothing reads (the Host PC chooses the eye then), so it is
        refused like any other ignored field rather than believed.
        """
        if self.monocular:
            if self.eye == "average":
                raise ValueError(
                    "monocular: true tracks one eye, so eye must be left or right, not average"
                )
            if "eye" not in self.model_fields_set:
                raise ValueError(
                    "monocular: true needs eye: left or eye: right, saying which eye to track "
                    "(it is not guessed)"
                )
        elif self.backend == "eyelink" and "eye" in self.model_fields_set:
            raise ValueError(
                "eyetracker backend 'eyelink' takes eye only with monocular: true: otherwise "
                "the Host PC chooses the eye and the session reads the one it reports. Add "
                "monocular: true to track only that eye, or remove eye"
            )

    def _valid_edf_filename(self) -> None:
        stem, dot, ext = self.edf_host_filename.rpartition(".")
        # The EyeLink Host PC writes to an 8.3 filesystem: a longer or
        # non-alphanumeric name is silently rejected by the Host at
        # openDataFile() time — i.e. after the subject is already in the rig.
        if (
            not dot
            or ext.upper() != "EDF"
            or not (stem.isascii() and stem.isalnum())
            or len(stem) > 8
        ):
            raise ValueError(
                f"edf_host_filename {self.edf_host_filename!r} must be 8.3 format for the "
                f"EyeLink Host PC: at most 8 ASCII letters or digits plus '.EDF'"
            )

    def _valid_viewpixx(self) -> None:
        # The TRACKPixx3 has no Host PC to own a target grid, so alhazen lays
        # one out itself and can only honour the layouts it can construct.
        # Checked here, at load time, not when the experimenter presses the
        # calibrate key with a subject already in the chair.
        if self.calibration_type not in SELF_DRIVEN_CALIBRATION_TYPES:
            raise ValueError(
                f"calibration_type {self.calibration_type!r} is not one alhazen can lay out "
                f"for the viewpixx backend — use one of "
                f"{', '.join(SELF_DRIVEN_CALIBRATION_TYPES)}"
            )
        led_low, led_high = led_intensity_rig_range(self.species)
        if self.led_intensity is not None and not led_low <= self.led_intensity <= led_high:
            _, nhp_high = LED_INTENSITY_RANGE_NHP
            raise ValueError(
                f"led_intensity must be in {led_low}-{led_high} (the TRACKPixx3 illuminator range)"
                if self.species == "nhp"
                else f"led_intensity must be in {led_low}-{led_high} (the TRACKPixx3 "
                f"illuminator range for humans; up to {nhp_high} only with species: nhp)"
            )
        th_low, th_high = PUPIL_THRESHOLD_RANGE
        if self.pupil_threshold is not None and not th_low <= self.pupil_threshold <= th_high:
            raise ValueError(
                f"pupil_threshold must be in {th_low}-{th_high} (a camera grey level; "
                "0 = automatic)"
            )
        low, high = IRIS_SIZE_RANGE_PX
        if self.iris_size_px is not None and not low <= self.iris_size_px <= high:
            raise ValueError(
                f"iris_size_px must be in {low}-{high} (camera px; the TRACKPixx3 image is "
                f"{high} px tall)"
            )


# The VPixx device that carries the digital outputs a DATAPixx3 reward gate or
# sync line uses — the one that also hosts a TRACKPixx3 (devices/vpixx.py).
DATAPIXX_DEVICE = "DATAPIXX3"
# pypixxlib's TRACKPixx3 records into this ring of DATAPixx3 RAM
# (pypixxlib.tracker.TRACKPixx3: buffer_base_addr, buffer_size). Kept here so
# a rig whose reward schedule buffer would overwrite it is refused when the
# rig file is read, before any device is touched.
TRACKPIXX_RING_BASE = 0x12000000
TRACKPIXX_RING_SIZE = 0x18000000
# pypixxlib's TRACKPixx3 reads its camera image here (pypixxlib.tracker:
# address 0x75EEC000, 1280 x 512 16-bit words).
TRACKPIXX_IMAGE_BASE = 0x75EEC000
TRACKPIXX_IMAGE_SIZE = 1280 * 512 * 2
# The DATAPixx3 RAM a reward gate's schedule may use, from its
# dout_buffer_address: 1 MiB is 524,288 one-millisecond samples (over 8
# minutes of train), far past any reward; a longer train is refused.
DATAPIXX_DOUT_BUFFER_BYTES = 1 << 20
# VPixx's own demos put DOUT schedule buffers here (DPxWriteDoutBuffer's
# default address), clear of the TRACKPixx3 ring.
DATAPIXX_DOUT_BUFFER_ADDRESS = 8_000_000
# A DATAPixx3 has 24 digital outputs; its DOUT schedule plays 16-bit words,
# so only DOUT 0-15 can carry a hardware-timed reward gate (the schedule word
# is the low 16 bits of the port: DPxWriteDoutBuffer takes values 0-65535).
DATAPIXX_DOUT_BITS = 24
DATAPIXX_SCHEDULE_BITS = 16
_DOUT_CHANNEL = re.compile(r"^dout(\d{1,2})$")
# The DATAPixx3's four analog outputs (Analog I/O DB25: DAC0 pin 11, DAC1 pin
# 24, DAC2 pin 12, DAC3 pin 25, ground pins 10 and 13). A reward gate on one of
# them is timed by the DAC schedule and leaves the digital-output port free.
DATAPIXX_DAC_CHANNELS = 4
_DAC_CHANNEL = re.compile(r"^dac([0-3])$")
# Where a DAC gate's schedule buffer starts: even, clear of the DOUT gate's
# default region [DATAPIXX_DOUT_BUFFER_ADDRESS, +DATAPIXX_DOUT_BUFFER_BYTES)
# and of the TRACKPixx3's RAM. Same size as the DOUT region.
DATAPIXX_DAC_BUFFER_ADDRESS = 10_000_000
# The pump's Gate input (WPI SP200-series manual p.14): LOW is 0-0.5 V, HIGH
# 2-5 V, 0.5-2 V undefined. A DAC gate's HIGH level must lie in (2.0, 5.0].
GATE_HIGH_MIN_V = 2.0
GATE_HIGH_MAX_V = 5.0
GATE_LOW_MAX_V = 0.5


def dout_bit_of(channel: str) -> int | None:
    """The DOUT bit a DATAPixx3 channel name means ("dout0" -> 0), or None
    for anything that is not one."""
    match = _DOUT_CHANNEL.match(channel)
    if match is None:
        return None
    bit = int(match.group(1))
    return bit if bit < DATAPIXX_DOUT_BITS else None


def dac_channel_of(channel: str) -> int | None:
    """The DAC channel a DATAPixx3 channel name means ("dac0" -> 0), or
    None for anything that is not one."""
    match = _DAC_CHANNEL.match(channel)
    return int(match.group(1)) if match is not None else None


def datapixx_sync_bit(line: str) -> int | None:
    """The DOUT bit of a DATAPixx3 sync line ("DATAPIXX3/dout17" -> 17)."""
    device, _, channel = line.partition("/")
    return dout_bit_of(channel) if device == DATAPIXX_DEVICE else None


class RewardPumpConfig(Model):
    """What a gated pump is set to, as the operator set it on its own panel.

    A pump driven through its gate input (a WPI SP220i on a DATAPixx3
    digital output) delivers at the rate and syringe it was set to for as
    long as the gate is held; alhazen cannot read either (the pump's RS232
    is not used), so they are declared here. A reward calibration is valid
    only for the settings it was measured at (config/reward_calibration.py),
    and every session records them. Keep them true: a wrong number here is a
    volume nobody measured.
    """

    model: str
    syringe_diameter_mm: float
    rate_ul_per_min: float

    @model_validator(mode="after")
    def _valid(self) -> RewardPumpConfig:
        if not self.model.strip():
            raise ValueError("pump model must name the pump (e.g. 'WPI SP220i')")
        for name in ("syringe_diameter_mm", "rate_ul_per_min"):
            value = getattr(self, name)
            if not (math.isfinite(value) and value > 0):
                raise ValueError(f"pump {name} must be a number > 0")
        return self


# The DATAPixx3 gate's settings, which the NI-DAQ backend has no use for.
REWARD_DATAPIXX_ONLY_FIELDS = ("polarity", "pump", "dout_buffer_address", "dac_buffer_address")

# An NI-DAQ digital reward line's settings (output: digital), which an
# analog-output line and a DATAPixx3 gate have no use for.
REWARD_NIDAQ_DIGITAL_FIELDS = ("active_level", "pulse_ms", "inter_pulse_ms", "rearm_ms")

_NIDAQ_DIGITAL_LINE = re.compile(r"port\d+/line\d+", re.IGNORECASE)


class RewardHwConfig(Model):
    """The reward line.

    - ``nidaq`` drives a pump/solenoid through an NI-DAQ analog output with an
      active-high waveform at ``voltage``;
    - ``datapixx`` drives a pump's TTL gate from the DATAPixx3, resting at
      the inactive level ``polarity`` names (``active_low``: rest HIGH, LOW
      while dispensing — the WPI SP220i's Gate), from one of two outputs:

      - a digital output, ``channel: dout<N>`` (N 0-15), timed by the DOUT
        schedule — which writes DOUT 0-15 as a whole while it plays, so it
        cannot share the port with DATAPixx3 sync lines;
      - an analog output, ``channel: dac<N>`` (N 0-3, the Analog I/O port),
        timed by the DAC schedule at 0 V and ``voltage`` (HIGH, in (2.0, 5.0]
        V, the pump's TTL input range; default 5.0). It leaves the whole
        digital-output port free for DATAPixx3 sync lines.

      ``pump`` declares the pump's own settings, which set the volume;
    - ``simulated`` records deliveries instead.

    ``output: digital`` on ``nidaq`` (opt-in; the default is ``analog``, the
    waveform above) drives a pump's TTL input from one NI-DAQ digital line
    instead (docs/nidaq-reward.md). Nothing about that line has a default,
    because the wrong value runs a pump: ``device`` and ``channel``
    (``port<N>/line<M>``) name the line as wired; ``active_level`` (``high``
    or ``low``) is the level that means "deliver", the other being where the
    line rests; ``pulse_ms`` and ``inter_pulse_ms`` are the pulse the pump's
    input was set up for and the rest after each one; ``rearm_ms`` is the
    least time the line must rest before the next pulse (at most
    ``inter_pulse_ms``). ``voltage`` does not apply (a digital line has its
    device's logic levels) and is refused. These four fields are refused on
    an analog line and on ``datapixx``.

    ``polarity``, ``pump``, ``dout_buffer_address`` and
    ``dac_buffer_address`` belong to ``datapixx`` and are refused on
    ``nidaq`` (unless left at their defaults, as a dumped config carries
    them). A ``simulated`` line may keep them: test and simulate modes stand
    a real line down by changing only its backend.
    """

    backend: Literal["nidaq", "simulated", "datapixx"]
    device: str = "Dev1"  # NI-DAQ device name as enumerated by NI-MAX; DATAPIXX3 for datapixx
    channel: str = "ao0"  # analog-output channel (nidaq), or dout<N> (datapixx)
    voltage: float = 5.0
    polarity: Literal["active_high", "active_low"] | None = None
    pump: RewardPumpConfig | None = None
    dout_buffer_address: int = DATAPIXX_DOUT_BUFFER_ADDRESS
    dac_buffer_address: int = DATAPIXX_DAC_BUFFER_ADDRESS
    # NI-DAQ only. "analog", the default: the analog-output waveform, as
    # before this existed. "digital": one digital line, set out below.
    output: Literal["analog", "digital"] = "analog"
    active_level: Literal["high", "low"] | None = None
    pulse_ms: int | None = None
    inter_pulse_ms: int | None = None
    rearm_ms: int | None = None

    @model_validator(mode="before")
    @classmethod
    def _datapixx_device(cls, data: Any) -> Any:
        # The device a datapixx line is on has one right answer; the NI
        # default ("Dev1") would only produce a confusing refusal.
        if isinstance(data, dict) and data.get("backend") == "datapixx" and "device" not in data:
            return {**data, "device": DATAPIXX_DEVICE}
        return data

    @model_validator(mode="after")
    def _valid(self) -> RewardHwConfig:
        if self.backend == "nidaq":
            # The DATAPixx3's own name is no NI-DAQ device: left behind when a
            # datapixx reward is changed to nidaq, it would load here and then
            # fail at the first delivery.
            if self.device.upper() == DATAPIXX_DEVICE:
                raise ValueError(
                    f"reward backend 'nidaq' cannot open device {self.device!r}, the "
                    f"DATAPixx3's name — name the NI-DAQ device and its analog-output channel "
                    f"(Dev1, ao0), or use backend 'datapixx'"
                )
            # Set to something other than their defaults, not merely present:
            # a dumped NI-DAQ config (a session snapshot) carries them at
            # their defaults and must load again.
            named = sorted(
                name
                for name in REWARD_DATAPIXX_ONLY_FIELDS
                if getattr(self, name) != type(self).model_fields[name].default
            )
            if named:
                raise ValueError(
                    f"reward backend 'nidaq' ignores {', '.join(named)} (DATAPixx3 gate "
                    f"settings) — remove {'them' if len(named) > 1 else 'it'}, or use backend "
                    f"'datapixx'"
                )
        if self.backend == "datapixx":
            self._valid_datapixx()
        if self.backend == "nidaq" and self.output == "digital":
            self._valid_nidaq_digital()
        elif self.backend != "simulated":
            # A simulated line may keep them, as it keeps a gate's: test and
            # simulate modes stand a real line down by changing its backend.
            if self.output == "digital":
                raise ValueError(
                    f"reward output 'digital' is the NI-DAQ digital line (backend 'nidaq'); "
                    f"backend {self.backend!r} has no such output — remove output"
                )
            named = sorted(
                name for name in REWARD_NIDAQ_DIGITAL_FIELDS if getattr(self, name) is not None
            )
            if named:
                raise ValueError(
                    f"{', '.join(named)} belong{'s' if len(named) == 1 else ''} to an NI-DAQ "
                    f"digital reward line (backend 'nidaq' with output: digital) — remove "
                    f"{'them' if len(named) > 1 else 'it'}, or set output: digital"
                )
        return self

    def _valid_nidaq_digital(self) -> None:
        for name in ("device", "channel"):
            if name not in self.model_fields_set:
                raise ValueError(
                    f"an NI-DAQ digital reward line needs {name}: the line is a fact of the "
                    f"wiring, and there is no default (e.g. device: Dev1, channel: port0/line0)"
                )
        if _NIDAQ_DIGITAL_LINE.fullmatch(self.channel) is None:
            raise ValueError(
                f"an NI-DAQ digital reward line's channel is port<N>/line<M> (one line, e.g. "
                f"port0/line0), not {self.channel!r}"
            )
        if self.active_level is None:
            raise ValueError(
                "an NI-DAQ digital reward line needs active_level: high (rests LOW, HIGH "
                "delivers) or low (rests HIGH, LOW delivers). There is no default: the wrong "
                "one runs the pump whenever it should be stopped"
            )
        for name in ("pulse_ms", "inter_pulse_ms", "rearm_ms"):
            if getattr(self, name) is None:
                raise ValueError(
                    f"an NI-DAQ digital reward line needs {name} (ms). There is no default: "
                    f"pulse_ms is the pulse the pump's input needs, inter_pulse_ms the rest "
                    f"after each pulse, rearm_ms the least rest before the next one"
                )
        assert self.pulse_ms is not None and self.inter_pulse_ms is not None
        assert self.rearm_ms is not None
        if self.pulse_ms < 1:
            raise ValueError("an NI-DAQ digital reward line's pulse_ms must be >= 1")
        if self.rearm_ms < 0:
            raise ValueError("an NI-DAQ digital reward line's rearm_ms must be >= 0")
        if self.inter_pulse_ms < self.rearm_ms:
            raise ValueError(
                f"inter_pulse_ms ({self.inter_pulse_ms}) must be at least rearm_ms "
                f"({self.rearm_ms}): the line rests inter_pulse_ms after every pulse, and a "
                f"shorter rest would start the next pulse before the pump is ready for it"
            )
        if "voltage" in self.model_fields_set and self.voltage != 5.0:
            raise ValueError(
                "an NI-DAQ digital reward line has no voltage setting: its levels are the "
                "device's logic levels. Remove voltage"
            )

    def _valid_datapixx(self) -> None:
        if self.device != DATAPIXX_DEVICE:
            raise ValueError(
                f"reward backend 'datapixx' drives the {DATAPIXX_DEVICE}'s digital outputs; "
                f"device must be {DATAPIXX_DEVICE!r} (or left out), not {self.device!r}"
            )
        bit = dout_bit_of(self.channel)
        dac = dac_channel_of(self.channel)
        if "channel" not in self.model_fields_set or (bit is None and dac is None):
            raise ValueError(
                "reward backend 'datapixx' needs channel: dout<N> (a Digital Out line; dout0 "
                "is its DB25 pin 1) or dac<N> (an analog output on the Analog I/O port; dac0 "
                "is its DB25 pin 11) — the output wired to the pump's gate. There is no "
                "default: the line is a fact of the wiring"
            )
        if bit is not None and bit >= DATAPIXX_SCHEDULE_BITS:
            raise ValueError(
                f"reward channel {self.channel} cannot carry a hardware-timed reward: the "
                f"DATAPixx3's DOUT schedule plays 16-bit words, so only dout0-dout15 can be "
                f"timed by the device. Wire the gate to one of those"
            )
        if self.polarity is None:
            raise ValueError(
                "reward backend 'datapixx' needs polarity: active_low (rest HIGH, LOW while "
                "dispensing — a WPI SP220i's Gate input) or active_high. There is no default: "
                "the wrong one runs the pump whenever it should be stopped"
            )
        if self.pump is None:
            raise ValueError(
                "reward backend 'datapixx' needs pump: {model, syringe_diameter_mm, "
                "rate_ul_per_min}, as set on the pump's own panel — they decide the volume "
                "a gate of a given width delivers, and alhazen cannot read them"
            )
        if dac is not None:
            self._valid_dac_gate()
            return
        if "voltage" in self.model_fields_set and self.voltage != 5.0:
            raise ValueError(
                "reward backend 'datapixx' on a digital output has no voltage setting: its "
                "digital outputs are 5 V TTL. Remove voltage (it sets the HIGH level only on "
                "an analog output, channel dac<N>)"
            )
        if self.dac_buffer_address != DATAPIXX_DAC_BUFFER_ADDRESS:
            raise ValueError(
                "dac_buffer_address belongs to an analog-output gate (channel dac<N>); remove it"
            )
        self._valid_buffer("dout_buffer_address", self.dout_buffer_address, ())

    def _valid_dac_gate(self) -> None:
        if not (GATE_HIGH_MIN_V < self.voltage <= GATE_HIGH_MAX_V) or not math.isfinite(
            self.voltage
        ):
            raise ValueError(
                f"an analog-output gate's voltage (its HIGH level) must be above "
                f"{GATE_HIGH_MIN_V:g} V and at most {GATE_HIGH_MAX_V:g} V: the pump's TTL input "
                f"reads 2-5 V as HIGH, 0-0.5 V as LOW and nothing in between, and the DAC can "
                f"drive ±10 V. Not {self.voltage:g} V"
            )
        if self.dout_buffer_address != DATAPIXX_DOUT_BUFFER_ADDRESS:
            raise ValueError(
                "dout_buffer_address belongs to a digital-output gate (channel dout<N>); an "
                "analog-output gate uses dac_buffer_address"
            )
        dout_region = (
            "the digital-output gate's buffer",
            DATAPIXX_DOUT_BUFFER_ADDRESS,
            DATAPIXX_DOUT_BUFFER_BYTES,
        )
        self._valid_buffer("dac_buffer_address", self.dac_buffer_address, (dout_region,))

    def _valid_buffer(
        self, field: str, address: int, others: tuple[tuple[str, int, int], ...]
    ) -> None:
        end = address + DATAPIXX_DOUT_BUFFER_BYTES
        if address < 0 or address % 2:
            raise ValueError(f"{field} must be an even byte address >= 0")
        for name, base, size in (
            ("TRACKPixx3 sample ring", TRACKPIXX_RING_BASE, TRACKPIXX_RING_SIZE),
            ("TRACKPixx3 camera image", TRACKPIXX_IMAGE_BASE, TRACKPIXX_IMAGE_SIZE),
            *others,
        ):
            if address < base + size and end > base:
                default = type(self).model_fields[field].default
                raise ValueError(
                    f"{field} {address:#x}-{end:#x} overlaps the {name} "
                    f"({base:#x}-{base + size:#x}): a reward would overwrite its data. Leave it "
                    f"out (default {default})"
                )

    @property
    def line(self) -> str:
        """The line as calibrations and records name it: "Dev1/ao0",
        "DATAPIXX3/dout0", "DATAPIXX3/dac0"."""
        return f"{self.device}/{self.channel}"

    @property
    def gated(self) -> bool:
        """A DATAPixx3 gate's settings: a datapixx line, or the simulated
        stand-in test and simulate modes make of one (it keeps them)."""
        return self.polarity is not None

    @property
    def digital(self) -> bool:
        """An NI-DAQ digital reward line's settings: such a line, or the
        simulated stand-in test and simulate modes make of one."""
        return self.output == "digital"

    def calibration_identity(self) -> dict[str, Any]:
        """Everything besides the line (device and channel) and voltage that
        a reward calibration must have been measured at to be valid for this
        line (config/reward_calibration.py): the backend family, the gate
        polarity and the pump's declared settings. None for all three on an
        NI-DAQ line, whose recorded calibrations carry none of them. A
        simulated stand-in of a DATAPixx3 gate keeps "datapixx", so simulate
        mode reads the same volumes the rig would. An NI-DAQ digital line
        adds its own: "nidaq_digital", its active level and its re-arm time,
        so a calibration made on an analog line, or at the other polarity,
        is not one of this line."""
        if self.digital:
            return {
                "backend": "nidaq_digital",
                "polarity": None,
                "pump": None,
                "active_level": self.active_level,
                "rearm_ms": self.rearm_ms,
            }
        return {
            "backend": "datapixx" if self.gated else None,
            "polarity": self.polarity,
            "pump": self.pump.model_dump() if self.pump is not None else None,
        }


class VisualTriggerConfig(Model):
    """One event word per flip, latched by the DATAPixx3 on the video sync.

    Before a flip that carries any event in ``event_bits``, the word is
    written to the device with the instruction to apply it on the next
    vertical sync: the same sync the flip waits for. The next flip clears it
    the same way, so a word lasts one frame. Its time in a recording is a
    hardware time; what alhazen records beside it (``VISUAL_TRIGGER``) is
    the session clock read after ``flip()`` returned, and says so.

    ``event_bits`` maps the experiment's own events to DOUT bits (one bit
    each, so two events on one flip are one word, not two pulses in a row).
    ``trial_bits`` are DOUT bits, least significant first, that carry the
    trial index modulo 2**len(trial_bits) on every such word. Reserved
    events are refused when the session is built: not all are tied to a flip.
    """

    event_bits: dict[str, int]
    trial_bits: list[int] = []

    @model_validator(mode="after")
    def _valid(self) -> VisualTriggerConfig:
        if not self.event_bits:
            raise ValueError("visual_trigger.event_bits names no event")
        bits = self.bits()
        wrong = sorted(bit for bit in set(bits) if not 0 <= bit < DATAPIXX_DOUT_BITS)
        if wrong:
            raise ValueError(
                f"visual_trigger bits are DOUT 0-{DATAPIXX_DOUT_BITS - 1}; not "
                f"{', '.join(map(str, wrong))}"
            )
        twice = sorted(bit for bit in set(bits) if bits.count(bit) > 1)
        if twice:
            raise ValueError(
                f"visual_trigger: DOUT {', '.join(map(str, twice))} named more than once; "
                f"each event and each trial bit needs its own line"
            )
        return self

    def bits(self) -> list[int]:
        """Every DOUT bit the word uses."""
        return [*self.event_bits.values(), *self.trial_bits]

    def mask(self) -> int:
        mask = 0
        for bit in self.bits():
            mask |= 1 << bit
        return mask

    def word(self, events: Iterable[str], trial_index: int) -> int:
        """The word for a flip carrying ``events``: 0 when none is mapped."""
        word = 0
        for name in events:
            bit = self.event_bits.get(name)
            if bit is not None:
                word |= 1 << bit
        if word:
            for position, bit in enumerate(self.trial_bits):
                if trial_index >> position & 1:
                    word |= 1 << bit
        return word

    def decode(self, word: int) -> tuple[list[str], int | None]:
        """The events in ``word`` and its trial index modulo
        2**len(trial_bits); None when the rig set no trial bits."""
        events = sorted(name for name, bit in self.event_bits.items() if word >> bit & 1)
        if not self.trial_bits:
            return events, None
        trial = sum((word >> bit & 1) << position for position, bit in enumerate(self.trial_bits))
        return events, trial


# The row a sync output worker writes for every output it made
# (devices/sync.py). Never mapped to a line itself.
SYNC_OUTPUT_EVENT = "SYNC_OUTPUT"

# One NI-DAQ digital line, as ``sync.lines`` names it.
_NIDAQ_LINE_RE = re.compile(r"^(?P<device>[^/\s]+)/port\d+/line\d+$")


class SyncLevelConfig(Model):
    """A line an event sets HIGH and leaves high until another event clears
    it (``sync.event_levels``). ``clear_on`` names the events that take it
    LOW again; a level nothing clears is refused."""

    line: str
    clear_on: list[str]

    @model_validator(mode="after")
    def _valid(self) -> SyncLevelConfig:
        if not self.clear_on:
            raise ValueError(
                f"the level on {self.line} has no clear_on event: a line set HIGH and never "
                f"cleared marks one event and then nothing"
            )
        if len(set(self.clear_on)) != len(self.clear_on):
            raise ValueError(f"the level on {self.line} names a clear_on event twice")
        return self


class SyncCodeWordConfig(Model):
    """A strobed code word on spare digital lines (``sync.code_word``;
    worker output only; docs/nidaq-event-lines.md).

    ``events`` maps an event to the payload key whose integer is written
    (``{STIM_ON: code}``). ``lines`` are the word's lines, least significant
    bit first; ``strobe`` is an optional line raised with every word, zero
    included, that tells a decoder when to read. The word, the strobe and
    the event's own pulse are one write. Every line of a word is HIGH for
    ``pulse_ms`` (the rig's ``sync.pulse_ms`` when not given) and all of them
    then stay LOW for ``holdoff_ms`` (one pulse width when not given) before
    the next word, so two words cannot overlap in a recording.
    """

    lines: list[str]
    strobe: str | None = None
    events: dict[str, str]
    pulse_ms: float | None = None
    holdoff_ms: float | None = None

    @model_validator(mode="after")
    def _valid(self) -> SyncCodeWordConfig:
        if not self.lines:
            raise ValueError("sync.code_word.lines names no line")
        if len(set(self.lines)) != len(self.lines):
            raise ValueError("sync.code_word.lines names a line twice")
        if self.strobe is not None and self.strobe in self.lines:
            raise ValueError(f"sync.code_word.strobe ({self.strobe}) is also one of its code lines")
        if not self.events:
            raise ValueError("sync.code_word.events names no event (for example STIM_ON: code)")
        if any(not key.strip() for key in self.events.values()):
            raise ValueError("sync.code_word.events: a payload key cannot be empty")
        if self.pulse_ms is not None and not self.pulse_ms > 0:
            raise ValueError("sync.code_word.pulse_ms must be > 0")
        if self.holdoff_ms is not None and not self.holdoff_ms > 0:
            raise ValueError("sync.code_word.holdoff_ms must be > 0")
        return self

    @property
    def max_code(self) -> int:
        """The largest code the lines can carry."""
        return (1 << len(self.lines)) - 1

    def all_lines(self) -> list[str]:
        """The code lines, then the strobe when there is one."""
        return [*self.lines, *([self.strobe] if self.strobe is not None else [])]

    def check_code(self, value: object, what: str = "the code") -> int:
        """``value`` as a code these lines can carry, or a ValueError saying
        why not. A bool is not a code."""
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{what} must be a whole number, got {value!r}")
        if not 0 <= value <= self.max_code:
            raise ValueError(
                f"{what} {value} does not fit sync.code_word's {len(self.lines)} line(s): "
                f"they carry 0 to {self.max_code}"
            )
        return value


class SyncHwConfig(Model):
    """TTL sync outputs: ``nidaq`` pulses real digital lines for an external
    recording system, ``simulated`` records them, ``none`` disables sync.

    ``event_lines`` maps the *experiment's own* event names to physical
    lines, e.g. ``{"STIM_ON": "Dev1/port0/line0"}``. It is the single source
    of truth for which events reach hardware: an event with no entry pulses
    nothing, by design. Keys are validated against the experiment's
    EventSchema when the session is built (session/builder.py).

    ``output: worker`` (opt-in; docs/nidaq-event-lines.md) writes the lines
    from an ordered output thread instead of on the caller's: an event
    returns at once, the events of one flip are one word, and every rise and
    fall is put on the record with its host time (SYNC_OUTPUT). It needs
    ``lines``: every line of the device this rig drives, in word order, each
    with the bit of the recording's digital word it is wired to, or null for
    a line that is not recorded. Nothing about a line is assumed. With it,
    ``event_levels`` gives an event a level (set HIGH, cleared by another
    event) instead of a pulse, and ``event_pulse_ms`` gives a pulsed event
    its own width.
    """

    backend: Literal["nidaq", "simulated", "none", "datapixx"]
    pulse_ms: float = 2.0
    event_lines: dict[str, str] = {}
    # "inline", the default: each pulse is written and timed on the thread
    # that emitted the event, as before. "worker": see the class docstring.
    output: Literal["inline", "worker"] = "inline"
    # Worker output only. Line -> bit of the recording's digital word, or
    # null when the recording does not sample it. The order is the word's.
    lines: dict[str, int | None] = {}
    # Worker output only. Event -> the line it holds HIGH until cleared.
    event_levels: dict[str, SyncLevelConfig] = {}
    # Worker output only. Event (in event_lines) -> its own pulse width.
    event_pulse_ms: dict[str, float] = {}
    # None, the default: no hardware-latched word; event_lines pulse as before.
    visual_trigger: VisualTriggerConfig | None = None
    # Which bit of the recording's digital word each event's output is wired
    # to, for offline alignment only (analysis/sync.py); nothing in a session
    # reads it. Empty, the default: the output's own number is assumed.
    recorded_bits: dict[str, int] = {}
    # Worker output only. None, the default: no code word. Its lines'
    # recorded bits are the ones ``lines`` states.
    code_word: SyncCodeWordConfig | None = None

    @model_serializer(mode="wrap")
    def _without_absent_code_word(self, handler: Any) -> dict[str, Any]:
        # A rig without a code word is written exactly as before the key
        # existed: its snapshot and rig.yaml do not gain a null.
        data: dict[str, Any] = handler(self)
        if self.code_word is None:
            data.pop("code_word", None)
        return data

    @model_validator(mode="after")
    def _valid(self) -> SyncHwConfig:
        outputs = set(self.event_lines) | set(self.event_levels)
        if self.visual_trigger is not None:
            outputs |= set(self.visual_trigger.event_bits)
        unknown = sorted(set(self.recorded_bits) - outputs)
        if unknown:
            raise ValueError(
                f"sync.recorded_bits names {', '.join(unknown)}, which no sync output "
                f"carries (sync.event_lines, sync.event_levels, "
                f"sync.visual_trigger.event_bits)"
            )
        bad = sorted(name for name, bit in self.recorded_bits.items() if not 0 <= bit <= 127)
        if bad:
            raise ValueError(f"sync.recorded_bits of {', '.join(bad)} must be 0 or more")
        taken = sorted(self.recorded_bits.values())
        if len(set(taken)) != len(taken):
            raise ValueError(
                "sync.recorded_bits gives two events the same bit; their pulses would "
                "be indistinguishable in the recording"
            )
        if self.pulse_ms <= 0:
            raise ValueError("pulse_ms must be > 0")
        trigger = self.visual_trigger
        if trigger is not None:
            if self.backend not in ("datapixx", "simulated"):
                raise ValueError(
                    f"sync.visual_trigger needs sync backend 'datapixx' (the word is latched "
                    f"on the {DATAPIXX_DEVICE}'s video sync) or 'simulated'; not "
                    f"{self.backend!r}. An NI-DAQ line is pulsed by software after the flip"
                )
            both = sorted(set(trigger.event_bits) & set(self.event_lines))
            if both:
                raise ValueError(
                    f"{', '.join(both)} in both sync.event_lines and sync.visual_trigger."
                    f"event_bits: one event, one mark"
                )
            pulsed = {datapixx_sync_bit(line) for line in self.event_lines.values()}
            shared = sorted(bit for bit in set(trigger.bits()) if bit in pulsed)
            if self.backend == "datapixx" and shared:
                raise ValueError(
                    f"DOUT {', '.join(map(str, shared))} used by both sync.event_lines and "
                    f"sync.visual_trigger; one line cannot carry both"
                )
        if self.backend == "datapixx":
            wrong = sorted(
                line for line in set(self.event_lines.values()) if datapixx_sync_bit(line) is None
            )
            if wrong:
                raise ValueError(
                    f"sync backend 'datapixx' lines are {DATAPIXX_DEVICE}/dout<N>, N 0-"
                    f"{DATAPIXX_DOUT_BITS - 1}; not {', '.join(map(repr, wrong))}"
                )
        self._valid_worker_output()
        return self

    def _valid_worker_output(self) -> None:
        """What ``output: worker`` and its line semantics need, refused here
        so a rig that cannot mark what it says it marks never starts."""
        if self.output != "worker":
            needs = [
                name
                for name, value in (
                    ("lines", self.lines),
                    ("event_levels", self.event_levels),
                    ("event_pulse_ms", self.event_pulse_ms),
                    ("code_word", self.code_word),
                )
                if value
            ]
            if needs:
                raise ValueError(
                    f"sync.{', sync.'.join(needs)} need sync.output: worker (the inline "
                    f"output pulses one line per event and nothing else)"
                )
            return
        if self.backend == "datapixx":
            raise ValueError(
                f"sync.output: worker is for NI-DAQ lines (backend 'nidaq', or 'simulated' "
                f"/ 'none' standing in for one); the {DATAPIXX_DEVICE} lines are pulsed inline"
            )
        if self.visual_trigger is not None:
            raise ValueError("sync.output: worker and sync.visual_trigger cannot be combined")
        if not self.lines:
            raise ValueError(
                "sync.output: worker needs sync.lines: every line this rig drives, in word "
                "order, each with its recorded bit or null. No line is assumed"
            )
        devices = set()
        for line in self.lines:
            match = _NIDAQ_LINE_RE.match(line)
            if match is None:
                raise ValueError(
                    f"sync.lines: {line!r} is not one NI-DAQ line (<device>/port<N>/line<M>)"
                )
            devices.add(match["device"])
        if len(devices) > 1:
            raise ValueError(
                f"sync.lines are on {len(devices)} devices ({', '.join(sorted(devices))}); "
                f"one word is one write to one device"
            )
        bits = [bit for bit in self.lines.values() if bit is not None]
        if any(not 0 <= bit <= 127 for bit in bits):
            raise ValueError("sync.lines: a recorded bit must be 0 to 127, or null")
        if len(set(bits)) != len(bits):
            raise ValueError("sync.lines gives two lines the same recorded bit")
        if SYNC_OUTPUT_EVENT in outputs_of(self) or any(
            SYNC_OUTPUT_EVENT in level.clear_on for level in self.event_levels.values()
        ):
            raise ValueError(
                f"{SYNC_OUTPUT_EVENT} is the record of an output and cannot drive a line"
            )
        both = sorted(set(self.event_lines) & set(self.event_levels))
        if both:
            raise ValueError(
                f"{', '.join(both)} in both sync.event_lines (a pulse) and sync.event_levels "
                f"(a level): one event, one mark"
            )
        used = {**self.event_lines, **{e: lv.line for e, lv in self.event_levels.items()}}
        absent = sorted({line for line in used.values() if line not in self.lines})
        if absent:
            raise ValueError(
                f"{', '.join(absent)} not in sync.lines ({', '.join(self.lines)}): an event "
                f"on a line the rig does not drive would never be marked"
            )
        pulse_lines = set(self.event_lines.values())
        level_lines = [level.line for level in self.event_levels.values()]
        fought = sorted(pulse_lines & set(level_lines))
        if fought:
            raise ValueError(
                f"{', '.join(fought)} carries both a pulse and a level: a pulse while the "
                f"level is HIGH shows no rise, and its fall would end the level"
            )
        twice = sorted({line for line in level_lines if level_lines.count(line) > 1})
        if twice:
            raise ValueError(
                f"{', '.join(twice)} is the level of more than one event: the second would "
                f"find it already HIGH and mark nothing"
            )
        for event, level in self.event_levels.items():
            if event in level.clear_on:
                raise ValueError(f"sync.event_levels: {event} both sets and clears {level.line}")
        stray = sorted(set(self.event_pulse_ms) - set(self.event_lines))
        if stray:
            raise ValueError(
                f"sync.event_pulse_ms names {', '.join(stray)}, which sync.event_lines does "
                f"not pulse"
            )
        if any(not width > 0 for width in self.event_pulse_ms.values()):
            raise ValueError("sync.event_pulse_ms: a pulse width must be > 0")
        self._valid_code_word()
        # recorded_bits is what offline alignment reads, per event; lines is
        # what the rig says is wired. They must say the same thing.
        for event, line in sorted(used.items()):
            wired, stated = self.lines[line], self.recorded_bits.get(event)
            if wired is None and stated is not None:
                raise ValueError(
                    f"sync.recorded_bits gives {event} bit {stated}, but sync.lines says "
                    f"{line} is not recorded"
                )
            if wired is not None and stated != wired:
                said = "does not name it" if stated is None else f"says bit {stated}"
                raise ValueError(
                    f"{event} is on {line}, recorded on bit {wired} (sync.lines), but "
                    f"sync.recorded_bits {said}: set recorded_bits.{event}: {wired}. Every "
                    f"recorded output needs its bit there, and an event that shares a "
                    f"recorded line with another cannot be told apart in the recording"
                )

    def _valid_code_word(self) -> None:
        word = self.code_word
        if word is None:
            return
        absent = sorted(line for line in word.all_lines() if line not in self.lines)
        if absent:
            raise ValueError(
                f"sync.code_word uses {', '.join(absent)}, not in sync.lines "
                f"({', '.join(self.lines)})"
            )
        marks = set(self.event_lines.values()) | {lv.line for lv in self.event_levels.values()}
        shared = sorted(set(word.all_lines()) & marks)
        if shared:
            raise ValueError(
                f"{', '.join(shared)} is both a sync.code_word line and an event's line: a "
                f"word and an event mark on one line cannot be told apart"
            )
        if SYNC_OUTPUT_EVENT in word.events:
            raise ValueError(
                f"{SYNC_OUTPUT_EVENT} is the record of an output and cannot carry a code word"
            )
        if word.strobe is None:
            blind = sorted(event for event in word.events if event not in self.event_lines)
            if blind:
                raise ValueError(
                    f"sync.code_word writes a word with {', '.join(blind)}, which pulses no "
                    f"line, and there is no strobe: nothing would say when to read the "
                    f"word. Give sync.code_word.strobe, or the event a line in "
                    f"sync.event_lines"
                )

    def code_word_pulse_ms(self) -> float:
        """How long a code word's lines are HIGH."""
        word = self.code_word
        return self.pulse_ms if word is None or word.pulse_ms is None else word.pulse_ms

    def code_word_holdoff_ms(self) -> float:
        """How long every code line stays LOW after a word before the next."""
        word = self.code_word
        if word is not None and word.holdoff_ms is not None:
            return word.holdoff_ms
        return self.code_word_pulse_ms()

    def pulse_ms_of(self, event: str) -> float:
        """The pulse width of ``event``: its own, else the rig's."""
        return self.event_pulse_ms.get(event, self.pulse_ms)


def outputs_of(cfg: SyncHwConfig) -> set[str]:
    """The events a software-written sync line marks: pulses and levels."""
    return set(cfg.event_lines) | set(cfg.event_levels)


class RewardPulses(Model):
    """One reward delivery: a train of ``n_pulses`` pulses of ``pulse_ms``
    separated by ``inter_pulse_ms``. Pulse width is what sets the volume
    delivered, so it is configuration, never a hard-coded constant.

    ``volume_ul`` asks for an amount instead of a count: the session turns it
    into ``n_pulses`` of ``pulse_ms`` from the rig's measured µL per pulse of
    that width (config/reward_calibration.py), and refuses to start when that
    width was never measured on the rig's line. Left None, ``n_pulses`` is
    the delivery, as before."""

    n_pulses: int = 2
    pulse_ms: int = 200
    inter_pulse_ms: int = 200
    volume_ul: float | None = None

    @model_validator(mode="after")
    def _valid(self) -> RewardPulses:
        for name in ("n_pulses", "pulse_ms", "inter_pulse_ms"):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must be >= 0")
        if self.volume_ul is not None and not self.volume_ul > 0:
            raise ValueError("volume_ul must be > 0 (leave it out to give n_pulses instead)")
        return self


class RecordingConfig(Model):
    """The neural/physiological recorder running alongside this session.

    alhazen never records that data; it records where to find it. ``data_dir``
    is where the acquisition software writes, and ``run_glob`` the naming
    convention this rig uses, so a run directory can point at its own
    external recording (devices/recording.py).
    """

    backend: Literal["spikeglx", "simulated"]
    data_dir: Path = Path(".")
    run_glob: str = "*_g0"
    # Whether the session asks SpikeGLX's command server if it is acquiring
    # AND saving, and to which run and file (devices/recording.py).
    # "off", the default: nothing is asked, as before this existed.
    # "record": asked at session start and between trials, written down,
    # nothing refused. "require": also, the session does not start unless
    # the recorder is verified to be saving.
    verify: Literal["off", "record", "require"] = "off"
    host: str = "127.0.0.1"
    port: int = 4142
    # The SpikeGLX run name this rig's sessions are to be saved under. None:
    # any run name is accepted, and recorded.
    expected_run: str | None = None
    # How often the background thread asks. The session never waits on it.
    poll_s: float = 2.0

    @model_validator(mode="after")
    def _valid(self) -> RecordingConfig:
        if not self.run_glob:
            raise ValueError("run_glob must name the recording run's directory pattern")
        if self.verify != "off" and self.backend != "spikeglx":
            raise ValueError(
                f"recording.verify is {self.verify!r} on the {self.backend!r} backend, "
                f"which has no recorder to ask: only spikeglx can be verified"
            )
        if not 1 <= self.port <= 65535:
            raise ValueError(f"recording.port must be 1..65535, got {self.port}")
        if not (math.isfinite(self.poll_s) and self.poll_s > 0):
            raise ValueError(f"recording.poll_s must be a positive number, got {self.poll_s}")
        if self.expected_run is not None and not self.expected_run.strip():
            raise ValueError("recording.expected_run is empty; leave it out to accept any run")
        return self


# Which fields on SpikeSourceConfig each backend actually reads, enforced
# the same way EyeTrackerConfig enforces its split: a field set on a backend
# that never reads it is a config error, because the experimenter who wrote
# it believes they configured something and nothing at runtime would say
# otherwise.
#
# Stated as "what this backend uses" rather than "what only this backend
# uses" because one field is genuinely shared: fetch_interval_ms paces the
# background poll loop, and two of the three backends run one.
SPIKEGLX_FIELDS = (
    "host",
    "port",
    "stream",
    "channels",
    "fetch_interval_ms",
    "threshold_sigmas",
    "hp_window_ms",
    "refractory_ms",
    "car",
)
SIMULATED_SPIKES_FIELDS = (
    "sim_channels",
    "sim_rf_centers_dva",
    "sim_rf_sigma_dva",
    "sim_baseline_hz",
    "sim_peak_hz",
    "sim_latency_ms",
    "sim_duration_ms",
    "sim_respond_to",
    "sim_seed",
)
SORTED_STREAM_FIELDS = (
    "address",
    "fetch_interval_ms",
    "heartbeat_timeout_ms",
    "delay_reference",
)
BACKEND_FIELDS = {
    "spikeglx": SPIKEGLX_FIELDS,
    "simulated": SIMULATED_SPIKES_FIELDS,
    "sorted_stream": SORTED_STREAM_FIELDS,
}

# A ZeroMQ endpoint: a transport, then an address. Validated at load time so
# a bare "host:port" — which zmq.connect() accepts and then never receives
# anything on — fails with the file open.
_ZMQ_ADDRESS_RE = r"^(tcp|ipc|inproc|pgm|epgm)://.+$"

# "all", or comma-separated entries of "N" / "N:M" (inclusive), e.g.
# "0:383", "0:127,256:383", "5,9,12". Validated at load time so a malformed
# list fails with the file open, not mid-session.
_CHANNELS_RE = r"^(all|\d+(:\d+)?(,\d+(:\d+)?)*)$"


class SorterDelayReferenceConfig(Model):
    """What a sorter's delay is measured against (devices/sorter_delay.py).

    The sorter says which sample its output is complete up to. How long ago
    that sample was acquired cannot be learned from the sorter's own
    messages, nor from when they arrive: it needs the acquisition's own
    position, asked of the acquisition. ``spikeglx`` asks SpikeGLX's command
    server for the stream's sample count, which places that stream's sample
    clock on the session clock independently of the sorter. ``stream`` must
    be the stream the sorter's sample indices count, and the sorter must
    name it in its messages. Without this section the delay is reported as
    unknown.
    """

    source: Literal["spikeglx"] = "spikeglx"
    host: str = "127.0.0.1"
    port: int = 4142
    stream: str = "imec0"
    poll_ms: float = 200.0

    @model_validator(mode="after")
    def _valid(self) -> SorterDelayReferenceConfig:
        if not self.host.strip():
            raise ValueError("spikes delay_reference host must not be blank")
        if not 1024 <= self.port <= 65535:
            raise ValueError("spikes delay_reference port must be between 1024 and 65535")
        if not re.match(r"^(imec\d+|nidq|obx\d+)$", self.stream):
            raise ValueError(
                f"spikes delay_reference stream {self.stream!r} must be 'imec<N>', "
                f"'obx<N>' or 'nidq'"
            )
        if not (math.isfinite(self.poll_ms) and self.poll_ms > 0):
            raise ValueError("spikes delay_reference poll_ms must be > 0")
        return self


class SpikeSourceConfig(Model):
    """A live spike stream read *during* the session, for online analysis.

    Distinct from ``RecordingConfig`` on purpose: that one records where the
    acquisition host's files land so a run can be found and aligned
    afterwards; this one opens a network connection to the running
    acquisition and streams samples back live. A rig doing chronic
    recordings typically configures both.

    Three backends:

    - ``spikeglx`` connects to SpikeGLX's remote command server (Options →
      Command Server in SpikeGLX; default port 4142) through the official
      SpikeGLX-CPP-SDK Python bindings, fetches the stream in the
      background, and turns it into threshold-crossing spikes
      (:mod:`alhazen.neural.detect`);
    - ``sorted_stream`` subscribes to an external real-time sorter
      publishing already-sorted units over ZeroMQ, so the rows a live
      analysis sees are units rather than channels (see
      ``docs/live-spikes.md`` for the wire contract);
    - ``simulated`` invents spikes from configured ground-truth receptive
      fields, driven by the session's own stimulus events — which is what
      lets the whole live pipeline run, and be tested, with no probe in any
      brain.
    """

    backend: Literal["spikeglx", "simulated", "sorted_stream"]

    # --- spikeglx ------------------------------------------------------
    host: str = "127.0.0.1"  # the machine SpikeGLX runs on
    port: int = 4142  # SpikeGLX's command-server port
    # Which stream to read: "imec0", "imec1", ... for Neuropixels probes,
    # "nidq" for the NI-DAQ stream, "obx0", ... for a OneBox.
    stream: str = "imec0"
    # Which channels to monitor: "all" (every AP channel of an imec stream),
    # or an explicit list of entries "N" / "N:M" (inclusive), e.g. "0:383".
    channels: str = "all"
    fetch_interval_ms: float = 200.0
    # Detection: threshold at -threshold_sigmas x the robust noise estimate,
    # after a moving-average high-pass and (optionally) a common-average
    # reference across channels (alhazen.neural.detect).
    threshold_sigmas: float = 4.5
    hp_window_ms: float = 5.0
    refractory_ms: float = 1.0
    car: bool = True

    # --- simulated -----------------------------------------------------
    sim_channels: int = 8
    # Ground-truth receptive-field centres, one (x, y) in centered dva per
    # channel. None lays the channels out deterministically on a spiral, so
    # a quick simulation needs no hand-placed geometry.
    sim_rf_centers_dva: tuple[tuple[float, float], ...] | None = None
    sim_rf_sigma_dva: float = 1.5
    sim_baseline_hz: float = 3.0
    sim_peak_hz: float = 60.0
    sim_latency_ms: float = 40.0
    sim_duration_ms: float = 80.0
    # The stimulus event a simulated channel responds to. Its payload must
    # carry the flash position as ``x_dva``/``y_dva`` (the RF-mapping
    # template's PROBE_ON does). Validated against the experiment's own
    # event schema at session build, like every config key that names one.
    sim_respond_to: str = "PROBE_ON"
    sim_seed: int = 0

    # --- sorted_stream -------------------------------------------------
    # The sorter's ZeroMQ PUB endpoint. It publishes; alhazen subscribes.
    address: str = "tcp://127.0.0.1:5556"
    # How long the stream may go completely silent before that is a fault.
    # A sorter that stopped publishing must never read as "the neurons went
    # quiet", so the contract asks it to heartbeat at least every 200 ms and
    # this is the ten-fold margin on that.
    heartbeat_timeout_ms: float = 2000.0
    # What the sorter's delay is measured against. None, the default: the
    # delay is reported as unknown, never estimated from message arrival.
    delay_reference: SorterDelayReferenceConfig | None = None

    @model_validator(mode="after")
    def _valid(self) -> SpikeSourceConfig:
        self._reject_other_backend_fields()
        if not 1024 <= self.port <= 65535:
            raise ValueError("spikes port must be between 1024 and 65535")
        if not re.match(_ZMQ_ADDRESS_RE, self.address):
            raise ValueError(
                f"spikes address {self.address!r} must be a ZeroMQ endpoint with a "
                f"transport, e.g. 'tcp://192.168.1.50:5556'"
            )
        if self.heartbeat_timeout_ms <= 0:
            raise ValueError("spikes heartbeat_timeout_ms must be > 0")
        if not re.match(_CHANNELS_RE, self.channels):
            raise ValueError(
                f"spikes channels {self.channels!r} must be 'all' or comma-separated "
                f"'N' / 'N:M' entries, e.g. '0:383' or '0,5,9'"
            )
        if not re.match(r"^(imec\d+|nidq|obx\d+)$", self.stream):
            raise ValueError(f"spikes stream {self.stream!r} must be 'imec<N>', 'obx<N>' or 'nidq'")
        for name in ("fetch_interval_ms", "threshold_sigmas", "hp_window_ms"):
            if getattr(self, name) <= 0:
                raise ValueError(f"spikes {name} must be > 0")
        if self.refractory_ms < 0:
            raise ValueError("spikes refractory_ms must be >= 0")
        if self.sim_channels < 1:
            raise ValueError("spikes sim_channels must be >= 1")
        if self.sim_rf_centers_dva is not None and len(self.sim_rf_centers_dva) != (
            self.sim_channels
        ):
            raise ValueError(
                f"spikes sim_rf_centers_dva lists {len(self.sim_rf_centers_dva)} centres for "
                f"sim_channels={self.sim_channels} — one (x, y) per simulated channel"
            )
        for name in ("sim_rf_sigma_dva", "sim_peak_hz", "sim_duration_ms"):
            if getattr(self, name) <= 0:
                raise ValueError(f"spikes {name} must be > 0")
        for name in ("sim_baseline_hz", "sim_latency_ms"):
            if getattr(self, name) < 0:
                raise ValueError(f"spikes {name} must be >= 0")
        return self

    def _reject_other_backend_fields(self) -> None:
        # model_fields_set holds only the keys the YAML actually supplied,
        # so untouched defaults for the other backends stay silent while a
        # value someone typed on purpose is refused by name.
        every = set().union(*BACKEND_FIELDS.values())
        wrong = every - set(BACKEND_FIELDS[self.backend])
        named = sorted(wrong & self.model_fields_set)
        if named:
            raise ValueError(
                f"spikes backend {self.backend!r} ignores {', '.join(named)} — "
                f"remove {'them' if len(named) > 1 else 'it'}, or change the backend"
            )


def backend_ignored_fields() -> dict[str, dict[str, list[str]]]:
    """The fields each backend of a device refuses, by the device's dotted
    path in a rig and then by backend: what an editor that changes a backend
    has to take out with it, since a rig that sets one of them is rejected."""
    spikes = set().union(*BACKEND_FIELDS.values())
    return {
        "devices.eyetracker": {
            backend: sorted(fields) for backend, fields in EYETRACKER_IGNORED_FIELDS.items()
        },
        "devices.reward": {"nidaq": sorted(REWARD_DATAPIXX_ONLY_FIELDS)},
        "devices.spikes": {
            backend: sorted(spikes - set(fields)) for backend, fields in BACKEND_FIELDS.items()
        },
    }


class ResponseConfig(Model):
    """How the subject's key presses are read.

    ``event`` is the window's key queue, as before this section existed:
    every keyboard attached, and no time for a press beyond the frame it was
    read on. ``ptb`` reads PsychoPy's psychtoolbox keyboard, which stamps each
    key-down, so the trial record carries a reaction time from the press's own
    time beside the frame-based one. Opt-in: a rig with no ``response``
    section reads keys as it always did.

    ``device`` or ``device_name`` reads the subject's answers from one
    keyboard or response box. ``device_name`` must equal the device's whole
    product name (case is ignored) and match exactly one attached keyboard;
    the session is refused otherwise, listing the names attached.
    """

    backend: Literal["event", "ptb"] = "event"
    # The subject's own keyboard or response box, when it is not to be every
    # keyboard attached: its psychtoolbox device index, or its product name
    # (which survives a replug; the index may not). The name is the whole
    # product name, compared without regard to case; part of a name is not a
    # match, and a name two attached keyboards share is refused. ptb only,
    # and not on Windows, where psychtoolbox reads all keyboards as one. The
    # experimenter's command keys are still read from every keyboard.
    device: int | None = None
    device_name: str | None = None
    # A press's timestamp is placed on the session clock by comparing the two
    # clocks; this is the widest comparison still accepted. A press compared
    # more loosely is recorded as "unsynchronized", with no keyboard time.
    max_sync_uncertainty_ms: float = 0.5

    @model_validator(mode="after")
    def _device_needs_ptb(self) -> ResponseConfig:
        if self.device is not None and self.device_name is not None:
            raise ValueError("devices.response: give device or device_name, not both")
        if self.backend != "ptb" and (self.device is not None or self.device_name is not None):
            raise ValueError(
                "devices.response: device and device_name need backend 'ptb'; the window's "
                "key queue cannot tell keyboards apart"
            )
        if self.device is not None and self.device < 0:
            raise ValueError("devices.response.device must be a device index of 0 or more")
        if self.device_name is not None and not self.device_name.strip():
            raise ValueError("devices.response.device_name must not be empty")
        if not self.max_sync_uncertainty_ms > 0:
            raise ValueError("devices.response.max_sync_uncertainty_ms must be > 0")
        return self


class FeedbackConfig(Model):
    """Opt-in UDP or simulated online feedback; no implicit port or cadence."""

    backend: Literal["udp", "simulated"]
    packet_schema: Literal["prestim_classifier_v1", "fs_rs_states_v1"]
    port: int | None = Field(default=None, ge=1, le=65535, strict=True)
    bind_scope: Literal["loopback", "all_interfaces"] = "loopback"
    required: bool = False
    max_age_ms: float = Field(gt=0, allow_inf_nan=False)
    sample_rate_hz: float = Field(gt=0, allow_inf_nan=False)
    expected_bin_samples: int = Field(gt=0, strict=True)
    restart_backjump_bins: int = Field(gt=0, strict=True)
    suspected_restart_count: int = Field(ge=2, strict=True)
    poll_limit: int = Field(default=128, gt=0, strict=True)

    @model_validator(mode="after")
    def _valid(self) -> FeedbackConfig:
        if self.backend == "udp" and self.port is None:
            raise ValueError("devices.feedback.port must be explicit for UDP")
        if self.backend == "simulated" and (self.port is not None or self.bind_scope != "loopback"):
            raise ValueError("simulated feedback does not bind a UDP socket")
        return self


# The row the analog event output writes for every pulse it was asked for
# (devices/analog_events.py). Never the trigger of a pulse itself.
ANALOG_EVENT_OUTPUT_EVENT = "ANALOG_EVENT_OUTPUT"

# What an NI-DAQ analog-output channel is opened for, here and by the analog
# reward (devices/reward.py): 0 V at rest, at most 10 V.
ANALOG_OUTPUT_MAX_V = 10.0
_NIDAQ_AO_RE = re.compile(r"^ao\d+$")


class AnalogPulseConfig(Model):
    """One named pulse of ``devices.analog_events``: the experiment event
    that asks for it and how long the channel stays at ``voltage``, as
    ``samples`` of the channel's clock or as ``ms`` (exactly one of them;
    ``ms`` must be a whole number of samples at ``rate_hz``)."""

    event: str = Field(min_length=1)
    samples: int | None = Field(default=None, gt=0)
    ms: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _one_length(self) -> AnalogPulseConfig:
        if (self.samples is None) == (self.ms is None):
            raise ValueError(
                f"the pulse on {self.event} needs exactly one of samples and ms: a pulse "
                f"with no length, or with two, is not played"
            )
        if self.ms is not None and not math.isfinite(self.ms):
            raise ValueError(f"the pulse on {self.event} has a length that is not a number")
        return self

    def n_samples(self, rate_hz: int) -> int:
        if self.samples is not None:
            return self.samples
        assert self.ms is not None
        exact = self.ms * rate_hz / 1000.0
        return round(exact) if abs(exact - round(exact)) < 1e-9 else 0


class AnalogEventsConfig(Model):
    """Short analog voltage pulses on one NI-DAQ analog-output channel, as
    backup trial markers for a recording system (docs/analog-events.md).

    Off unless ``enabled: true``. Nothing about the output has a default,
    because the value that is right for one rig is wrong for the next:
    ``device`` and ``channel`` (``ao<N>``) name the output as wired,
    ``rate_hz`` is its sample clock, ``voltage`` the level of a pulse (the
    channel rests at 0 V), and ``pulses`` names each pulse, the event that
    asks for it and its length. Every pulse is written as one 0 V sample,
    the pulse, and five 0 V samples.

    The channel shares the device's analog-output timing with an analog
    NI-DAQ reward on the same device, and the two never run at once: a
    reward waits ``reward_wait_ms`` for a pulse that is queued or playing
    (0, the default: not at all), then has it stopped, and starts once the
    pulse's tasks are closed. A pulse asked for while a reward is playing
    starts when the reward ends, or is not played at all once it would
    start more than ``max_start_delay_ms``
    late. ``simulated`` plays the same pulses on no device."""

    enabled: bool = False
    backend: Literal["nidaq", "simulated"] = "nidaq"
    device: str = Field(min_length=1)
    channel: str
    rate_hz: int = Field(gt=0, le=1_000_000)
    voltage: float
    pulses: dict[str, AnalogPulseConfig]
    reward_wait_ms: int = Field(default=0, ge=0, le=1000)
    max_start_delay_ms: int = Field(default=500, ge=0, le=10_000)

    @model_validator(mode="after")
    def _valid(self) -> AnalogEventsConfig:
        if "/" in self.device or any(c.isspace() for c in self.device):
            raise ValueError(
                f"analog_events.device is the NI-DAQ device name alone (as in 'Dev1'), "
                f"not {self.device!r}: the channel is named separately"
            )
        if not _NIDAQ_AO_RE.match(self.channel):
            raise ValueError(
                f"analog_events.channel must be an analog output, ao<N>, not {self.channel!r}"
            )
        if not (math.isfinite(self.voltage) and 0.0 < self.voltage <= ANALOG_OUTPUT_MAX_V):
            raise ValueError(
                f"analog_events.voltage {self.voltage:g} V is outside what the channel is "
                f"opened for: above 0 V (its resting level), at most {ANALOG_OUTPUT_MAX_V:g} V"
            )
        if not self.pulses:
            raise ValueError("analog_events.pulses names no pulse: there is nothing to play")
        seen: dict[str, str] = {}
        for name, pulse in self.pulses.items():
            if pulse.event in (ANALOG_EVENT_OUTPUT_EVENT, SYNC_OUTPUT_EVENT):
                raise ValueError(
                    f"analog_events.pulses.{name}: {pulse.event} is the record of an output "
                    f"and cannot ask for a pulse"
                )
            if pulse.event in seen:
                raise ValueError(
                    f"analog_events.pulses.{name} and {seen[pulse.event]} are both asked for "
                    f"by {pulse.event}: one event plays one pulse"
                )
            seen[pulse.event] = name
            if pulse.n_samples(self.rate_hz) < 1:
                raise ValueError(
                    f"analog_events.pulses.{name}: {pulse.ms:g} ms is not a whole number of "
                    f"samples at {self.rate_hz} Hz; give the length in samples, or in ms "
                    f"the clock can play"
                )
        return self

    def pulse_samples(self) -> dict[str, int]:
        """Pulse name -> samples at ``voltage``."""
        return {name: pulse.n_samples(self.rate_hz) for name, pulse in self.pulses.items()}


class DevicesConfig(Model):
    """Which device classes this rig has. ``None`` means "absent on this
    rig" — a display-only rig (a laptop, a psychophysics booth with no
    tracker) leaves them all None and every device seam stays unwired."""

    eyetracker: EyeTrackerConfig | None = None
    reward: RewardHwConfig | None = None
    sync: SyncHwConfig | None = None
    recording: RecordingConfig | None = None
    spikes: SpikeSourceConfig | None = None
    feedback: FeedbackConfig | None = None
    # None = the window's key queue, as before (ResponseConfig).
    response: ResponseConfig | None = None
    # None, or enabled: false = no analog event pulses (AnalogEventsConfig).
    analog_events: AnalogEventsConfig | None = None

    @model_validator(mode="after")
    def _analog_events_off_the_reward_channel(self) -> DevicesConfig:
        """The marker channel is never the reward channel: a marker pulse
        there would open the valve. Refused whether or not the markers are
        enabled, so that enabling them later cannot be the mistake."""
        events, reward = self.analog_events, self.reward
        if events is None or reward is None or reward.backend != "nidaq":
            return self
        if reward.output == "digital" or reward.device is None or reward.channel is None:
            return self
        if (
            events.device.lower() == reward.device.lower()
            and events.channel.lower() == reward.channel.lower()
        ):
            raise ValueError(
                f"analog_events and reward both name {reward.device}/{reward.channel}: a "
                f"marker pulse on the reward channel would open the valve. Give the markers "
                f"their own analog output"
            )
        return self

    @model_validator(mode="after")
    def _datapixx_port_has_one_owner(self) -> DevicesConfig:
        """A DATAPixx3 reward gate on a DIGITAL output and DATAPixx3 sync
        lines would share one digital-output port, and that is refused when
        the rig file is read.

        The gate's DOUT schedule plays 16-bit words onto DOUT 0-15 as a
        whole for the length of every train, so a sync pulse on any of those
        bits would be overwritten. Whether DOUT 16-23 stay independent of a
        running schedule VPixx does not document, so no digital-output gate
        is offered with DATAPixx3 sync (devices/vpixx.py refuses it again at
        run time). A gate on an analog output (channel dac<N>) uses the DAC
        schedule and no digital output at all: it and DATAPixx3 sync lines
        share the device. Sync on an NI-DAQ, or a DATAPixx3 sync with no
        DATAPixx3 reward, is unaffected."""
        reward, sync = self.reward, self.sync
        if reward is None or sync is None:
            return self
        if reward.backend != "datapixx" or sync.backend != "datapixx":
            return self
        if dac_channel_of(reward.channel) is not None:
            return self
        raise ValueError(
            f"reward backend 'datapixx' on a digital output ({reward.channel}) and sync backend "
            f"'datapixx' cannot share the {DATAPIXX_DEVICE}'s digital outputs: the reward's DOUT "
            f"schedule writes DOUT 0-15 as a whole during every train, and VPixx does not "
            f"document whether DOUT 16-23 stay independent of it. Wire the pump's gate to an "
            f"analog output instead (channel dac0-dac3, the Analog I/O port), or use sync "
            f"backend 'nidaq' (or none) on this rig"
        )


class RigConfig(Model):
    """One physical machine: its display, its devices, and where data lands."""

    monitor: MonitorConfig
    display: DisplayConfig = DisplayConfig()
    live_monitor: LiveMonitorConfig = LiveMonitorConfig()
    database: DatabaseConfig = DatabaseConfig()
    devices: DevicesConfig = DevicesConfig()
    data_root: Path
    command_keys: CommandBindings | None = None
    # Whether real data may be collected on this machine. False makes it a
    # development rig — a machine for writing, trying and rehearsing an
    # experiment — which run mode, the one mode that records real data,
    # refuses before anything is written (alhazen.modes.real_data_refusal;
    # docs/rigs.md §5). True by default, so a rig written before the field
    # existed collects exactly as it did; alhazen's shared laptop, mac and
    # lab-rehearsal say False, and a rig that `extends` one of them inherits
    # that like any other setting it does not mention.
    real_data: bool = True

    @field_validator("command_keys")
    @classmethod
    def _valid_command_keys(cls, value: CommandBindings | None) -> CommandBindings | None:
        if value is not None:
            compile_keymap(value)
        return value

    @model_validator(mode="before")
    @classmethod
    def _refuse_the_pre_1_9_live_monitor_key(cls, data: Any) -> Any:
        """Refuse a rig file's ``dashboard:`` section, naming what replaced it.

        A rig file written before 1.9 says ``dashboard:`` where
        ``live_monitor:`` now goes. 1.9 and 1.10 read it as that section, with
        a DeprecationWarning; 2.0 removed it (docs/versioning.md §4).
        ``extra="forbid"`` would refuse the key anyway, but as "Extra inputs
        are not permitted", which tells the experimenter holding an old rig
        file that something is wrong and not what to type instead. So the key
        is refused here, before that check, with the new name in the message.
        """
        if isinstance(data, dict) and "dashboard" in data:
            # A file that already has the new section needs the old one
            # deleted, not renamed: renaming would give it two.
            fix = (
                "delete it: this rig already has a `live_monitor:` section"
                if "live_monitor" in data
                else "rename it to `live_monitor:`; its settings are unchanged"
            )
            raise ValueError(
                "the rig's `dashboard:` section was renamed to `live_monitor:` in alhazen 1.9, "
                f"and alhazen 2.0 no longer reads the old name; {fix}"
            )
        return data


def with_calibration_target(
    rig: RigConfig,
    *,
    target: CalibrationTargetConfig | None = None,
    appearance: str | None = None,
    images: list[str] | tuple[str, ...] | None = None,
    motion: str | None = None,
) -> RigConfig:
    """Apply a complete preset or the legacy CLI's appearance and motion overrides.

    Nothing asked: the rig, unchanged. Otherwise the rig's own setting with
    what was asked laid over it and validated again, so the snapshot records
    the target the session drew and a bad choice is refused before anything
    opens. A setting that the choice makes irrelevant is dropped with it
    (``standard`` drops the pictures and their size, ``still`` the pulse), and
    a changed appearance without ``images`` starts from no names: the rig's
    list was chosen for its own appearance. Raises ConfigError, in the
    command line's words, for a rig with no tracker that draws a target.
    """
    if target is None and appearance is None and images is None and motion is None:
        return rig
    tracker = rig.devices.eyetracker
    if tracker is None or tracker.backend not in TARGET_DRAWING_BACKENDS:
        what = "no eye tracker" if tracker is None else f"the {tracker.backend} stand-in"
        flags = (
            "--calibration-preset"
            if target is not None
            else "--calibration-target/--calibration-images/--calibration-motion"
        )
        raise ConfigError(
            f"{flags} choose what an "
            f"eye-tracker calibration draws, and this rig has {what}, which draws no "
            f"calibration target; use a rig with an eyelink, viewpixx or mouse_sim tracker"
        )
    if target is not None and any(value is not None for value in (appearance, images, motion)):
        raise ConfigError(
            "--calibration-preset cannot be combined with --calibration-target, "
            "--calibration-images or --calibration-motion"
        )
    current = tracker.calibration_target
    values: dict[str, Any] = current.model_dump(mode="json", include=current.model_fields_set)
    if appearance is not None:
        if appearance != current.appearance:
            values.pop("images", None)
        values["appearance"] = appearance
        if appearance == "standard":
            values.pop("images", None)
            values.pop("image_size_dva", None)
        else:
            values.pop("dot_size_px", None)
            values.pop("dot_color", None)
    if images is not None:
        values["images"] = list(images)
    if motion is not None:
        values["motion"] = motion
        # A motion's own block goes with it: one left from the rig's motion
        # would be refused with the new one.
        for block in ("pulse", "ring_shrink", "ring_knock"):
            if block != motion:
                values.pop(block, None)
    settings = tracker.model_dump(mode="json", include=tracker.model_fields_set)
    settings["calibration_target"] = target if target is not None else values
    try:
        chosen = EyeTrackerConfig.model_validate(settings)
    except ValueError as e:
        raise ConfigError(f"invalid calibration target for this run:\n{e}") from e
    devices = rig.devices.model_copy(update={"eyetracker": chosen})
    return rig.model_copy(update={"devices": devices})


def with_live_streams(
    rig: RigConfig, *, gaze_traces: bool | None = None, camera: bool | None = None
) -> RigConfig:
    """``rig`` with the live monitor's streams set as one launch starts them
    (``--gaze-traces``/``--no-gaze-traces``, ``--eye-camera``/``--no-eye-camera``,
    the workspace's Live monitor switches). None leaves the rig's setting;
    nothing asked returns the rig unchanged. A rig whose live monitor is off
    takes the setting too: it is recorded, and simply never used."""
    update = {
        name: value
        for name, value in (("gaze_traces", gaze_traces), ("camera", camera))
        if value is not None
    }
    if not update:
        return rig
    return rig.model_copy(update={"live_monitor": rig.live_monitor.model_copy(update=update)})


# The rule a subject's initials are held to, in the words every entry point
# shows: the CLI's refusal and its prompt, SessionInfo, the experiment
# workspace. The workspace page carries the same sentence in its JavaScript,
# and tests/unit/test_workspace.py holds the two together.
INITIALS_RULE = "initials must be 1 to 5 letters, such as HD"


def normalize_initials(text: str) -> str:
    """A subject's initials as they are recorded: 1 to 5 letters, uppercase.

    Surrounding spaces are dropped and the letters uppercased first, so
    ``" hd "`` and ``"HD"`` are the same person. Letters in any script count
    (``"ØY"``), because initials are recorded, never put in a path: a subject
    is filed by its id alone (docs/data.md). Anything else — a digit, a dot,
    a space inside, more than five letters — is a ValueError in
    `INITIALS_RULE`'s words, naming what was given.
    """
    initials = text.strip().upper()
    if not (1 <= len(initials) <= 5 and initials.isalpha()):
        raise ValueError(f"{INITIALS_RULE}; got {text!r}")
    return initials


# What a subject's sex is recorded as: one of these codes, or nothing (not
# recorded). ``prefer_not_to_say`` is an answer — the subject was asked and
# declined — and so is kept apart from "not recorded". The workspace page
# offers the same codes, with labels, in its JavaScript (SUBJECT_SEXES in
# workspace.js); tests/unit/test_subject_demographics.py holds the two together.
SUBJECT_SEXES: tuple[str, ...] = ("female", "male", "other", "prefer_not_to_say")
SEX_RULE = "sex must be one of " + ", ".join(SUBJECT_SEXES)
# A subject's age in years, as recorded: 0 to MAX_AGE_YEARS, whole or with one
# decimal (an animal of 7.5 years). Kept as text in the registry (the CSV
# copies' cells are its text) and written to session.json as a number.
MAX_AGE_YEARS = 120
AGE_RULE = f"age must be a number of years from 0 to {MAX_AGE_YEARS}, with at most one decimal"


def normalize_age(value: object) -> str:
    """A subject's age as it is recorded: the canonical text of a number of
    years from 0 to `MAX_AGE_YEARS` with at most one decimal — ``"27"``,
    ``"7.5"`` (``" 27.0 "`` and ``27`` are ``"27"``).

    Anything else — a word, a negative or too large number, two decimals, a
    boolean, not-a-number — is a ValueError in `AGE_RULE`'s words, naming
    what was given. "Not recorded" is the caller's None, never a value here.
    """
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ValueError(f"{AGE_RULE}; got {value!r}")
    text = str(value).strip()
    try:
        number = Decimal(text)
    except InvalidOperation:
        raise ValueError(f"{AGE_RULE}; got {value!r}") from None
    if not number.is_finite() or not (0 <= number <= MAX_AGE_YEARS):
        raise ValueError(f"{AGE_RULE}; got {value!r}")
    tenths = number * 10
    if tenths != tenths.to_integral_value():
        raise ValueError(f"{AGE_RULE}; got {value!r}")
    whole = number.to_integral_value()
    if number == whole:
        return str(int(whole))
    return f"{number.quantize(Decimal('0.1'))}"


def age_number(text: str) -> int | float:
    """A recorded age (`normalize_age`'s text) as the number session.json
    writes: an int for whole years, else a float with its one decimal."""
    canonical = normalize_age(text)
    return float(canonical) if "." in canonical else int(canonical)


def normalize_sex(value: object) -> str:
    """A subject's sex as it is recorded: one of `SUBJECT_SEXES`. Case and
    the spaces of the spoken form are forgiven (``"Prefer not to say"`` is
    ``prefer_not_to_say``); anything else is a ValueError in `SEX_RULE`'s
    words. "Not recorded" is the caller's None, never a value here."""
    if not isinstance(value, str):
        raise ValueError(f"{SEX_RULE}; got {value!r}")
    code = "_".join(value.strip().lower().split())
    if code not in SUBJECT_SEXES:
        raise ValueError(f"{SEX_RULE}; got {value!r}")
    return code


class SessionInfo(Model):
    """Identity of one recorded run, stamped into the snapshot and filenames.

    ``initials`` are the subject's, recorded in the snapshot, session.json and
    participants.tsv (normalised by `normalize_initials`) and never in a file
    or folder name. None when the session was not told them: ``simulate``,
    and any session started from code that does not pass them.
    """

    subject: str
    session: int
    run: int
    task_name: str
    seed: int  # always the resolved concrete seed, never None
    initials: str | None = None

    @field_validator("initials")
    @classmethod
    def _recorded_initials(cls, value: str | None) -> str | None:
        return None if value is None else normalize_initials(value)

    @model_validator(mode="after")
    def _valid(self) -> SessionInfo:
        if not self.subject.isalnum():
            raise ValueError("subject id must be alphanumeric (it becomes a filename segment)")
        for name in ("session", "run"):
            if getattr(self, name) < 1:
                raise ValueError(f"{name} must be >= 1")
        ok = self.task_name and all(c.isalnum() or c == "-" for c in self.task_name)
        if not ok or not self.task_name.islower():
            raise ValueError("task_name must be lowercase alphanumeric/hyphen (filename segment)")
        return self


class SessionConfig(Model):
    """The fully-merged configuration one session runs: rig + task params +
    identity + provenance of where each layer came from. This is what the
    snapshot serializes (config/snapshot.py adds environment provenance)."""

    rig: RigConfig
    info: SessionInfo
    # Task parameters are validated by the *task's own* pydantic model before
    # they get here (config/loader.load_params); stored as plain data so the
    # snapshot round-trips without importing experiment code.
    task_params: dict[str, object]
    sources: dict[str, str]  # which file/origin supplied each layer


def resolve_refresh(nominal_hz: float, measured_hz: float, tolerance_hz: float) -> float:
    """The rate frame math uses: the measured one — after checking it agrees
    with the nominal rate. Divergence means the OS/panel is not doing what
    the rig config promises, which invalidates every frame-denominated
    duration, so it fails loudly here rather than corrupting timing silently.
    """
    if math.isnan(measured_hz) or measured_hz <= 0:
        raise ConfigError("measured refresh rate is invalid; display warm-up failed")
    if abs(measured_hz - nominal_hz) > tolerance_hz:
        raise ConfigError(
            f"measured refresh {measured_hz:.2f} Hz disagrees with the rig config's nominal "
            f"{nominal_hz:.2f} Hz by more than {tolerance_hz} Hz — fix the display mode or "
            f"the rig config before collecting data"
        )
    return measured_hz
