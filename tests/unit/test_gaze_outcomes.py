"""Gaze responses scored as what happened (scientific review 1.2).

Scripted gaze streams, one per case: a dropped sample, a blink at the
response, an anticipation, a blink during a hold with a stimulus on screen,
separate entry and hold windows, and an endpoint read after the saccade.
Every stream is synthetic; ``BLINK`` is a frame with no gaze sample, which is
all a phase can know about a blink or a track loss.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from alhazen.core.engine import TrialEngine
from alhazen.core.events import EventBus, EventSchema
from alhazen.core.trial import CircleRegion, InputFrame, Outcome, TrialContext
from alhazen.task.phases import (
    AcquireFixation,
    HoldFixation,
    LandingCheck,
    LandingSample,
    StimulusResponse,
    _record,
)
from alhazen.task.phases import gaze as phases
from alhazen.testing import (
    FakeClock,
    FakeDisplay,
    FakeStimulus,
    ScriptedCommands,
    ScriptedInputs,
)
from support import FRAME_S, SCREEN, EngineHarness

FRAME_MS = FRAME_S * 1000.0
PX_PER_DEG = 40.0

FIX = CircleRegion((0.0, 0.0), 40.0)
FIX_HOLD = CircleRegion((0.0, 0.0), 80.0)
TARGET = CircleRegion((400.0, 0.0), 60.0)
IN_FIX = InputFrame(gaze=(0.0, 0.0))
# Outside the entry window, inside the wider hold window.
IN_HOLD_ONLY = InputFrame(gaze=(60.0, 0.0))
BLINK = InputFrame(gaze=None)
AWAY = InputFrame(gaze=(500.0, 500.0))
ON_TARGET = InputFrame(gaze=(400.0, 0.0))
# The first sample inside the target window, 55 px short of its centre: where
# a saccade from fixation crosses into it, not where it stops.
CROSSING = InputFrame(gaze=(345.0, 0.0))

TIMED_OUT = Outcome("TIMED_OUT", completed=False)
BROKE = Outcome("BROKE", completed=False)
LOST = Outcome("TRACK_LOST", completed=False)
ANTICIPATED = Outcome("ANTICIPATION", completed=False, success=False)
LATE = Outcome("LATE", completed=False, success=False)
UNMEASURED = Outcome("UNMEASURED", completed=False)
HIT = Outcome("HIT", completed=True, success=True)
MISS = Outcome("MISS", completed=True, success=False)
DONE = Outcome("DONE", completed=True, success=True)


class End:
    name = "end"

    def on_enter(self, ctx):
        return

    def on_frame(self, ctx):
        return DONE


def run(phase_list, inputs):
    harness = EngineHarness(
        input_provider=ScriptedInputs(inputs),
        declared_events=("FIX_ON", "FIX_ACQUIRED", "STIM_ON", "LANDED", "RESPONSE_ONSET"),
    )
    ctx = harness.ctx(
        stimuli={"fixation": FakeStimulus("fix"), "target": FakeStimulus("target")},
        regions={"fixation": FIX, "fixation_hold": FIX_HOLD, "target": TARGET},
    )
    result = harness.engine.run_trial(ctx, list(phase_list))
    return harness, result


def test_the_status_vocabulary_is_pinned():
    # These strings are data: they are written to trials.csv. A rename is a
    # migration, not a refactor.
    assert phases.RESPONSE_STATUSES == (
        "departed",
        "sample_missing",
        "anticipation",
        "late",
        "track_lost",
        "no_response",
    )
    assert phases.HOLD_STATUSES == ("held", "gaze_left", "track_lost")
    assert phases.ENDPOINT_RULES == ("first_in_window", "after_dwell")


# ---------------------------------------------------------------------------
# StimulusResponse
# ---------------------------------------------------------------------------
#
# Input k is read at k frame periods and STIM_ON is stamped at one, so a
# departure read on input k has a reaction time of k - 1 frames.


def response(**kwargs):
    defaults = dict(stimulus_key="target", timeout_s=20 * FRAME_S, on_timeout=TIMED_OUT)
    return StimulusResponse(**{**defaults, **kwargs})


class TestADroppedSampleAtTheResponse:
    def test_legacy_default_still_ends_on_it_and_now_says_so(self):
        _h, result = run([response(), End()], [IN_FIX, IN_FIX, BLINK, IN_FIX])
        assert result.outcome is DONE
        assert result.record["rt_ms"] == pytest.approx(FRAME_MS)
        assert result.record["rt_ms_status"] == "sample_missing"

    def test_a_real_departure_says_departed(self):
        _h, result = run([response(), End()], [IN_FIX, IN_FIX, AWAY])
        assert result.record["rt_ms_status"] == "departed"
        assert result.record["rt_ms_n_gaps"] == 0
        assert result.record["rt_ms_gap_before_ms"] == 0.0

    def test_one_dropped_sample_is_not_a_saccade(self):
        stream = [IN_FIX, IN_FIX, BLINK, IN_FIX, IN_FIX, AWAY]
        harness, result = run([response(on_track_lost=LOST), End()], stream)
        assert result.outcome is DONE
        # The saccade is the departure on input 5, not the dropped sample on 2.
        assert result.record["rt_ms"] == pytest.approx(4 * FRAME_MS)
        assert result.record["rt_ms_status"] == "departed"
        assert result.record["rt_ms_n_gaps"] == 1
        assert result.record["rt_ms_gap_max_ms"] == pytest.approx(FRAME_MS)
        assert result.record["rt_ms_gap_before_ms"] == 0.0
        assert harness.collector.names().count("RESPONSE_ONSET") == 1

    def test_two_dropped_samples_are_inside_the_default_grace(self):
        stream = [IN_FIX, IN_FIX, BLINK, BLINK, IN_FIX, AWAY]
        _h, result = run([response(on_track_lost=LOST), End()], stream)
        assert result.outcome is DONE
        assert result.record["rt_ms_status"] == "departed"

    def test_a_departure_seen_after_a_gap_carries_the_gap(self):
        # The eye left while it could not be seen: the reaction time is the
        # first sample that shows it gone, and the gap bounds how much
        # earlier it may have left.
        _h, result = run([response(on_track_lost=LOST), End()], [IN_FIX, IN_FIX, BLINK, AWAY])
        assert result.outcome is DONE
        assert result.record["rt_ms"] == pytest.approx(2 * FRAME_MS)
        assert result.record["rt_ms_status"] == "departed"
        assert result.record["rt_ms_gap_before_ms"] == pytest.approx(FRAME_MS)

    def test_a_blink_at_the_response_is_track_lost_and_unmeasured(self):
        stream = [IN_FIX, IN_FIX] + [BLINK] * 12
        harness, result = run([response(on_track_lost=LOST), End()], stream)
        assert result.outcome is LOST
        assert "rt_ms" not in result.record
        assert result.record["rt_ms_status"] == "track_lost"
        assert "RESPONSE_ONSET" not in harness.collector.names()

    def test_the_grace_is_a_parameter(self):
        stream = [IN_FIX, IN_FIX] + [BLINK] * 5 + [IN_FIX, AWAY]
        phase = response(on_track_lost=LOST, missing_grace_s=6.5 * FRAME_S)
        _h, result = run([phase, End()], stream)
        assert result.outcome is DONE
        assert result.record["rt_ms_gap_max_ms"] == pytest.approx(5 * FRAME_MS)

    def test_a_timeout_with_the_eye_unseen_is_not_a_no_response(self):
        stream = [IN_FIX] * 5 + [BLINK]
        phase = response(on_track_lost=LOST, missing_grace_s=1.0, timeout_s=5 * FRAME_S)
        _h, result = run([phase], stream)
        assert result.outcome is LOST
        assert result.record["rt_ms_status"] == "track_lost"

    def test_a_timeout_says_no_response(self):
        _h, result = run([response(timeout_s=5 * FRAME_S)], [IN_FIX])
        assert result.outcome is TIMED_OUT
        assert result.record["rt_ms_status"] == "no_response"

    def test_a_grace_without_a_track_lost_outcome_is_refused(self):
        with pytest.raises(ValueError, match="on_track_lost"):
            response(missing_grace_s=0.05)


class TestLatencyBounds:
    def test_an_anticipation_is_recorded_and_ends_as_its_own_outcome(self):
        phase = response(min_latency_s=3.5 * FRAME_S, on_anticipation=ANTICIPATED)
        harness, result = run([phase, End()], [IN_FIX, IN_FIX, AWAY])
        assert result.outcome is ANTICIPATED
        assert result.outcome.success is not True
        assert result.record["rt_ms"] == pytest.approx(FRAME_MS)
        assert result.record["rt_ms_status"] == "anticipation"
        assert "RESPONSE_ONSET" in harness.collector.names()

    def test_a_latency_inside_the_bounds_is_a_response(self):
        phase = response(
            min_latency_s=3.5 * FRAME_S,
            on_anticipation=ANTICIPATED,
            max_latency_s=8.5 * FRAME_S,
            on_late=LATE,
        )
        _h, result = run([phase, End()], [IN_FIX] * 6 + [AWAY])
        assert result.outcome is DONE
        assert result.record["rt_ms_status"] == "departed"

    def test_a_late_response_is_recorded_and_ends_as_its_own_outcome(self):
        phase = response(max_latency_s=2.5 * FRAME_S, on_late=LATE)
        _h, result = run([phase, End()], [IN_FIX] * 5 + [AWAY])
        assert result.outcome is LATE
        assert result.record["rt_ms"] == pytest.approx(4 * FRAME_MS)
        assert result.record["rt_ms_status"] == "late"

    def test_an_eye_already_gone_at_onset_is_an_anticipation(self):
        phase = response(min_latency_s=3.5 * FRAME_S, on_anticipation=ANTICIPATED)
        _h, result = run([phase, End()], [AWAY])
        assert result.outcome is ANTICIPATED

    def test_an_anticipation_outcome_that_would_be_rewarded_is_refused(self):
        rewarded = Outcome("EARLY", completed=True, success=True)
        with pytest.raises(ValueError, match="success"):
            response(min_latency_s=0.08, on_anticipation=rewarded)

    @pytest.mark.parametrize(
        "kwargs",
        [
            dict(min_latency_s=0.08),
            dict(on_anticipation=ANTICIPATED),
            dict(max_latency_s=0.5),
            dict(on_late=LATE),
            dict(min_latency_s=-0.1, on_anticipation=ANTICIPATED),
            dict(min_latency_s=0.5, on_anticipation=ANTICIPATED, max_latency_s=0.4, on_late=LATE),
        ],
    )
    def test_half_a_bound_or_an_impossible_one_is_refused(self, kwargs):
        with pytest.raises(ValueError):
            response(**kwargs)

    def test_without_bounds_nothing_changes(self):
        _h, result = run([response(), End()], [AWAY])
        assert result.outcome is DONE
        assert result.record["rt_ms_status"] == "departed"


# ---------------------------------------------------------------------------
# HoldFixation
# ---------------------------------------------------------------------------


def hold(**kwargs):
    defaults = dict(duration_s=10 * FRAME_S, on_break=BROKE, concurrent=["target"])
    return HoldFixation(**{**defaults, **kwargs})


class TestHoldWithAStimulusOnScreen:
    def test_one_dropped_sample_does_not_break_by_default(self):
        _h, result = run([hold(), End()], [IN_FIX] * 3 + [BLINK] + [IN_FIX])
        assert result.outcome is DONE
        assert result.record["hold_duration_s_status"] == "held"
        assert result.record["hold_duration_s_n_gaps"] == 1
        assert result.record["hold_duration_s_gap_max_ms"] == pytest.approx(FRAME_MS)
        assert result.record["hold_duration_s_gap_total_ms"] == pytest.approx(FRAME_MS)

    def test_two_frames_are_waited_out_and_three_are_not(self):
        _h, two = run([hold(), End()], [IN_FIX] * 3 + [BLINK] * 2 + [IN_FIX])
        assert two.outcome is DONE
        _h, three = run([hold(), End()], [IN_FIX] * 3 + [BLINK] * 3 + [IN_FIX])
        assert three.outcome is BROKE

    def test_a_blink_breaks_and_is_recorded_as_track_lost_not_a_look_away(self):
        _h, result = run([hold(), End()], [IN_FIX] * 3 + [BLINK] * 9 + [IN_FIX])
        assert result.outcome is BROKE
        assert result.record["hold_duration_s_status"] == "track_lost"
        assert result.record["hold_duration_s_n_gaps"] == 1
        assert result.record["hold_duration_s_gap_max_ms"] == pytest.approx(2 * FRAME_MS)

    def test_a_blink_can_end_as_its_own_outcome(self):
        _h, result = run([hold(on_track_lost=LOST), End()], [IN_FIX] * 3 + [BLINK] * 9)
        assert result.outcome is LOST
        assert result.record["hold_duration_s_status"] == "track_lost"

    def test_looking_away_is_a_break_whatever_the_grace(self):
        _h, result = run([hold(on_track_lost=LOST), End()], [IN_FIX] * 3 + [AWAY])
        assert result.outcome is BROKE
        assert result.record["hold_duration_s_status"] == "gaze_left"
        assert result.record["hold_duration_s_n_gaps"] == 0

    def test_a_grace_of_zero_is_the_old_rule(self):
        _h, result = run([hold(missing_grace_s=0.0), End()], [IN_FIX] * 3 + [BLINK] + [IN_FIX])
        assert result.outcome is BROKE
        assert result.record["hold_duration_s_status"] == "track_lost"

    def test_every_gap_is_counted(self):
        stream = [IN_FIX, BLINK, IN_FIX, IN_FIX, BLINK, BLINK, IN_FIX]
        _h, result = run([hold(), End()], stream)
        assert result.outcome is DONE
        assert result.record["hold_duration_s_n_gaps"] == 2
        assert result.record["hold_duration_s_gap_max_ms"] == pytest.approx(2 * FRAME_MS)
        assert result.record["hold_duration_s_gap_total_ms"] == pytest.approx(3 * FRAME_MS)

    def test_two_holds_keep_their_gaps_apart(self):
        first = hold(duration_s=3 * FRAME_S)
        second = hold(duration_s=3 * FRAME_S, duration_record_key="baseline_hold_s")
        _h, result = run([first, second, End()], [IN_FIX, BLINK, IN_FIX])
        assert result.record["hold_duration_s_n_gaps"] == 1
        assert result.record["baseline_hold_s_n_gaps"] == 0

    def test_the_gap_columns_can_be_given_a_prefix(self):
        _h, result = run([hold(gap_record_prefix="hold"), End()], [IN_FIX, BLINK, IN_FIX])
        assert result.record["hold_n_gaps"] == 1
        assert result.record["hold_status"] == "held"
        assert "hold_duration_s_n_gaps" not in result.record


# ---------------------------------------------------------------------------
# AcquireFixation
# ---------------------------------------------------------------------------


def acquire(**kwargs):
    # Half frames, so no test rests on a floating-point tie at a frame boundary.
    defaults = dict(timeout_s=30 * FRAME_S, on_timeout=TIMED_OUT, hold_s=2.5 * FRAME_S)
    return AcquireFixation(**{**defaults, **kwargs})


class TestAcquireEntryAndHoldWindows:
    def test_one_window_is_the_default_and_drift_out_of_it_resets(self):
        stream = [IN_FIX, IN_HOLD_ONLY, IN_HOLD_ONLY, IN_HOLD_ONLY, IN_HOLD_ONLY]
        _h, result = run([acquire(timeout_s=5 * FRAME_S), End()], stream)
        assert result.outcome is TIMED_OUT

    def test_the_hold_window_keeps_an_eye_that_entered(self):
        stream = [AWAY, IN_FIX, IN_HOLD_ONLY, IN_HOLD_ONLY, IN_HOLD_ONLY]
        _h, result = run([acquire(hold_region="fixation_hold"), End()], stream)
        assert result.outcome is DONE
        # Entered on input 1, held for three frames: acquired on input 4.
        assert result.record["acquire_latency_s"] == pytest.approx(4 * FRAME_S)

    def test_the_hold_window_alone_never_starts_a_hold(self):
        phase = acquire(hold_region="fixation_hold", timeout_s=8 * FRAME_S)
        _h, result = run([phase, End()], [IN_HOLD_ONLY])
        assert result.outcome is TIMED_OUT

    def test_leaving_the_hold_window_means_entering_again(self):
        stream = [IN_FIX, IN_HOLD_ONLY, AWAY, IN_HOLD_ONLY, IN_HOLD_ONLY, IN_HOLD_ONLY]
        phase = acquire(hold_region="fixation_hold", timeout_s=6 * FRAME_S)
        _h, result = run([phase, End()], stream)
        assert result.outcome is TIMED_OUT

    def test_an_unknown_hold_window_is_named(self):
        with pytest.raises(ValueError, match="nowhere"):
            run([acquire(hold_region="nowhere"), End()], [IN_FIX])

    def test_a_dropped_sample_does_not_restart_the_hold_by_default(self):
        _h, result = run([acquire(), End()], [IN_FIX, BLINK, IN_FIX, IN_FIX])
        assert result.outcome is DONE
        assert result.record["acquire_latency_s"] == pytest.approx(3 * FRAME_S)
        assert result.record["acquire_latency_s_n_gaps"] == 1
        assert result.record["acquire_latency_s_gap_max_ms"] == pytest.approx(FRAME_MS)

    def test_a_grace_of_zero_restarts_it_as_before(self):
        phase = acquire(missing_grace_s=0.0)
        _h, result = run([phase, End()], [IN_FIX, BLINK, IN_FIX, IN_FIX, IN_FIX, IN_FIX])
        assert result.record["acquire_latency_s"] == pytest.approx(5 * FRAME_S)

    def test_fixation_is_never_acquired_on_a_frame_with_no_sample(self):
        phase = acquire(hold_s=1.5 * FRAME_S)
        _h, result = run([phase, End()], [IN_FIX, IN_FIX, BLINK, BLINK, IN_FIX])
        assert result.record["acquire_latency_s"] == pytest.approx(4 * FRAME_S)


# ---------------------------------------------------------------------------
# Landing
# ---------------------------------------------------------------------------


def check(**kwargs):
    defaults = dict(timeout_s=6 * FRAME_S, on_hit=HIT, on_miss=MISS)
    return LandingCheck(**{**defaults, **kwargs})


class TestLandingCheckEndpoint:
    def test_legacy_default_records_the_crossing_and_says_which_rule(self):
        _h, result = run([check()], [AWAY, CROSSING, ON_TARGET])
        assert result.outcome is HIT
        assert result.record["endpoint_x_dva"] == pytest.approx(345.0 / PX_PER_DEG)
        assert result.record["endpoint_rule"] == "first_in_window"
        assert result.record["endpoint_measured"] is True

    def test_with_a_dwell_the_endpoint_is_where_the_eye_came_to_rest(self):
        stream = [AWAY, CROSSING, InputFrame(gaze=(390.0, 0.0)), ON_TARGET, ON_TARGET]
        harness, result = run([check(endpoint_dwell_s=2 * FRAME_S)], stream)
        assert result.outcome is HIT
        assert result.record["endpoint_x_dva"] == pytest.approx(400.0 / PX_PER_DEG)
        assert result.record["endpoint_error_dva"] == pytest.approx(0.0)
        assert result.record["endpoint_entry_x_dva"] == pytest.approx(345.0 / PX_PER_DEG)
        assert result.record["endpoint_entry_y_dva"] == pytest.approx(0.0)
        assert result.record["endpoint_rule"] == "after_dwell"
        assert result.record["endpoint_in_target"] is True
        assert "LANDED" in harness.collector.names()

    def test_with_a_dwell_passing_through_the_target_is_a_miss(self):
        stream = [AWAY, CROSSING, ON_TARGET, InputFrame(gaze=(520.0, 0.0))]
        harness, result = run([check(endpoint_dwell_s=2 * FRAME_S)], stream)
        assert result.outcome is MISS
        assert result.record["endpoint_in_target"] is False
        assert result.record["endpoint_x_dva"] == pytest.approx(520.0 / PX_PER_DEG)
        assert "LANDED" not in harness.collector.names()

    def test_a_blink_at_the_end_of_the_dwell_keeps_the_last_sample(self):
        stream = [AWAY, CROSSING, ON_TARGET, BLINK]
        _h, result = run([check(endpoint_dwell_s=2 * FRAME_S)], stream)
        assert result.outcome is HIT
        assert result.record["endpoint_x_dva"] == pytest.approx(400.0 / PX_PER_DEG)
        assert result.record["endpoint_n_gaps"] == 1

    def test_a_dwell_must_be_positive(self):
        with pytest.raises(ValueError, match="endpoint_dwell_s"):
            check(endpoint_dwell_s=0.0)


class TestABlinkAtTheLanding:
    def test_landing_check_legacy_default_is_a_miss_flagged_not_measured(self):
        _h, result = run([check()], [BLINK])
        assert result.outcome is MISS
        assert result.record["endpoint_measured"] is False

    def test_landing_check_can_end_as_unmeasured(self):
        _h, result = run([check(on_unmeasured=UNMEASURED)], [BLINK])
        assert result.outcome is UNMEASURED
        assert result.record["endpoint_measured"] is False
        assert result.record["endpoint_in_target"] is False
        assert "endpoint_x_dva" not in result.record

    def test_landing_check_with_a_sample_off_target_is_still_a_miss(self):
        stream = [InputFrame(gaze=(200.0, 80.0)), BLINK]
        _h, result = run([check(on_unmeasured=UNMEASURED)], stream)
        assert result.outcome is MISS
        assert result.record["endpoint_measured"] is True

    def sample(self, **kwargs):
        defaults = dict(on_hit=HIT, on_miss=MISS, dwell_s=3 * FRAME_S, onset_event=None)
        return LandingSample(**{**defaults, **kwargs})

    def test_landing_sample_legacy_default_is_a_miss(self):
        _h, result = run([self.sample()], [BLINK])
        assert result.outcome is MISS
        assert result.record["endpoint_measured"] is False

    def test_landing_sample_can_end_as_unmeasured(self):
        _h, result = run([self.sample(on_unmeasured=UNMEASURED)], [BLINK])
        assert result.outcome is UNMEASURED
        assert result.record["endpoint_measured"] is False
        assert result.record["endpoint_n_gaps"] == 1

    def test_landing_sample_with_a_sample_is_judged_as_before(self):
        _h, result = run([self.sample(on_unmeasured=UNMEASURED)], [ON_TARGET, BLINK])
        assert result.outcome is HIT
        _h, result = run([self.sample(on_unmeasured=UNMEASURED)], [AWAY, BLINK])
        assert result.outcome is MISS

    def test_an_unmeasured_verdict_must_be_able_to_end_the_phase(self):
        with pytest.raises(ValueError, match="on_unmeasured"):
            self.sample(on_unmeasured="CONTINUE")
        with pytest.raises(ValueError, match="on_unmeasured"):
            check(on_unmeasured="CONTINUE")


# ---------------------------------------------------------------------------
# A dwell with nothing read after the crossing has no endpoint
# ---------------------------------------------------------------------------


class TestLandingCheckDwellSamples:
    def test_a_blink_right_after_the_crossing_is_not_an_endpoint(self):
        stream = [AWAY, CROSSING, BLINK, BLINK, BLINK]
        harness, result = run([check(endpoint_dwell_s=2 * FRAME_S)], stream)
        assert result.outcome is MISS  # the blink rule, without on_unmeasured
        assert result.record["endpoint_measured"] is False
        assert result.record["endpoint_in_target"] is False
        assert result.record["endpoint_rule"] == "after_dwell"
        assert result.record["endpoint_dwell_samples"] == 0
        # The crossing is kept as the entry, and is not presented as where
        # the eye came to rest.
        assert result.record["endpoint_entry_x_dva"] == pytest.approx(345.0 / PX_PER_DEG)
        assert result.record["endpoint_entry_y_dva"] == pytest.approx(0.0)
        for column in ("endpoint_x_dva", "endpoint_y_dva", "endpoint_error_dva"):
            assert column not in result.record
        assert "LANDED" not in harness.collector.names()

    def test_it_ends_as_unmeasured_when_that_outcome_is_given(self):
        stream = [AWAY, CROSSING, BLINK, BLINK, BLINK]
        phase = check(endpoint_dwell_s=2 * FRAME_S, on_unmeasured=UNMEASURED)
        _h, result = run([phase], stream)
        assert result.outcome is UNMEASURED
        assert result.record["endpoint_measured"] is False
        assert result.record["endpoint_dwell_samples"] == 0
        assert "endpoint_x_dva" not in result.record

    def test_one_sample_after_the_crossing_is_an_endpoint(self):
        stream = [AWAY, CROSSING, ON_TARGET, BLINK, BLINK]
        phase = check(endpoint_dwell_s=2 * FRAME_S, on_unmeasured=UNMEASURED)
        _h, result = run([phase], stream)
        assert result.outcome is HIT
        assert result.record["endpoint_measured"] is True
        assert result.record["endpoint_dwell_samples"] == 1
        assert result.record["endpoint_x_dva"] == pytest.approx(400.0 / PX_PER_DEG)

    def test_the_count_is_on_every_after_dwell_row(self):
        stream = [AWAY, CROSSING, ON_TARGET, ON_TARGET, ON_TARGET]
        _h, result = run([check(endpoint_dwell_s=2 * FRAME_S)], stream)
        assert result.record["endpoint_dwell_samples"] == 2
        # A trial that never entered the region: no dwell, so none.
        _h, result = run([check(endpoint_dwell_s=2 * FRAME_S)], [AWAY] * 8)
        assert result.outcome is MISS
        assert result.record["endpoint_rule"] == "after_dwell"
        assert result.record["endpoint_dwell_samples"] == 0
        assert result.record["endpoint_measured"] is True

    def test_the_crossing_rule_has_no_count(self):
        _h, result = run([check()], [AWAY, CROSSING])
        assert "endpoint_dwell_samples" not in result.record


# ---------------------------------------------------------------------------
# The gap, status and rule columns are checked like any other column
# ---------------------------------------------------------------------------


PREFIXED = {
    "StimulusResponse": lambda prefix: response(rt_record_key=prefix),
    "LandingCheck": lambda prefix: check(record_prefix=prefix),
    "LandingSample": lambda prefix: LandingSample(
        on_hit=HIT, on_miss=MISS, dwell_s=FRAME_S, record_prefix=prefix
    ),
}


class TestColumnPrefixesAreChecked:
    @pytest.mark.parametrize("phase", PREFIXED)
    @pytest.mark.parametrize("prefix", ["", "1st", "my prefix", "rt.ms", None])
    def test_a_prefix_that_is_not_an_identifier_is_refused(self, phase, prefix):
        with pytest.raises(ValueError, match="not a column prefix"):
            PREFIXED[phase](prefix)

    @pytest.mark.parametrize(
        "phase, column",
        [
            ("StimulusResponse", "taken_status"),
            ("StimulusResponse", "taken_n_gaps"),
            ("StimulusResponse", "taken_gap_before_ms"),
            ("LandingCheck", "taken_gap_max_ms"),
            ("LandingCheck", "taken_rule"),
            ("LandingCheck", "taken_dwell_samples"),
            ("LandingCheck", "taken_measured"),
            ("LandingSample", "taken_gap_total_ms"),
            ("LandingSample", "taken_measured"),
        ],
    )
    def test_a_prefix_that_makes_a_framework_column_is_refused(self, monkeypatch, phase, column):
        # None of alhazen's own columns ends in one of these suffixes today,
        # so one is added to stand for the day one does.
        columns = type(_record.TRIAL_RECORD_COLUMNS)((*_record.TRIAL_RECORD_COLUMNS, column))
        monkeypatch.setattr(_record, "TRIAL_RECORD_COLUMNS", columns)
        with pytest.raises(ValueError, match="columns alhazen itself"):
            PREFIXED[phase]("taken")
        PREFIXED[phase]("free")

    @pytest.mark.parametrize("phase", PREFIXED)
    def test_the_default_and_an_ordinary_prefix_are_accepted(self, phase):
        PREFIXED[phase]("saccade_2")


# ---------------------------------------------------------------------------
# The default hold grace at the refresh rates rigs run at
# ---------------------------------------------------------------------------


def run_at(hz, phase_list, inputs):
    """``run`` on a display of ``hz``: the harness is fixed at 60 Hz."""
    clock = FakeClock()
    engine = TrialEngine(
        display=FakeDisplay(clock, 1.0 / hz),
        clock=clock,
        bus=EventBus(),
        schema=EventSchema(("FIX_ON", "STIM_ON")),
        commands=ScriptedCommands(),
        input_provider=ScriptedInputs(inputs),
    )
    target = FakeStimulus("target")
    ctx = TrialContext(
        clock=clock,
        screen=SCREEN,
        rng=np.random.default_rng(0),
        trial_index=1,
        params={"condition": "test"},
        stimuli={"fixation": FakeStimulus("fix"), "target": target},
        regions={"fixation": FIX},
    )
    return engine.run_trial(ctx, list(phase_list)), target


@pytest.mark.parametrize("hz", [60, 120, 144, 240])
@pytest.mark.parametrize("concurrent", [None, ["target"]], ids=["alone", "stimulus_on_screen"])
class TestTheDefaultHoldGraceAtRealRefreshRates:
    HOLD_S = 0.5

    def hold(self, concurrent, **kwargs):
        return HoldFixation(duration_s=self.HOLD_S, on_break=BROKE, concurrent=concurrent, **kwargs)

    @pytest.mark.parametrize("missing", [1, 2])
    def test_one_and_two_missing_frames_are_waited_out(self, hz, concurrent, missing):
        stream = [IN_FIX] * 5 + [BLINK] * missing + [IN_FIX]
        result, target = run_at(hz, [self.hold(concurrent), End()], stream)
        assert result.outcome is DONE
        assert result.record["hold_duration_s_status"] == "held"
        assert result.record["hold_duration_s_n_gaps"] == 1
        assert result.record["hold_duration_s_gap_max_ms"] == pytest.approx(missing * 1000.0 / hz)
        if concurrent:
            # The stimulus stayed up through the gap: every frame of the hold.
            assert target.draw_count == round(self.HOLD_S * hz)

    def test_three_missing_frames_end_it(self, hz, concurrent):
        stream = [IN_FIX] * 5 + [BLINK] * 3 + [IN_FIX]
        result, _target = run_at(hz, [self.hold(concurrent), End()], stream)
        assert result.outcome is BROKE
        assert result.record["hold_duration_s_status"] == "track_lost"

    def test_a_150_ms_blink_still_ends_the_hold(self, hz, concurrent):
        blink = [BLINK] * math.ceil(0.150 * hz)
        stream = [IN_FIX] * 5 + blink + [IN_FIX]
        result, _target = run_at(hz, [self.hold(concurrent), End()], stream)
        assert result.outcome is BROKE
        assert result.record["hold_duration_s_status"] == "track_lost"
        assert result.record["hold_duration_s_n_gaps"] == 1

        lost = self.hold(concurrent, on_track_lost=LOST)
        result, _target = run_at(hz, [lost, End()], stream)
        assert result.outcome is LOST
        assert result.record["hold_duration_s_status"] == "track_lost"

    def test_a_grace_of_zero_is_the_old_rule(self, hz, concurrent):
        stream = [IN_FIX] * 5 + [BLINK] + [IN_FIX]
        phase = self.hold(concurrent, missing_grace_s=0.0)
        result, _target = run_at(hz, [phase, End()], stream)
        assert result.outcome is BROKE
