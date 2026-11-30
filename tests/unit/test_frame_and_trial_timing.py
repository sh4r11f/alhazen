"""Frame and trial timing (scientific review 1.5), on a vsync-locked fake.

Every test here runs the real TrialEngine against ``alhazen.testing.VsyncDisplay``,
whose flips return on a refresh grid whatever moment they were asked for, so a
trial that starts anywhere in the refresh cycle is counted as a rig counts it.
All data are synthetic.
"""

from __future__ import annotations

import numpy as np
import pytest

from alhazen.config.models import FrameQAConfig
from alhazen.core.engine import TrialEngine
from alhazen.core.events import EventBus, EventSchema
from alhazen.core.trial import CircleRegion, InputFrame, Outcome, PhaseAction, TrialContext
from alhazen.display.frames import FrameMonitor
from alhazen.display.screen import Screen
from alhazen.task.phases import Blank, Feedback, HoldFixation
from alhazen.task.phases._draw import draw_stimuli
from alhazen.testing import (
    EventCollector,
    FakeClock,
    FakeStimulus,
    ScriptedCommands,
    ScriptedInputs,
    VsyncDisplay,
)

HZ = 120.0
P = 1 / HZ
SCREEN = Screen(width_px=1920, height_px=1080, px_per_deg=40.0)
DONE = Outcome("DONE", completed=True, success=True)
BROKE = Outcome("BROKE", completed=False)
EVENTS = ("FIRST_ON", "SECOND_ON", "RESPONSE")


def frames_between(a: float, b: float) -> int:
    return round((b - a) / P)


class Rig:
    def __init__(self, *, monitor: FrameMonitor | None = None, inputs=None, render_s=0.0):
        self.clock = FakeClock()
        self.display = VsyncDisplay(self.clock, P, render_s=render_s)
        self.bus = EventBus()
        self.events = EventCollector()
        self.bus.subscribe(self.events)
        self.engine = TrialEngine(
            self.display,
            self.clock,
            self.bus,
            EventSchema(EVENTS),
            ScriptedCommands(),
            frame_monitor=monitor,
            input_provider=inputs,
        )
        self.rng = np.random.default_rng(7)

    def ctx(self, index: int = 0, stimuli=None) -> TrialContext:
        return TrialContext(
            clock=self.clock,
            screen=SCREEN,
            rng=self.rng,
            trial_index=index,
            params={},
            stimuli=stimuli if stimuli is not None else {"a": FakeStimulus(), "b": FakeStimulus()},
            regions={"fixation": CircleRegion((0.0, 0.0), 40.0)},
        )


class EndOnFrame:
    """Draws ``key`` and ends the trial on its ``n``-th frame, as a response does."""

    name = "end_on_frame"

    def __init__(self, n: int, key: str = "b", event: str | None = "SECOND_ON"):
        self._n, self._key, self._event = n, key, event

    def on_enter(self, ctx):
        self._i = 0
        if self._event:
            ctx.emit_on_flip(self._event)

    def on_frame(self, ctx):
        self._i += 1
        draw_stimuli(ctx, [self._key])
        return DONE if self._i >= self._n else PhaseAction.CONTINUE


def _foreperiod(**kwargs):
    # Imported where used, so that against the code before this change each
    # test fails on its own behavior rather than the module on one import.
    from alhazen.config.models import Foreperiod

    return Foreperiod(**kwargs)


def _measure_frame_period(*args, **kwargs):
    from alhazen.display.frames import measure_frame_period

    return measure_frame_period(*args, **kwargs)


# ---------------------------------------------------------------------------
# A-01: the first timed phase counts from its own first flip
# ---------------------------------------------------------------------------


def test_first_phase_lasts_the_same_frames_whenever_the_trial_starts():
    """200 trials of a 100 ms first phase, each starting at a random moment in
    the refresh cycle: every one is 12 frames at 120 Hz."""
    rig = Rig()
    jitter = np.random.default_rng(1)
    counts = []
    for index in range(200):
        rig.clock.advance(float(jitter.uniform(0.0, 3 * P)))  # ITI and setup
        ctx = rig.ctx(index)
        first = Feedback(["a"], 0.100, onset_event="FIRST_ON")
        result = rig.engine.run_trial(ctx, [first, EndOnFrame(3)])
        counts.append(frames_between(result.record["t_first_on"], result.record["t_second_on"]))
    assert set(counts) == {12}


def test_first_flip_time_is_on_the_row_and_is_when_flip_returned():
    rig = Rig()
    rig.clock.advance(0.3 * P)
    result = rig.engine.run_trial(rig.ctx(), [Blank(2 * P), EndOnFrame(1)])
    assert result.record["t_first_flip"] == pytest.approx(rig.display.flip_times[0])


def test_a_zero_length_first_phase_shows_no_frame():
    rig = Rig()
    rig.clock.advance(0.7 * P)
    result = rig.engine.run_trial(rig.ctx(), [Blank(0.0), EndOnFrame(2)])
    assert result.record["t_second_on"] == pytest.approx(rig.display.flip_times[0])


def test_a_phase_stepped_by_hand_still_counts_from_since():
    ctx = Rig().ctx()
    ctx.frame_period_s = P
    clock = ctx.clock
    t0 = clock.now()
    clock.advance(3 * P)
    assert ctx.time_up(t0, 3 * P)
    assert not ctx.time_up(t0, 4 * P)


# ---------------------------------------------------------------------------
# The flip that removes a response-terminated stimulus is stamped
# ---------------------------------------------------------------------------


def test_the_flip_that_takes_a_response_terminated_stimulus_off_is_stamped():
    monitor = FrameMonitor(FrameQAConfig(policy="mark_trial"), HZ)
    rig = Rig(monitor=monitor)
    result = rig.engine.run_trial(rig.ctx(), [EndOnFrame(5)])
    # Five stimulus frames, then the blank: the blank's flip is the last one.
    assert rig.display.flip_count == 6
    assert result.record["t_display_blank"] == pytest.approx(rig.display.flip_times[-1])
    assert frames_between(result.record["t_second_on"], result.record["t_display_blank"]) == 5
    # The last stimulus frame's length is measured like every other.
    assert monitor.last_trial.n_frames == 5


def test_a_stimulus_ended_undrawn_is_stamped_on_the_empty_frame():
    rig = Rig()
    result = rig.engine.run_trial(
        rig.ctx(), [Feedback(["a"], 4 * P, then=DONE, onset_event="FIRST_ON")]
    )
    assert frames_between(result.record["t_first_on"], result.record["t_display_blank"]) == 4


# ---------------------------------------------------------------------------
# Moving stimuli start at zero on their first flip
# ---------------------------------------------------------------------------


def test_a_stimulus_is_at_zero_on_its_first_flip_and_then_moves_by_the_frame():
    rig = Rig()
    stimuli = {"a": FakeStimulus(), "b": FakeStimulus()}
    rig.clock.advance(0.4 * P)
    rig.engine.run_trial(rig.ctx(stimuli=stimuli), [Feedback(["a"], 3 * P), EndOnFrame(3)])
    assert stimuli["a"].updates == pytest.approx([0.0, P, P])
    # One first drawn in a later phase starts at zero there.
    assert stimuli["b"].updates == pytest.approx([0.0, P, P])


def test_a_stimulus_carried_into_the_next_phase_keeps_moving():
    rig = Rig()
    stimuli = {"a": FakeStimulus()}
    rig.engine.run_trial(rig.ctx(stimuli=stimuli), [Feedback(["a"], 2 * P), EndOnFrame(2, key="a")])
    assert stimuli["a"].updates == pytest.approx([0.0, P, P, P])


# ---------------------------------------------------------------------------
# Frame QA counts missed refreshes and the longest interval
# ---------------------------------------------------------------------------


class Stall:
    """Runs ``n`` frames; before frame ``at`` the session stalls ``stall_s``."""

    name = "stall"

    def __init__(self, clock, n, at, stall_s):
        self._clock, self._n, self._at, self._stall = clock, n, at, stall_s

    def on_enter(self, ctx):
        self._i = 0

    def on_frame(self, ctx):
        if self._i == self._at:
            self._clock.advance(self._stall)
        self._i += 1
        return DONE if self._i >= self._n else PhaseAction.CONTINUE


def test_one_long_stall_counts_every_refresh_it_missed():
    monitor = FrameMonitor(FrameQAConfig(policy="mark_trial"), HZ)
    rig = Rig(monitor=monitor)
    result = rig.engine.run_trial(rig.ctx(), [Stall(rig.clock, 20, at=10, stall_s=3.2 * P)])
    summary = monitor.last_trial
    assert summary.n_late_flips == 1
    assert summary.n_missed_refreshes == 3
    assert summary.worst_interval_s == pytest.approx(4 * P)
    assert result.record["n_dropped_frames"] == 1  # late flips, as recorded before
    assert result.record["n_missed_refreshes"] == 3
    assert result.record["longest_frame_interval_s"] == pytest.approx(4 * P)


def test_a_clean_trial_writes_zero_missed_and_its_longest_interval():
    monitor = FrameMonitor(FrameQAConfig(policy="mark_trial"), HZ)
    rig = Rig(monitor=monitor)
    result = rig.engine.run_trial(rig.ctx(), [EndOnFrame(10)])
    assert result.record["n_missed_refreshes"] == 0
    assert result.record["longest_frame_interval_s"] == pytest.approx(P)


def test_the_recycle_budget_counts_missed_refreshes_by_default_and_late_flips_on_request():
    # One 5-frame stall in 21 intervals: one late flip (4.8%), four missed
    # refreshes of the 25 the trial spanned (16%).
    def run(count):
        cfg = FrameQAConfig(policy="recycle_trial", max_dropped_fraction=0.10, **count)
        monitor = FrameMonitor(cfg, HZ)
        rig = Rig(monitor=monitor)
        return rig.engine.run_trial(rig.ctx(), [Stall(rig.clock, 21, at=10, stall_s=4.2 * P)])

    assert run({}).outcome.name == "DROPPED_FRAMES"
    assert "4 of 25 refreshes missed" in run({}).record["frame_qa_reason"]
    assert run({"count": "late_flips"}).outcome.name == "DONE"


# ---------------------------------------------------------------------------
# The frame period: a longer measurement, with its spread
# ---------------------------------------------------------------------------


def test_the_frame_period_is_measured_over_the_span_with_its_spread():
    clock = FakeClock()
    display = VsyncDisplay(clock, 1 / 119.88)
    measured = _measure_frame_period(display.flip, clock.now, n_flips=240)
    assert measured.period_s == pytest.approx(1 / 119.88, rel=1e-9)
    assert measured.n_intervals == 240
    assert measured.n_missed_refreshes == 0
    assert measured.sd_s == pytest.approx(0.0, abs=1e-9)
    assert measured.as_dict()["rate_hz"] == pytest.approx(119.88)


def test_a_missed_refresh_does_not_bias_the_period_and_is_counted():
    clock = FakeClock()
    display = VsyncDisplay(clock, P)
    calls = {"n": 0}

    def flip():
        calls["n"] += 1
        if calls["n"] in (50, 100):
            clock.advance(1.3 * P)
        display.flip()

    measured = _measure_frame_period(flip, clock.now, n_flips=240)
    assert measured.period_s == pytest.approx(P, rel=1e-9)
    assert measured.n_missed_refreshes == 2
    assert measured.max_s == pytest.approx(2 * P)


def test_too_few_flips_are_refused():
    clock = FakeClock()
    with pytest.raises(ValueError, match="at least"):
        _measure_frame_period(VsyncDisplay(clock, P).flip, clock.now, n_flips=1)


# ---------------------------------------------------------------------------
# Foreperiods
# ---------------------------------------------------------------------------


def test_uniform_exponential_and_list_foreperiods_draw_within_their_bounds():
    rng = np.random.default_rng(3)
    uniform = _foreperiod(kind="uniform", min_s=0.3, max_s=0.9)
    draws = np.array([uniform.sample(rng) for _ in range(4000)])
    assert draws.min() >= 0.3 and draws.max() <= 0.9
    assert draws.mean() == pytest.approx(0.6, abs=0.02)

    expo = _foreperiod(kind="exponential", min_s=0.2, mean_s=0.4, max_s=1.5, at_max="clip")
    draws = np.array([expo.sample(rng) for _ in range(20000)])
    assert draws.min() >= 0.2 and draws.max() <= 1.5
    assert (draws == 1.5).mean() == pytest.approx(np.exp(-1.3 / 0.4), abs=0.01)
    assert draws.mean() == pytest.approx(expo.expected_s(), abs=0.01)
    redrawn = _foreperiod(kind="exponential", min_s=0.2, mean_s=0.4, max_s=1.5, at_max="redraw")
    again = np.array([redrawn.sample(rng) for _ in range(20000)])
    assert again.min() >= 0.2 and again.max() < 1.5
    assert again.mean() == pytest.approx(redrawn.expected_s(), abs=0.01)
    # A flat hazard up to the cut-off: of the trials still waiting at t, the
    # same fraction go in each next 100 ms.
    hazards = []
    for t in (0.2, 0.4, 0.6, 0.8):
        waiting = draws >= t
        hazards.append(((draws >= t) & (draws < t + 0.1)).sum() / waiting.sum())
    assert max(hazards) - min(hazards) < 0.04

    listed = _foreperiod(kind="list", values_s=[0.25, 0.5, 1.0])
    assert {listed.sample(rng) for _ in range(200)} == {0.25, 0.5, 1.0}
    assert _foreperiod(kind="fixed", duration_s=0.5).sample(rng) == 0.5


@pytest.mark.parametrize(
    "bad",
    [
        {"kind": "uniform", "min_s": 0.9, "max_s": 0.3},
        {"kind": "uniform", "min_s": 0.3},
        {"kind": "exponential", "min_s": 0.2, "mean_s": 0.4, "at_max": "clip"},
        {"kind": "exponential", "min_s": 0.2, "mean_s": 0.4, "max_s": 1.0},
        {"kind": "exponential", "min_s": 0.2, "mean_s": 0.0, "max_s": 1.0, "at_max": "clip"},
        {"kind": "list", "values_s": []},
        {"kind": "list", "values_s": [0.2, -0.1]},
        {"kind": "fixed"},
        {"kind": "fixed", "duration_s": 0.5, "max_s": 1.0},
    ],
)
def test_a_foreperiod_that_does_not_say_what_it_is_is_refused(bad):
    with pytest.raises(ValueError):
        _foreperiod(**bad)


def test_the_hold_records_the_foreperiod_drawn_and_the_one_shown():
    inputs = ScriptedInputs([InputFrame(gaze=(0.0, 0.0))])
    rig = Rig(inputs=inputs)
    rig.clock.advance(0.6 * P)
    hold = HoldFixation(
        fixation_key="a",
        on_break=BROKE,
        foreperiod=_foreperiod(kind="list", values_s=[0.1037]),
        onset_event="FIRST_ON",
    )
    result = rig.engine.run_trial(rig.ctx(), [hold, EndOnFrame(2)])
    record = result.record
    assert record["hold_duration_s"] == pytest.approx(0.1037)  # what was drawn
    assert record["hold_duration_frames"] == 12
    # What was on screen: first flip of the hold to the flip that replaced it.
    assert record["hold_duration_shown_s"] == pytest.approx(12 * P)
    assert record["hold_duration_shown_s"] == pytest.approx(
        record["t_second_on"] - record["t_first_on"]
    )


def test_the_shown_foreperiod_includes_a_missed_refresh():
    inputs = ScriptedInputs([InputFrame(gaze=(0.0, 0.0))])
    rig = Rig(inputs=inputs)

    class StallOnce(HoldFixation):
        def on_frame(self, ctx):
            self._n = getattr(self, "_n", 0) + 1
            if self._n == 13:  # the frame that replaces the hold comes late
                rig.clock.advance(1.2 * P)
            return super().on_frame(ctx)

    hold = StallOnce(fixation_key="a", on_break=BROKE, duration_s=12 * P)
    result = rig.engine.run_trial(rig.ctx(), [hold, EndOnFrame(2)])
    assert result.record["hold_duration_frames"] == 12
    assert result.record["hold_duration_shown_s"] == pytest.approx(13 * P)


def test_legacy_duration_and_jitter_still_draw_uniformly_and_cannot_be_mixed():
    hold = HoldFixation(fixation_key="a", on_break=BROKE, duration_s=0.5, jitter_s=0.1)
    assert hold.foreperiod == _foreperiod(kind="uniform", min_s=0.4, max_s=0.6)
    with pytest.raises(ValueError, match="foreperiod"):
        HoldFixation(
            fixation_key="a",
            on_break=BROKE,
            jitter_s=0.1,
            foreperiod=_foreperiod(kind="fixed", duration_s=0.5),
        )


# --- the startup measurement the session's frame math runs on ---------------


class _TimedDisplay(VsyncDisplay):
    """A vsync display that can time its own flips, as the PsychoPy one does."""

    frame_period_time_base = "fake clock at flip() return"

    def measure_frame_period(self, n_flips):
        return _measure_frame_period(self.flip, self._clock.now, n_flips=n_flips)


def _timing(display, n_flips, nominal_hz=120.0):
    from alhazen.config.models import resolve_refresh
    from alhazen.display.frames import measure_display_timing

    return measure_display_timing(
        display,
        nominal_hz=nominal_hz,
        tolerance_hz=5.0,
        check_flips=30,
        n_flips=n_flips,
        resolve=resolve_refresh,
    )


def test_the_session_uses_the_long_measurement_and_records_its_spread():
    display = _TimedDisplay(FakeClock(), frame_period_s=1 / 119.88)
    refresh_hz, record = _timing(display, 240)
    assert refresh_hz == pytest.approx(119.88)
    assert record["source"] == "frame_period_measurement"
    assert record["refresh_rate_hz"] == pytest.approx(119.88)
    measured = record["measured"]
    assert measured["n_intervals"] == 240
    assert measured["n_missed_refreshes"] == 0
    assert measured["sd_s"] == pytest.approx(0.0, abs=1e-9)
    # When flip() returned, on the clock named; never an onset.
    assert measured["time_base"] == "fake clock at flip() return"
    assert "onset" not in str(record)


def test_a_display_that_cannot_time_itself_keeps_the_short_check_and_says_so():
    display = VsyncDisplay(FakeClock(), frame_period_s=1 / 120)
    refresh_hz, record = _timing(display, 240)
    assert refresh_hz == pytest.approx(120.0)
    assert record["source"] == "refresh_rate_check"
    assert "measured" not in record
    # Asked not to measure: the same.
    assert _timing(_TimedDisplay(FakeClock(), frame_period_s=1 / 120), 0)[1]["source"] == (
        "refresh_rate_check"
    )


def test_a_measured_period_far_from_the_rigs_rate_is_refused_before_the_session():
    from alhazen.errors import ConfigError

    display = _TimedDisplay(FakeClock(), frame_period_s=1 / 60)
    with pytest.raises(ConfigError):
        _timing(display, 240, nominal_hz=120.0)


def test_a_flip_time_that_cannot_be_recorded_does_not_stop_the_trial(caplog):
    """A subject is in place: the failure is counted on the row and logged."""
    rig = Rig()

    class Recorder(EndOnFrame):
        def on_enter(self, ctx):
            super().on_enter(ctx)

            def fail(t):
                raise RuntimeError("no room on the row")

            ctx.on_next_flip(fail)

    result = rig.engine.run_trial(rig.ctx(), [Recorder(3)])
    assert result.outcome.completed
    assert result.record["n_timing_record_errors"] == 1
    assert "recording a flip time failed" in caplog.text
