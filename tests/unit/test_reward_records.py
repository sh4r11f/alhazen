"""Wave 5.5: every reward has a request id and what is known of when it
happened; a volume calibration is of a width at a spacing; a zero-width
reward is never recorded as paid; the manual key does not hold the frame; a
human is never run on a tracker in its non-human-primate mode; Kilosort's
labels are described as what they are.

Synthetic throughout: scripted dispensers, fake clocks, written files.
"""

from __future__ import annotations

import threading
import time

import pytest
import yaml

from alhazen.config.models import (
    DevicesConfig,
    DisplayConfig,
    EyeTrackerConfig,
    RewardHwConfig,
    RewardPulses,
    RigConfig,
)
from alhazen.config.reward_calibration import (
    load_reward_calibration,
    record_reward_calibration,
    spacing_match,
    spacing_refusal,
    ul_per_pulse,
    ul_per_pulse_on,
)
from alhazen.core.commands import Command
from alhazen.core.engine import TrialEngine
from alhazen.core.trial import CANCELLED_BY_LINE_FAULT, TRIAL_RECORD_COLUMNS, RewardRequest
from alhazen.devices.reward import (
    TIMING_OUTPUT_COMMAND,
    ZERO_WIDTH,
    QueuedReward,
    RewardTrace,
    delivers_nothing,
    reward_trace,
    trace_payload,
)
from alhazen.errors import ConfigError, RewardError, RewardLatchedError, RewardUncertainError
from alhazen.session.builder import make_manual_reward, reward_in_pulses
from alhazen.session.reward_payer import RewardPayer
from alhazen.task.reward_policy import RewardPolicy
from alhazen.testing import FakeClock, ScriptedCommands, ScriptedReward
from support import COMPLETED, FRAME_S, MONITOR, EngineHarness, RequestRewardOnFrames, RunForFrames

PAY = RewardPulses(n_pulses=2, pulse_ms=100, inter_pulse_ms=100)
DROP = RewardPulses(n_pulses=1, pulse_ms=50, inter_pulse_ms=0)
ZERO = RewardPulses(n_pulses=2, pulse_ms=0, inter_pulse_ms=100)


class Uncertain(ScriptedReward):
    """Fails after the train may have started."""

    def deliver(self, pulses):
        super().deliver(pulses)
        raise RewardUncertainError("the line could not be confirmed at rest")


class Timed:
    """A dispenser that reports its own reads around the start call, as the
    NI-DAQ and DATAPixx backends do, and takes ``train_s`` of the fake clock."""

    def __init__(self, clock, lead_s=0.002, call_s=0.001, train_s=0.3, seen_s=0.004, fail=None):
        self.clock, self.fail = clock, fail
        self.lead_s, self.call_s, self.train_s, self.seen_s = lead_s, call_s, train_s, seen_s
        self.last_timing = None
        self.calls = 0

    def deliver(self, pulses):
        self.calls += 1
        self.last_timing = None
        if self.fail == "before":
            raise RewardError("refused before anything was played")
        # time.monotonic() is what a backend reads; the worker maps it onto
        # its own clock through the reads it takes at dispatch.
        base = time.monotonic()
        self.clock.advance(self.lead_s + self.call_s)
        self.last_timing = {
            "start_not_before": base + self.lead_s,
            "start_not_after": base + self.lead_s + self.call_s,
            "train_s": self.train_s,
        }
        if self.fail == "after":
            raise RewardUncertainError("failed after the train may have started")
        self.clock.advance(self.train_s + self.seen_s)
        self.last_timing["end_seen_by"] = (
            base + self.lead_s + self.call_s + self.train_s + self.seen_s
        )

    def close(self):
        pass


@pytest.fixture
def worker():
    made: list[QueuedReward] = []

    def make(device=None, clock=None, **scripted):
        device = device if device is not None else ScriptedReward(**scripted)
        wrapper = QueuedReward(device, clock if clock is not None else FakeClock(50.0))
        made.append(wrapper)
        return wrapper, device

    yield make
    for wrapper in made:
        if isinstance(wrapper.dispenser, ScriptedReward):
            wrapper.dispenser.release(1000)
        wrapper.close()


def named(collector, name):
    return [event for event in collector.events if event.name == name]


# ----------------------------------------------------------------------
# Request ids and times
# ----------------------------------------------------------------------


class TestEveryDeliveryHasAnIdAndItsTimes:
    def test_a_synchronous_delivery_leaves_its_trace(self, worker):
        clock = FakeClock(50.0)
        wrapper, _ = worker(clock=clock)
        wrapper.deliver(PAY)
        trace = reward_trace(wrapper)
        assert isinstance(trace, RewardTrace) and trace.request_id == "rw000001"
        timing = trace.timing
        assert timing["clock"] == "session"
        assert timing["requested"] == timing["queued"] == 50.0
        assert timing["dispatched"] == timing["returned"] == 50.0
        assert trace_payload(wrapper) == {"request_id": "rw000001", "timing": timing}

    def test_ids_go_up_by_one_whatever_became_of_the_delivery(self, worker):
        wrapper, device = worker(hold=True)
        wrapper.submit(RewardRequest(DROP, "a", frame=0))
        device.wait_for_attempts(1)
        wrapper.submit(RewardRequest(DROP, "b", frame=1))
        assert wrapper.last_request_id == "rw000002"
        caller = threading.Thread(target=lambda: wrapper.deliver_manual(PAY))
        caller.start()
        device.release(1000)
        caller.join(5.0)
        wrapper.wait_idle()
        done = {c.request.reason: c for c in wrapper.completed()}
        assert done["a"].request_id == "rw000001" and done["a"].error is None
        assert done["b"].request_id == "rw000002" and done["b"].cancelled_by == "manual"
        assert reward_trace(wrapper).request_id == "rw000003"

    def test_a_dispenser_that_reports_no_reads_has_no_hardware_times(self, worker):
        wrapper, _ = worker()
        wrapper.deliver(PAY)
        timing = reward_trace(wrapper).timing
        # deliver() returning is on record, and is not evidence of when an
        # output started or that one physically completed.
        assert timing["dispatched"] is not None and timing["returned"] is not None
        assert timing["hardware_start"] is None and timing["hardware_end"] is None

    def test_a_backends_own_reads_bound_the_start_and_the_end(self, worker):
        clock = FakeClock(50.0)
        wrapper, _ = worker(device=Timed(clock), clock=clock)
        wrapper.deliver(PAY)
        timing = reward_trace(wrapper).timing
        start, end = timing["hardware_start"], timing["hardware_end"]
        assert start["source"] == end["source"] == TIMING_OUTPUT_COMMAND
        # The fake backend takes no real time, so its monotonic reads sit at
        # the dispatch read plus its own offsets.
        assert start["not_before"] == pytest.approx(50.002, abs=1e-3)
        assert start["not_after"] == pytest.approx(50.003, abs=1e-3)
        assert start["not_before"] < start["not_after"]
        # No earlier than the start plus the train; no later than seen done.
        assert end["not_before"] == pytest.approx(start["not_before"] + 0.3)
        assert end["not_after"] == pytest.approx(50.307, abs=1e-3)
        assert timing["dispatched"] == 50.0 and timing["returned"] == pytest.approx(50.307)

    def test_no_single_instant_is_given_as_the_onset(self, worker):
        clock = FakeClock(50.0)
        wrapper, _ = worker(device=Timed(clock), clock=clock)
        wrapper.deliver(PAY)
        timing = reward_trace(wrapper).timing
        for key in ("hardware_start", "hardware_end"):
            assert set(timing[key]) == {"not_before", "not_after", "source"}
            assert "software clock reads" in timing[key]["source"]
            # ... and it is the output command, not the pump.
            assert "not pump movement or fluid delivery" in timing[key]["source"]

    def test_a_failure_before_anything_played_has_no_hardware_times(self, worker):
        clock = FakeClock(50.0)
        wrapper, _ = worker(device=Timed(clock, fail="before"), clock=clock)
        with pytest.raises(RewardError):
            wrapper.deliver(PAY)
        timing = reward_trace(wrapper).timing
        assert timing["hardware_start"] is None and timing["hardware_end"] is None
        assert timing["dispatched"] == 50.0

    def test_an_uncertain_failure_keeps_the_start_and_claims_no_end(self, worker):
        clock = FakeClock(50.0)
        wrapper, _ = worker(device=Timed(clock, fail="after"), clock=clock)
        with pytest.raises(RewardUncertainError):
            wrapper.deliver(PAY)
        timing = reward_trace(wrapper).timing
        assert timing["hardware_start"]["source"] == TIMING_OUTPUT_COMMAND
        assert timing["hardware_end"] is None

    def test_an_uncertain_failure_of_a_plain_dispenser_claims_neither(self, worker):
        wrapper, _ = worker(device=Uncertain())
        with pytest.raises(RewardUncertainError):
            wrapper.deliver(PAY)
        timing = reward_trace(wrapper).timing
        assert timing["hardware_start"] is None and timing["hardware_end"] is None

    def test_a_refusal_by_the_latch_has_an_id_and_never_reached_the_device(self, worker):
        wrapper, device = worker(device=Uncertain())
        with pytest.raises(RewardUncertainError):
            wrapper.deliver(PAY)
        with pytest.raises(RewardLatchedError):
            wrapper.deliver(PAY)
        trace = reward_trace(wrapper)
        assert trace.request_id == "rw000002"
        assert trace.timing["dispatched"] is None and trace.timing["hardware_start"] is None
        # Refused before it joined a line: asked for, never queued.
        assert trace.timing["requested"] is not None and trace.timing["queued"] is None
        assert len(device.attempts) == 1

    def test_the_simulated_dispenser_has_no_hardware_times(self, worker):
        from alhazen.devices.reward import SimulatedReward

        device = SimulatedReward()
        wrapper, _ = worker(device=device)
        wrapper.deliver(PAY)
        timing = reward_trace(wrapper).timing
        assert device.deliveries == [PAY] and device.last_timing is None
        assert timing["dispatched"] is not None and timing["returned"] is not None
        assert timing["hardware_start"] is None and timing["hardware_end"] is None

    def test_a_backend_reporting_something_else_is_not_believed(self, worker):
        device = ScriptedReward()
        device.last_timing = {"finished": 1.0}  # no reads around a start call
        wrapper, _ = worker(device=device)
        wrapper.deliver(PAY)
        timing = reward_trace(wrapper).timing
        assert timing["hardware_start"] is None and timing["hardware_end"] is None

    def test_queued_is_stamped_when_the_job_joins_the_line(self, worker):
        clock = FakeClock(50.0)
        wrapper, device = worker(clock=clock, hold=True)
        wrapper.submit(RewardRequest(DROP, "a", frame=0, requested_t=49.9))
        device.wait_for_attempts(1)
        clock.advance(0.5)
        wrapper.submit(RewardRequest(DROP, "b", frame=1, requested_t=50.2))
        device.release(1000)
        wrapper.wait_idle()
        first, second = wrapper.completed()
        assert (first.timing["requested"], first.timing["queued"]) == (49.9, 50.0)
        assert (second.timing["requested"], second.timing["queued"]) == (50.2, 50.5)

    def test_a_drop_refused_by_the_latch_was_never_queued(self, worker):
        wrapper, _ = worker(device=Uncertain())
        with pytest.raises(RewardUncertainError):
            wrapper.deliver(PAY)
        wrapper.submit(RewardRequest(DROP, "late", frame=0))
        (done,) = wrapper.completed()
        assert done.cancelled_by == "reward line faulted"
        assert done.timing["requested"] is not None and done.timing["queued"] is None

    def test_a_manual_key_refused_by_the_latch_was_never_queued(self, worker):
        wrapper, _ = worker(device=Uncertain())
        with pytest.raises(RewardUncertainError):
            wrapper.deliver(PAY)
        with pytest.raises(RewardLatchedError):
            wrapper.submit_manual(PAY)
        assert reward_trace(wrapper).timing["queued"] is None

    def test_a_request_after_close_was_never_queued(self):
        wrapper = QueuedReward(ScriptedReward(), FakeClock(1.0))
        wrapper.close()
        with pytest.raises(RewardError):
            wrapper.deliver(PAY)
        assert reward_trace(wrapper).timing["queued"] is None

    def test_a_zero_width_manual_key_was_never_queued(self, worker):
        wrapper, _ = worker()
        wrapper.submit_manual(ZERO)
        (done,) = wrapper.completed()
        assert done.delivered_nothing and done.timing["queued"] is None

    def test_requested_is_when_the_phase_asked_and_queued_when_it_joined(self, worker):
        clock = FakeClock(50.0)
        wrapper, _ = worker(clock=clock)
        asked = RewardRequest(DROP, "hold", frame=3, requested_t=49.99)
        wrapper.submit(asked)
        wrapper.wait_idle()
        (done,) = wrapper.completed()
        assert done.timing["requested"] == 49.99 and done.timing["queued"] == 50.0
        assert done.trace() == {"request_id": "rw000001", "timing": done.timing}

    def test_a_drop_cancelled_in_the_queue_has_its_id_and_no_hardware_times(self, worker):
        wrapper, device = worker(hold=True)
        wrapper.submit(RewardRequest(DROP, "a", frame=0))
        device.wait_for_attempts(1)
        wrapper.submit(RewardRequest(DROP, "b", frame=1))
        wrapper.submit_manual(PAY)
        cancelled = [c for c in wrapper.completed() if c.cancelled_by == "manual"]
        assert [c.request_id for c in cancelled] == ["rw000002"]
        assert cancelled[0].timing["dispatched"] is None
        assert cancelled[0].timing["hardware_start"] is None

    def test_the_session_clock_is_the_one_configured(self, worker):
        wrapper, _ = worker()
        session_clock = FakeClock(1234.5)
        wrapper.configure(session_clock)
        wrapper.deliver(PAY)
        assert reward_trace(wrapper).timing["requested"] == 1234.5

    def test_a_bare_device_has_no_trace(self):
        assert reward_trace(ScriptedReward()) is None and trace_payload(ScriptedReward()) == {}

    def test_the_trial_row_has_a_column_for_the_ids(self):
        assert "reward_request_ids" in TRIAL_RECORD_COLUMNS


class TestTheEventsCarryThem:
    def test_a_mid_trial_drop_has_one_id_on_all_its_events_and_the_row(self, worker):
        wrapper, _ = worker()
        harness = EngineHarness(reward_requests=wrapper)
        wrapper.configure(harness.clock)  # as the session builder does
        ctx = harness.ctx()
        harness.engine.run_trial(ctx, [RequestRewardOnFrames(4, COMPLETED, on_frames=(1, 2))])
        harness.engine.settle_rewards(ctx)
        commanded = named(harness.collector, "REWARD")
        delivered = named(harness.collector, "REWARD_DELIVERED")
        assert [e.payload["request_id"] for e in commanded] == ["rw000001", "rw000002"]
        assert [e.payload["request_id"] for e in delivered] == ["rw000001", "rw000002"]
        assert ctx.record["reward_request_ids"] == "rw000001;rw000002"
        timing = delivered[0].payload["timing"]
        # Asked on frame 1 (after one flip), commanded after the next flip.
        assert timing["requested"] == pytest.approx(1 * FRAME_S)
        assert timing["queued"] == pytest.approx(2 * FRAME_S)
        assert timing["dispatched"] is not None
        assert timing["hardware_start"] is None and timing["hardware_end"] is None
        # What was there before is still there.
        assert delivered[0].payload["reason"] == "hold" and delivered[0].payload["frame"] == 1

    def test_a_failed_drop_carries_its_id(self, worker):
        wrapper, _ = worker(fail=(1,))
        harness = EngineHarness(reward_requests=wrapper)
        ctx = harness.ctx()
        harness.engine.run_trial(ctx, [RequestRewardOnFrames(3, COMPLETED, on_frames=(0,))])
        harness.engine.settle_rewards(ctx)
        (failed,) = named(harness.collector, "REWARD_FAILED")
        assert failed.payload["request_id"] == "rw000001"
        assert failed.payload["timing"]["hardware_start"] is None
        assert ctx.record["n_mid_trial_reward_failures"] == 1

    def payer(self, wrapper):
        emitted: list[tuple[str, dict]] = []

        def emit(ctx, name, payload):
            emitted.append((name, payload))

        policy = RewardPolicy(by_outcome={"COMPLETED": PAY})
        display = EngineHarness().display
        return RewardPayer(wrapper, policy, display, emit), emitted

    def test_the_end_of_trial_pay_carries_its_id_and_marks_the_row(self, worker):
        wrapper, _ = worker()
        payer, emitted = self.payer(wrapper)
        ctx = EngineHarness().ctx()
        assert payer.deliver(ctx, COMPLETED) is False
        ((name, payload),) = emitted
        assert name == "REWARD" and payload["request_id"] == "rw000001"
        assert payload["manual"] is False and payload["outcome"] == "COMPLETED"
        assert payload["timing"]["returned"] is not None
        assert ctx.record["rewarded"] is True
        assert ctx.record["reward_request_ids"] == "rw000001"

    def test_a_failed_pay_carries_its_id(self, worker):
        wrapper, _ = worker(fail=(1,))
        payer, emitted = self.payer(wrapper)
        ctx = EngineHarness().ctx()
        assert payer.deliver(ctx, COMPLETED) is True
        ((name, payload),) = emitted
        assert name == "REWARD_FAILED" and payload["request_id"] == "rw000001"
        assert payload["uncertain"] is False and ctx.record["rewarded"] is False

    def test_an_uncertain_pay_keeps_its_record_and_gains_the_id(self, worker):
        wrapper, _ = worker(device=Uncertain())
        payer, emitted = self.payer(wrapper)
        ctx = EngineHarness().ctx()
        assert payer.deliver(ctx, COMPLETED) is True
        ((name, payload),) = emitted
        assert name == "REWARD_FAILED" and payload["uncertain"] is True
        assert payload["pulses"] == PAY.model_dump(mode="json")
        assert payload["request_id"] == "rw000001"
        assert "rewarded" in ctx.record and ctx.record["rewarded"] is None
        # ... and the next pay is refused by the latch, with its own id.
        ctx2 = EngineHarness().ctx(trial_index=2)
        assert payer.deliver(ctx2, COMPLETED) is True
        name, payload = emitted[-1]
        assert name == "REWARD_CANCELLED" and payload["request_id"] == "rw000002"
        assert ctx2.record["rewarded"] is False

    def test_a_bare_device_pays_as_before_with_no_new_keys(self):
        device = ScriptedReward()
        payer, emitted = self.payer(device)
        ctx = EngineHarness().ctx()
        payer.deliver(ctx, COMPLETED)
        assert emitted == [
            (
                "REWARD",
                {"manual": False, "outcome": "COMPLETED", "pulses": PAY.model_dump(mode="json")},
            )
        ]
        assert "reward_request_ids" not in ctx.record

    def test_pay_once_still_pays_a_planned_trial_once(self, worker):
        wrapper, device = worker()
        emitted: list[tuple[str, dict]] = []
        policy = RewardPolicy(by_outcome={"COMPLETED": PAY}, pay_recycled_once=True)
        payer = RewardPayer(
            wrapper, policy, EngineHarness().display, lambda c, n, p: emitted.append((n, p))
        )
        first, second, other = (EngineHarness().ctx(trial_index=i) for i in (1, 2, 3))
        payer.deliver(first, COMPLETED, plan_key="plan-1")
        payer.deliver(second, COMPLETED, plan_key="plan-1")
        payer.deliver(other, COMPLETED, plan_key="plan-2")
        assert [name for name, _ in emitted] == ["REWARD", "NO_REWARD", "REWARD"]
        assert emitted[1][1] == {"outcome": "COMPLETED", "reason": "paid_on_recycled_attempt"}
        assert second.record["reward_withheld"] == "paid_on_recycled_attempt"
        assert "reward_request_ids" not in second.record
        assert [e[1]["request_id"] for e in (emitted[0], emitted[2])] == ["rw000001", "rw000002"]
        assert len(device.deliveries) == 2

    def test_the_pause_menus_hook_gives_the_trace(self, worker):
        wrapper, _ = worker()
        hook = make_manual_reward(wrapper, PAY)
        hook()
        assert hook.trace()["request_id"] == "rw000001"
        bare = make_manual_reward(ScriptedReward(), PAY)
        bare()
        assert bare.trace() == {}


# ----------------------------------------------------------------------
# A zero-width reward is never recorded as paid
# ----------------------------------------------------------------------


class TestZeroWidth:
    @pytest.mark.parametrize(
        ("pulses", "nothing"),
        [(ZERO, True), (RewardPulses(n_pulses=0, pulse_ms=100), True), (PAY, False), (DROP, False)],
    )
    def test_what_delivers_nothing(self, pulses, nothing):
        assert delivers_nothing(pulses) is nothing

    def test_the_worker_never_sends_it_to_the_device(self, worker):
        wrapper, device = worker()
        wrapper.deliver(ZERO)
        trace = reward_trace(wrapper)
        assert trace.delivered_nothing is True and device.attempts == []
        assert trace.timing["dispatched"] is None and trace.timing["hardware_start"] is None

    def test_the_end_of_trial_pay_is_no_reward_and_the_row_is_not_paid(self, worker):
        wrapper, device = worker()
        emitted: list[tuple[str, dict]] = []
        policy = RewardPolicy(by_outcome={"COMPLETED": ZERO}, pay_recycled_once=True)
        payer = RewardPayer(
            wrapper, policy, EngineHarness().display, lambda c, n, p: emitted.append((n, p))
        )
        ctx = EngineHarness().ctx()
        assert payer.deliver(ctx, COMPLETED, plan_key="plan-1") is False
        assert emitted == [
            (
                "NO_REWARD",
                {
                    "outcome": "COMPLETED",
                    "reason": ZERO_WIDTH,
                    "pulses": ZERO.model_dump(mode="json"),
                },
            )
        ]
        assert "rewarded" not in ctx.record and device.attempts == []
        # Nothing was paid, so pay-once has not used the planned trial up.
        assert payer._paid_plans == set()

    def test_the_same_through_a_bare_device(self):
        device = ScriptedReward()
        emitted: list[tuple[str, dict]] = []
        payer = RewardPayer(
            device,
            RewardPolicy(by_outcome={"COMPLETED": ZERO}),
            EngineHarness().display,
            lambda c, n, p: emitted.append((n, p)),
        )
        ctx = EngineHarness().ctx()
        payer.deliver(ctx, COMPLETED)
        assert emitted[0][0] == "NO_REWARD" and "rewarded" not in ctx.record
        assert device.attempts == []

    def test_a_queued_manual_reward_of_zero_width_is_not_a_reward(self, worker):
        wrapper, device = worker(hold=True)
        wrapper.submit(RewardRequest(DROP, "a", frame=0))
        device.wait_for_attempts(1)
        wrapper.submit(RewardRequest(DROP, "b", frame=1))
        wrapper.submit_manual(ZERO)
        (done,) = wrapper.completed()
        assert done.manual and done.delivered_nothing and done.cancelled_by is None
        # It cancelled nothing: the waiting drop is still delivered.
        device.release(1000)
        wrapper.wait_idle()
        assert [c.cancelled_by for c in wrapper.completed()] == [None, None]
        assert len(device.attempts) == 2


# ----------------------------------------------------------------------
# The manual key does not hold the frame
# ----------------------------------------------------------------------


def keyed_engine(wrapper, on_frame=1, n_frames=6, pulses=PAY):
    """An engine whose manual key queues on ``wrapper``, with the key
    pressed on the given poll."""
    batches = [[] for _ in range(on_frame)] + [[Command.MANUAL_REWARD]]
    harness = EngineHarness(commands=ScriptedCommands(batches))
    harness.engine = TrialEngine(
        display=harness.display,
        clock=harness.clock,
        bus=harness.bus,
        schema=harness.schema,
        commands=harness.commands,
        queue_manual_reward=lambda: wrapper.submit_manual(pulses),
        reward_worker=wrapper,
        manual_reward_payload={"pulses": pulses.model_dump(mode="json")},
        on_manual_reward=lambda: pytest.fail("the key must not wait for the pump"),
    )
    return harness, RunForFrames(n_frames, COMPLETED)


class FirstDropOnTheValve(RequestRewardOnFrames):
    """Waits, on its second frame, until the first drop is on the valve, so
    what the manual key finds waiting does not depend on thread timing."""

    device: ScriptedReward

    def on_frame(self, ctx):
        if self._frame == 1:
            self.device.wait_for_attempts(1)
        return super().on_frame(ctx)


class TestTheManualKeyDoesNotFreezeTheDisplay:
    def test_frames_keep_flipping_while_the_pump_runs(self, worker):
        wrapper, device = worker(hold=True)
        wrapper.configure(FakeClock(0.0))
        harness, phase = keyed_engine(wrapper)
        ctx = harness.ctx()
        # The device holds the train for the whole trial: a key that waited
        # for the pump would never return, and this trial would hang.
        result = harness.engine.run_trial(ctx, [phase])
        assert result.outcome == COMPLETED and len(phase.frames_seen) == 7
        assert all(dt == pytest.approx(FRAME_S) for dt in phase.frames_seen)
        device.wait_for_attempts(1)
        assert device.deliveries == []
        # Nothing claims a reward the pump has not delivered.
        assert named(harness.collector, "REWARD") == []
        device.release(1)
        harness.engine.settle_rewards(ctx)
        (reward,) = named(harness.collector, "REWARD")
        assert reward.payload["manual"] is True
        assert reward.payload["pulses"] == PAY.model_dump(mode="json")
        assert reward.payload["request_id"] == "rw000001"
        assert reward.payload["timing"]["returned"] is not None
        assert ctx.record["reward_request_ids"] == "rw000001"
        assert harness.engine.manual_reward_failures == 0

    def test_the_reward_is_reported_within_the_trial_when_the_pump_is_quick(self, worker):
        wrapper, _ = worker()
        harness, phase = keyed_engine(wrapper, n_frames=40)
        ctx = harness.ctx()
        harness.engine.run_trial(ctx, [phase])
        harness.engine.settle_rewards(ctx)
        assert len(named(harness.collector, "REWARD")) == 1

    def test_it_still_cancels_the_waiting_drops_at_once(self, worker):
        wrapper, device = worker(hold=True)
        batches = [[], [], [], [Command.MANUAL_REWARD]]
        harness = EngineHarness(commands=ScriptedCommands(batches))
        harness.engine = TrialEngine(
            display=harness.display,
            clock=harness.clock,
            bus=harness.bus,
            schema=harness.schema,
            commands=harness.commands,
            reward_requests=wrapper,
            queue_manual_reward=lambda: wrapper.submit_manual(PAY),
            manual_reward_payload={"pulses": PAY.model_dump(mode="json")},
        )
        ctx = harness.ctx()
        phase = FirstDropOnTheValve(8, COMPLETED, on_frames=(0, 1))
        phase.device = device
        harness.engine.run_trial(ctx, [phase])
        (cancelled,) = named(harness.collector, "REWARD_CANCELLED")
        assert cancelled.payload["cancelled_by"] == "manual"
        assert cancelled.payload["request_id"] == "rw000002"
        assert ctx.record["n_mid_trial_rewards_cancelled"] == 1
        device.release(1000)
        harness.engine.settle_rewards(ctx)
        names = [e.name for e in harness.collector.events if e.name.startswith("REWARD")]
        assert names == ["REWARD", "REWARD", "REWARD_CANCELLED", "REWARD_DELIVERED", "REWARD"]
        manual = named(harness.collector, "REWARD")[-1]
        assert manual.payload["manual"] is True and manual.payload["request_id"] == "rw000003"
        assert ctx.record["reward_request_ids"] == "rw000001;rw000002;rw000003"

    def test_a_failure_is_recorded_and_counted_for_the_pause(self, worker):
        wrapper, _ = worker(fail=(1,))
        harness, phase = keyed_engine(wrapper)
        ctx = harness.ctx()
        harness.engine.run_trial(ctx, [phase])
        harness.engine.settle_rewards(ctx)
        (failed,) = named(harness.collector, "REWARD_FAILED")
        assert failed.payload["manual"] is True and failed.payload["uncertain"] is False
        assert failed.payload["request_id"] == "rw000001"
        assert named(harness.collector, "REWARD") == []
        assert harness.engine.manual_reward_failures == 1
        # The count is the trial's: the next one starts clean.
        harness.engine.run_trial(harness.ctx(trial_index=2), [RunForFrames(1, COMPLETED)])
        assert harness.engine.manual_reward_failures == 0

    def test_an_uncertain_failure_is_recorded_as_uncertain_and_latches(self, worker):
        wrapper, _ = worker(device=Uncertain())
        harness, phase = keyed_engine(wrapper)
        ctx = harness.ctx()
        harness.engine.run_trial(ctx, [phase])
        harness.engine.settle_rewards(ctx)
        (failed,) = named(harness.collector, "REWARD_FAILED")
        assert failed.payload["uncertain"] is True and wrapper.latched

    def test_a_latched_queue_refuses_the_key_and_says_so(self, worker):
        wrapper, device = worker(device=Uncertain())
        with pytest.raises(RewardUncertainError):
            wrapper.deliver(PAY)
        harness, phase = keyed_engine(wrapper)
        ctx = harness.ctx()
        harness.engine.run_trial(ctx, [phase])
        (cancelled,) = named(harness.collector, "REWARD_CANCELLED")
        assert cancelled.payload["manual"] is True
        assert cancelled.payload["cancelled_by"] == "reward line faulted"
        assert len(device.attempts) == 1 and named(harness.collector, "REWARD") == []

    def test_a_zero_width_manual_reward_is_not_recorded_as_a_reward(self, worker):
        wrapper, device = worker()
        harness, phase = keyed_engine(wrapper, pulses=ZERO)
        ctx = harness.ctx()
        harness.engine.run_trial(ctx, [phase])
        harness.engine.settle_rewards(ctx)
        assert named(harness.collector, "REWARD") == [] and device.attempts == []
        (cancelled,) = named(harness.collector, "REWARD_CANCELLED")
        assert cancelled.payload["cancelled_by"] == ZERO_WIDTH
        assert cancelled.payload["manual"] is True

    def test_an_engine_with_no_worker_waits_as_it_always_did(self):
        pressed: list[int] = []
        harness = EngineHarness(
            commands=ScriptedCommands([[], [Command.MANUAL_REWARD]]),
            on_manual_reward=lambda: pressed.append(1),
        )
        harness.engine.run_trial(harness.ctx(), [RunForFrames(3, COMPLETED)])
        assert pressed == [1]
        (reward,) = named(harness.collector, "REWARD")
        assert reward.payload == {"manual": True}


# ----------------------------------------------------------------------
# Volume calibration is of a width at a spacing
# ----------------------------------------------------------------------

HW = RewardHwConfig(backend="simulated")


def calibration(tmp_path, inter_pulse_ms=200, pulse_ms=100, ul_per_pulse=50.0, **extra):
    rig = tmp_path / "rig.yaml"
    entry = {
        "pulse_ms": pulse_ms,
        "ul_per_pulse": ul_per_pulse,
        "line": HW.line,
        "voltage": HW.voltage,
        **(HW.calibration_identity() or {}),
        **extra,
    }
    if inter_pulse_ms is not None:
        entry["inter_pulse_ms"] = inter_pulse_ms
    record_reward_calibration(rig, entry)
    return rig, load_reward_calibration(rig)


def volume(gap, ul=100.0):
    return RewardPulses(pulse_ms=100, inter_pulse_ms=gap, volume_ul=ul)


class TestCalibrationIsKeyedToSpacing:
    def test_the_measured_spacing_serves(self, tmp_path):
        _, cal = calibration(tmp_path, 200)
        entry = ul_per_pulse_on(cal, pulse_ms=100, hardware=HW, inter_pulse_ms=200)
        assert entry["ul_per_pulse"] == 50.0

    def test_another_spacing_is_not_measured(self, tmp_path):
        _, cal = calibration(tmp_path, 200)
        assert ul_per_pulse_on(cal, pulse_ms=100, hardware=HW, inter_pulse_ms=50) is None

    def test_a_caller_that_does_not_ask_about_spacing_reads_as_before(self, tmp_path):
        _, cal = calibration(tmp_path, 200)
        assert ul_per_pulse_on(cal, pulse_ms=100, hardware=HW)["ul_per_pulse"] == 50.0
        assert ul_per_pulse(cal, pulse_ms=100, line=HW.line, voltage=HW.voltage) is not None

    def test_a_continuous_train_is_refused_on_separated_pulses(self, tmp_path):
        _, cal = calibration(tmp_path, 200)
        entry = cal["widths"][100]
        why = spacing_refusal(entry, 0)
        assert "zero-gap (continuous)" in why and "200 ms apart" in why
        assert ul_per_pulse_on(cal, pulse_ms=100, hardware=HW, inter_pulse_ms=0) is None

    def test_separated_pulses_are_refused_on_a_continuous_measurement(self, tmp_path):
        _, cal = calibration(tmp_path, 0, pulses_per_train=4)
        assert spacing_refusal(cal["widths"][100], 0, 4) is None
        assert "zero-gap (continuous)" in spacing_refusal(cal["widths"][100], 200, 4)
        assert "zero-gap (continuous)" in spacing_refusal(cal["widths"][100], 200)

    def test_an_entry_that_does_not_say_serves_separated_pulses_only(self, tmp_path):
        # A file written by hand, or before the spacing was kept.
        _, cal = calibration(tmp_path, None)
        entry = cal["widths"][100]
        assert spacing_refusal(entry, 200) is None and spacing_refusal(entry, 50) is None
        assert "does not say how its pulses were spaced" in spacing_refusal(entry, 0)

    def test_a_measured_separated_spacing_is_called_measured(self, tmp_path):
        _, cal = calibration(tmp_path, 200, pulses_per_train=10)
        # The count may differ: the average is of separated pulses.
        for count in (1, 2, 10, 25, None):
            assert spacing_match(cal["widths"][100], 200, count) == (None, "measured")

    def test_an_unrecorded_spacing_is_compatible_and_never_called_measured(self, tmp_path):
        _, cal = calibration(tmp_path, None)
        entry = cal["widths"][100]
        assert spacing_match(entry, 200, 3) == (None, "not_recorded")
        assert spacing_match(entry, 50, 3) == (None, "not_recorded")
        assert spacing_match(entry, 0, 1) == (None, "not_recorded")  # one pulse: no spacing
        refusal, spacing = spacing_match(entry, 0, 3)
        assert spacing is None and "does not say how its pulses were spaced" in refusal

    # --- a zero-gap calibration is of one opening: pulse_ms x pulses_per_train

    def test_a_continuous_opening_of_the_measured_count_is_measured(self, tmp_path):
        _, cal = calibration(tmp_path, 0, pulses_per_train=4, pulse_ms=20, ul_per_pulse=10.0)
        assert spacing_match(cal["widths"][20], 0, 4) == (None, "measured")

    @pytest.mark.parametrize("count", [2, 3, 5, 8, None])
    def test_a_continuous_opening_of_another_count_is_refused(self, tmp_path, count):
        # 4 x 20 ms weighed as one 80 ms opening says nothing of 2 x 20 ms.
        _, cal = calibration(tmp_path, 0, pulses_per_train=4, pulse_ms=20, ul_per_pulse=10.0)
        refusal, spacing = spacing_match(cal["widths"][20], 0, count)
        assert spacing is None
        assert "one continuous opening of 4 x 20 ms" in refusal
        assert "none is worked out from its per-pulse average" in refusal

    def test_a_continuous_entry_with_no_count_measures_no_opening(self, tmp_path):
        _, cal = calibration(tmp_path, 0, pulse_ms=20, ul_per_pulse=10.0)
        refusal, _ = spacing_match(cal["widths"][20], 0, 4)
        assert "pulse count was not recorded" in refusal

    def test_a_single_pulse_and_a_continuous_measurement(self, tmp_path):
        _, four = calibration(tmp_path, 0, pulses_per_train=4, pulse_ms=20)
        assert "this reward is a single pulse" in spacing_refusal(four["widths"][20], 0, 1)
        (tmp_path / "one").mkdir()
        _, one = calibration(tmp_path / "one", 0, pulses_per_train=1, pulse_ms=20)
        assert spacing_match(one["widths"][20], 0, 1) == (None, "measured")

    def continuous(self, tmp_path, ul):
        """A 4 x 20 ms continuous opening weighed at 40 µL (10 µL a pulse),
        and a session asking for ``ul`` µL of zero-gap 20 ms pulses."""
        rig, _ = calibration(tmp_path, 0, pulses_per_train=4, pulse_ms=20, ul_per_pulse=10.0)
        pulses = RewardPulses(pulse_ms=20, inter_pulse_ms=0, volume_ul=ul)
        return rig, RewardPolicy(by_outcome={"COMPLETED": pulses})

    def test_a_session_asking_for_the_measured_opening_gets_it(self, tmp_path):
        rig, policy = self.continuous(tmp_path, 40.0)
        converted = reward_in_pulses(policy, rig, self.rig_cfg(), None, "demo")
        assert converted.by_outcome["COMPLETED"].n_pulses == 4

    @pytest.mark.parametrize(("ul", "count"), [(20.0, 2), (80.0, 8), (30.0, 3)])
    def test_a_session_asking_for_another_opening_is_refused(self, tmp_path, ul, count):
        # The reviewed case: the per-pulse average would authorize 2 x 20 ms.
        rig, policy = self.continuous(tmp_path, ul)
        with pytest.raises(ConfigError) as refused:
            reward_in_pulses(policy, rig, self.rig_cfg(), None, "demo")
        assert f"({count} x 20 ms)" in str(refused.value)
        assert "one continuous opening of 4 x 20 ms" in str(refused.value)

    def test_an_unrecorded_spacing_runs_and_says_so(self, tmp_path, caplog):
        rig, _ = calibration(tmp_path, None)
        policy = reward_in_pulses(self.policy(200), rig, self.rig_cfg(), None, "demo")
        assert policy.by_outcome["COMPLETED"].n_pulses == 2
        assert "does not record how its pulses were spaced" in caplog.text
        assert "not as one made at this reward's 200 ms spacing" in caplog.text

    def test_a_measured_spacing_says_nothing(self, tmp_path, caplog):
        rig, _ = calibration(tmp_path, 200)
        reward_in_pulses(self.policy(200), rig, self.rig_cfg(), None, "demo")
        assert "does not record" not in caplog.text

    def test_an_unrecorded_spacing_still_refuses_a_continuous_session(self, tmp_path):
        rig, _ = calibration(tmp_path, None)
        with pytest.raises(ConfigError, match="does not say how its pulses were spaced"):
            reward_in_pulses(self.policy(0), rig, self.rig_cfg(), None, "demo")

    def policy(self, gap):
        return RewardPolicy(by_outcome={"COMPLETED": volume(gap)})

    def rig_cfg(self):
        return RigConfig(
            monitor=MONITOR,
            display=DisplayConfig(backend="simulated"),
            devices=DevicesConfig(reward=HW),
            data_root="data",
        )

    def test_a_session_at_the_measured_spacing_gets_its_pulse_count(self, tmp_path):
        rig, _ = calibration(tmp_path, 200)
        policy = reward_in_pulses(self.policy(200), rig, self.rig_cfg(), None, "demo")
        assert policy.by_outcome["COMPLETED"].n_pulses == 2

    def test_a_session_at_another_spacing_is_refused_by_name(self, tmp_path):
        rig, _ = calibration(tmp_path, 200)
        with pytest.raises(ConfigError, match="200 ms apart.*50 ms apart"):
            reward_in_pulses(self.policy(50), rig, self.rig_cfg(), None, "demo")

    def test_a_continuous_session_is_refused_on_separated_pulses(self, tmp_path):
        rig, _ = calibration(tmp_path, 200)
        with pytest.raises(ConfigError, match=r"zero-gap \(continuous\) train"):
            reward_in_pulses(self.policy(0), rig, self.rig_cfg(), None, "demo")

    def test_a_reward_given_in_pulses_is_never_asked_about_spacing(self, tmp_path):
        rig, _ = calibration(tmp_path, 200)
        pulses = RewardPulses(pulse_ms=100, inter_pulse_ms=0)
        counted = RewardPolicy(by_outcome={"COMPLETED": pulses})
        assert reward_in_pulses(counted, rig, self.rig_cfg(), None, "demo") == counted

    def test_the_file_keeps_its_schema(self, tmp_path):
        rig, _ = calibration(tmp_path, 200)
        stored = yaml.safe_load((tmp_path / "rig.reward.yaml").read_text())
        assert stored["schema_version"] == 1 and stored["widths"]["100"]["inter_pulse_ms"] == 200


# ----------------------------------------------------------------------
# Kilosort's labels
# ----------------------------------------------------------------------


class TestKilosortLabels:
    def sort(self, tmp_path, group=None, automatic=None):
        import numpy as np

        from alhazen.analysis.io.kilosort import read_kilosort

        sort_dir = tmp_path / "sort"
        sort_dir.mkdir()
        np.save(sort_dir / "spike_times.npy", np.array([10, 20, 30]))
        np.save(sort_dir / "spike_clusters.npy", np.array([1, 2, 3]))
        for name, labels in (("cluster_group.tsv", group), ("cluster_KSLabel.tsv", automatic)):
            if labels is not None:
                rows = "".join(f"{unit}\t{label}\n" for unit, label in labels.items())
                (sort_dir / name).write_text("cluster_id\tgroup\n" + rows)
        return read_kilosort(sort_dir, 30000.0)

    AUTO = {1: "good", 2: "mua", 3: "good"}

    def test_an_untouched_sort_is_kilosorts_own_labels(self, tmp_path):
        data = self.sort(tmp_path, group=self.AUTO, automatic=self.AUTO)
        assert data.label_source == "kilosort_automatic_or_unchanged"
        assert data.good_units() == [1, 3]  # the units are the same as before

    def test_a_group_file_that_differs_was_curated(self, tmp_path):
        curated = {1: "good", 2: "mua", 3: "noise"}
        data = self.sort(tmp_path, group=curated, automatic=self.AUTO)
        assert data.label_source == "curated" and data.good_units() == [1]

    def test_a_group_file_alone_does_not_say_whose_it_is(self, tmp_path):
        data = self.sort(tmp_path, group=self.AUTO)
        assert data.label_source == "unknown" and data.good_units() == [1, 3]

    def test_only_kilosorts_labels_gives_no_good_units_as_before(self, tmp_path):
        data = self.sort(tmp_path, automatic=self.AUTO)
        assert data.label_source == "kilosort_automatic" and data.good_units() == []

    def test_no_label_files(self, tmp_path):
        data = self.sort(tmp_path)
        assert data.label_source == "none" and data.good_units() == []


# ----------------------------------------------------------------------
# A whole session, as the builder wires it
# ----------------------------------------------------------------------


class TestInABuiltSession:
    def run(self, tmp_path, device):
        import csv
        import json

        from alhazen import Duration, Model, Task, TrialPlan
        from alhazen import outcomes as declare_outcomes
        from alhazen.core.events import EventSchema
        from alhazen.paradigms.base import Condition, SimpleSequence
        from alhazen.session.builder import build_session

        class Params(Model):
            n_trials: int = 1

        class Paid(Task):
            name = "paid"
            events = EventSchema(())
            outcomes = declare_outcomes(DONE=dict(completed=True, success=True))
            params_model = Params
            mid_trial_reward = True
            reward = RewardPolicy(by_outcome={"DONE": PAY})

            def make_source(self, params, rng):
                return SimpleSequence([Condition({})], n_repeats=2, rng=rng)

            def build_trial(self, setup):
                done = self.outcomes["DONE"]
                return TrialPlan(
                    phases=[RequestRewardOnFrames(3, done, on_frames=(1,), pulses=DROP)]
                )

        session = build_session(
            rig=RigConfig(
                monitor=MONITOR, display=DisplayConfig(backend="simulated"), data_root=tmp_path
            ),
            subject="t01",
            session=1,
            run=1,
            task=Paid(Params()),
            seed=1,
            iti=Duration(ms=0),
            simulated_frame_period_s=0.0,
            date_yyyymmdd="20260826",
            reward=device,
        )
        session.run()
        (events_path,) = tmp_path.rglob("*_events.csv")
        (trials_path,) = tmp_path.rglob("*_trials.csv")
        with events_path.open() as f:
            events = [
                (row["event"], json.loads(row["payload_json"] or "{}"), float(row["t"]))
                for row in csv.DictReader(f)
            ]
        with trials_path.open() as f:
            trials = list(csv.DictReader(f))
        return events, trials

    def test_ids_and_times_reach_events_and_the_trial_rows(self, tmp_path):
        device = ScriptedReward()
        events, trials = self.run(tmp_path, device)
        rewards = [(name, payload) for name, payload, _ in events if name.startswith("REWARD")]
        ids = [payload["request_id"] for _, payload in rewards]
        # Per trial: the drop commanded, the drop delivered, the pay.
        assert [name for name, _ in rewards] == ["REWARD", "REWARD_DELIVERED", "REWARD"] * 2
        assert ids == ["rw000001", "rw000001", "rw000002", "rw000003", "rw000003", "rw000004"]
        assert [row["reward_request_ids"] for row in trials] == [
            "rw000001;rw000002",
            "rw000003;rw000004",
        ]
        assert [row["rewarded"] for row in trials] == ["True", "True"]
        # The times are on the session clock the events are stamped on.
        for name, payload, t in events:
            if name == "REWARD_DELIVERED" or (name == "REWARD" and not payload.get("reason")):
                timing = payload["timing"]
                assert timing["clock"] == "session"
                assert timing["requested"] <= timing["queued"] <= timing["dispatched"]
                assert timing["returned"] <= t
                # A scripted dispenser has no line: no hardware times.
                assert timing["hardware_start"] is None and timing["hardware_end"] is None
        assert len(device.deliveries) == 4


class TestTheSessionsVolumeTotalsAreKeyedToSpacing:
    """session.json's and the live monitor's µL totals price a delivery only
    by a measurement of its width at its spacing."""

    def totals(self, tmp_path, measured_gap, *pulses):
        import json

        from alhazen.live_monitor.juice import JuiceLedger, juice_totals, ul_by_width

        _, cal = calibration(tmp_path, measured_gap)
        ul = ul_by_width(cal, line=HW.line, voltage=HW.voltage, identity=HW.calibration_identity())
        events = [
            {
                "event": "REWARD",
                "trial_index": index + 1,
                "payload_json": json.dumps(
                    {"manual": False, "outcome": "DONE", "pulses": p.model_dump(mode="json")}
                ),
            }
            for index, p in enumerate(pulses)
        ]
        ledger = JuiceLedger(ul)
        ledger.update(events)
        totals = juice_totals(events, ul)
        assert ledger.payload()["unit"] == totals["unit"]
        return totals

    def test_the_measured_spacing_is_priced(self, tmp_path):
        totals = self.totals(tmp_path, 200, RewardPulses(n_pulses=2, pulse_ms=100))
        assert totals["unit"] == "µL" and totals["volume_ul"] == 100.0

    def test_another_spacing_falls_back_to_pulses(self, tmp_path):
        other = RewardPulses(n_pulses=2, pulse_ms=100, inter_pulse_ms=50)
        totals = self.totals(tmp_path, 200, other)
        assert totals["unit"] == "pulses" and totals["volume_ul"] is None
        assert totals["pulses"] == 2

    def test_a_continuous_train_is_not_priced_by_separated_pulses(self, tmp_path):
        continuous = RewardPulses(n_pulses=3, pulse_ms=100, inter_pulse_ms=0)
        assert self.totals(tmp_path, 200, continuous)["volume_ul"] is None

    def test_a_single_pulse_has_no_spacing(self, tmp_path):
        single = RewardPulses(n_pulses=1, pulse_ms=100, inter_pulse_ms=0)
        assert self.totals(tmp_path, 200, single)["volume_ul"] == 50.0
        # ... but is not what a continuous measurement measured.
        (tmp_path / "c").mkdir()
        assert self.totals(tmp_path / "c", 0, single)["volume_ul"] is None

    def continuous_totals(self, tmp_path, n_pulses):
        import json

        from alhazen.live_monitor.juice import JuiceLedger, juice_totals, ul_by_width

        _, cal = calibration(tmp_path, 0, pulses_per_train=4, pulse_ms=20, ul_per_pulse=10.0)
        ul = ul_by_width(cal, line=HW.line, voltage=HW.voltage, identity=HW.calibration_identity())
        pulses = RewardPulses(n_pulses=n_pulses, pulse_ms=20, inter_pulse_ms=0)
        events = [
            {
                "event": "REWARD",
                "trial_index": 1,
                "payload_json": json.dumps({"pulses": pulses.model_dump(mode="json")}),
            }
        ]
        ledger = JuiceLedger(ul)
        ledger.update(events)
        totals = juice_totals(events, ul)
        assert ledger.payload()["unit"] == totals["unit"]
        return totals

    def test_the_weighed_continuous_opening_is_priced(self, tmp_path):
        totals = self.continuous_totals(tmp_path, 4)
        assert totals["volume_ul"] == 40.0 and totals["calibration_spacing_not_recorded"] == []

    @pytest.mark.parametrize("n_pulses", [1, 2, 3, 8])
    def test_another_continuous_opening_is_not_priced(self, tmp_path, n_pulses):
        totals = self.continuous_totals(tmp_path, n_pulses)
        assert totals["unit"] == "pulses" and totals["volume_ul"] is None
        assert totals["pulses"] == n_pulses

    def test_an_unrecorded_spacing_is_priced_and_named(self, tmp_path):
        totals = self.totals(tmp_path, None, RewardPulses(n_pulses=2, pulse_ms=100))
        assert totals["volume_ul"] == 100.0
        assert totals["calibration_spacing_not_recorded"] == [100]
        # ... and a continuous train is still not priced by it.
        (tmp_path / "c").mkdir()
        continuous = RewardPulses(n_pulses=3, pulse_ms=100, inter_pulse_ms=0)
        assert self.totals(tmp_path / "c", None, continuous)["volume_ul"] is None

    def test_a_measured_spacing_is_not_named(self, tmp_path):
        totals = self.totals(tmp_path, 200, RewardPulses(n_pulses=2, pulse_ms=100))
        assert totals["calibration_spacing_not_recorded"] == []

    def test_a_plain_mapping_prices_by_width_as_before(self):
        import json

        from alhazen.live_monitor.juice import juice_totals

        pulses = RewardPulses(n_pulses=2, pulse_ms=100, inter_pulse_ms=7)
        events = [
            {
                "event": "REWARD",
                "trial_index": 1,
                "payload_json": json.dumps({"pulses": pulses.model_dump(mode="json")}),
            }
        ]
        assert juice_totals(events, {100: 50.0})["volume_ul"] == 100.0


# ----------------------------------------------------------------------
# Human safety also reads the tracker's species
# ----------------------------------------------------------------------


class TestTheTrackersSpeciesClosesTheRewardLine:
    def test_the_rule(self):
        from alhazen.task.subject_kind import opens_reward_line

        undeclared, human, monkey = {}, {"subject_kind": "human"}, {"subject_kind": "monkey"}
        assert opens_reward_line(undeclared) is True
        assert opens_reward_line(undeclared, "human") is False
        assert opens_reward_line(undeclared, "nhp") is True
        assert opens_reward_line(undeclared, None) is True
        # A declared kind is never overridden by the tracker.
        assert opens_reward_line(monkey, "human") is True
        assert opens_reward_line(human, "nhp") is False
        assert opens_reward_line(human, None) is False

    def build(self, tmp_path, species, *, device=None, mid_trial=False, tracker=True):
        from alhazen import Duration, Model, Task, TrialPlan
        from alhazen import outcomes as declare_outcomes
        from alhazen.core.events import EventSchema
        from alhazen.paradigms.base import Condition, SimpleSequence
        from alhazen.session.builder import build_session

        class Params(Model):
            n_trials: int = 1

        class Undeclared(Task):
            name = "undeclared-kind"
            events = EventSchema(())
            outcomes = declare_outcomes(DONE=dict(completed=True, success=True))
            params_model = Params
            mid_trial_reward = mid_trial
            reward = RewardPolicy(by_outcome={"DONE": PAY})

            def make_source(self, params, rng):
                return SimpleSequence([Condition({})], n_repeats=1, rng=rng)

            def build_trial(self, setup):
                return TrialPlan(phases=[RunForFrames(2, self.outcomes["DONE"])])

        eyetracker = EyeTrackerConfig(backend="viewpixx", species=species) if tracker else None
        return build_session(
            rig=RigConfig(
                monitor=MONITOR,
                display=DisplayConfig(backend="simulated"),
                devices=DevicesConfig(
                    eyetracker=eyetracker, reward=RewardHwConfig(backend="simulated")
                ),
                data_root=tmp_path,
            ),
            subject="t01",
            session=1,
            run=1,
            task=Undeclared(Params()),
            seed=1,
            iti=Duration(ms=0),
            simulated_frame_period_s=0.0,
            date_yyyymmdd="20260826",
            reward=device,
        )

    def rewards(self, tmp_path):
        import csv

        (events_path,) = tmp_path.rglob("*_events.csv")
        with events_path.open() as f:
            return [row["event"] for row in csv.DictReader(f) if "REWARD" in row["event"]]

    def made(self, monkeypatch):
        from alhazen.devices.reward import SimulatedReward
        from alhazen.session import builder

        made: list[SimulatedReward] = []

        def make(cfg):
            made.append(SimulatedReward())
            return made[-1]

        monkeypatch.setattr(builder, "make_reward", make)
        # The rig's tracker is a stand-in, not a device.
        from alhazen.devices.eyetracker.scripted import ScriptedTracker

        monkeypatch.setattr(
            builder,
            "make_tracker",
            lambda cfg, display, screen, clock, **kwargs: ScriptedTracker([], clock),
        )
        return made

    def test_an_undeclared_session_on_a_human_tracker_opens_no_dispenser(
        self, tmp_path, monkeypatch, caplog
    ):
        made = self.made(monkeypatch)
        session = self.build(tmp_path, "human")
        session.run()
        assert made == [] and self.rewards(tmp_path) == []
        assert "the reward line is not opened" in caplog.text

    def test_a_dispenser_handed_in_is_not_used_either(self, tmp_path, monkeypatch, caplog):
        made = self.made(monkeypatch)
        device = ScriptedReward()
        self.build(tmp_path, "human", device=device).run()
        assert made == [] and device.attempts == [] and self.rewards(tmp_path) == []
        assert "the dispenser handed in is not used" in caplog.text

    @pytest.mark.parametrize("species", ["nhp", None])
    def test_any_other_species_setting_pays_as_before(self, tmp_path, monkeypatch, species):
        made = self.made(monkeypatch)
        self.build(tmp_path, species).run()
        assert len(made) == 1 and made[0].deliveries == [PAY]
        assert self.rewards(tmp_path) == ["REWARD"]

    def test_a_rig_with_no_tracker_pays_as_before(self, tmp_path, monkeypatch):
        made = self.made(monkeypatch)
        self.build(tmp_path, None, tracker=False).run()
        assert len(made) == 1 and made[0].deliveries == [PAY]

    def test_a_mid_trial_reward_task_is_refused_at_build(self, tmp_path, monkeypatch):
        made = self.made(monkeypatch)
        with pytest.raises(ConfigError, match="species: human.*reward line is not opened"):
            self.build(tmp_path, "human", mid_trial=True)
        assert made == []

    def test_session_json_says_the_line_was_closed(self, tmp_path, monkeypatch):
        import json

        self.made(monkeypatch)
        self.build(tmp_path, "human").run()
        (card,) = tmp_path.rglob("session.json")
        assert json.loads(card.read_text(encoding="utf-8"))["reward"]["line_open"] is False


class TestAContinuousVolumeIsNotRescaled:
    """A zero-gap volume is the one opening that was weighed; a reward scale
    that changes its pulse count would deliver another, under its name."""

    def build(self, tmp_path, scale):
        from alhazen import Duration, Model, Task, TrialPlan
        from alhazen import outcomes as declare_outcomes
        from alhazen.core.events import EventSchema
        from alhazen.paradigms.base import Condition, SimpleSequence
        from alhazen.session.builder import build_session

        rig_path, _ = calibration(tmp_path, 0, pulses_per_train=4, pulse_ms=20, ul_per_pulse=10.0)
        opening = RewardPulses(pulse_ms=20, inter_pulse_ms=0, volume_ul=40.0)

        class Params(Model):
            n_trials: int = 1

        class Continuous(Task):
            name = "continuous"
            events = EventSchema(())
            outcomes = declare_outcomes(DONE=dict(completed=True, success=True))
            params_model = Params
            reward = RewardPolicy(by_outcome={"DONE": opening}, scale=scale)

            def make_source(self, params, rng):
                return SimpleSequence([Condition({})], n_repeats=1, rng=rng)

            def build_trial(self, setup):
                return TrialPlan(phases=[RunForFrames(2, self.outcomes["DONE"])])

        device = ScriptedReward()
        session = build_session(
            rig=RigConfig(
                monitor=MONITOR,
                display=DisplayConfig(backend="simulated"),
                devices=DevicesConfig(reward=HW),
                data_root=tmp_path / "data",
            ),
            subject="t01",
            session=1,
            run=1,
            task=Continuous(Params()),
            seed=1,
            iti=Duration(ms=0),
            simulated_frame_period_s=0.0,
            date_yyyymmdd="20260826",
            reward=device,
            sources={"rig": str(rig_path)},
        )
        return session, device

    def test_unscaled_it_delivers_the_weighed_opening(self, tmp_path):
        session, device = self.build(tmp_path, 1.0)
        session.run()
        (delivered,) = device.deliveries
        assert (delivered.n_pulses, delivered.pulse_ms, delivered.inter_pulse_ms) == (4, 20, 0)

    @pytest.mark.parametrize("scale", [0.5, 2.0])
    def test_a_scale_that_changes_the_opening_is_refused(self, tmp_path, scale):
        with pytest.raises(ConfigError, match="another opening, which was not measured"):
            self.build(tmp_path, scale)


class _Telemetry(ScriptedReward):
    """A dispenser whose deliver() succeeds (or fails as scripted) and whose
    ``last_timing`` is whatever the test hands it."""

    def __init__(self, reported=None, *, error=None):
        super().__init__()
        self.reported = reported
        self.error = error

    @property
    def last_timing(self):
        if isinstance(self.reported, BaseException):
            raise self.reported
        return self.reported

    def deliver(self, pulses):
        super().deliver(pulses)
        if self.error is not None:
            raise self.error


class _RaisingMapping(dict):
    def get(self, key, default=None):
        raise RuntimeError("driver handle closed")


def _bounded_deliver(reward, pulses=None, timeout_s=5.0):
    """deliver() on another thread, so a worker that died fails the test
    instead of hanging it. Returns the error deliver raised, or None."""
    import threading

    box = {}

    def call():
        try:
            reward.deliver(pulses or PAY)
        except BaseException as e:
            box["error"] = e

    thread = threading.Thread(target=call, daemon=True)
    thread.start()
    thread.join(timeout_s)
    assert not thread.is_alive(), "deliver() never returned: the reward worker is stuck"
    return box.get("error")


def _bounded_idle(reward, timeout_s=5.0):
    import threading

    thread = threading.Thread(target=reward.wait_idle, daemon=True)
    thread.start()
    thread.join(timeout_s)
    assert not thread.is_alive(), "wait_idle() never returned: the reward worker is stuck"


BAD_TELEMETRY = [
    pytest.param({"start_not_before": 0.0}, id="missing-start-not-after"),
    pytest.param({"start_not_after": 1.0}, id="missing-start-not-before"),
    pytest.param({"start_not_before": "0", "start_not_after": 1.0}, id="text"),
    pytest.param({"start_not_before": None, "start_not_after": 1.0}, id="none"),
    pytest.param({"start_not_before": True, "start_not_after": 1.0}, id="bool"),
    pytest.param({"start_not_before": float("nan"), "start_not_after": 1.0}, id="nan"),
    pytest.param({"start_not_before": 0.0, "start_not_after": float("inf")}, id="inf"),
    pytest.param({"start_not_before": 2.0, "start_not_after": 1.0}, id="out-of-order"),
    pytest.param([0.0, 1.0], id="not-a-mapping"),
    pytest.param("soon", id="text-not-a-mapping"),
    pytest.param(KeyError("start_not_after"), id="property-raises"),
    pytest.param(_RaisingMapping(start_not_before=0.0, start_not_after=1.0), id="mapping-raises"),
]

BAD_END = [
    pytest.param({"end_seen_by": 5.0}, id="no-train-length"),
    pytest.param({"train_s": 0.1}, id="no-end-read"),
    pytest.param({"train_s": -0.1, "end_seen_by": 5.0}, id="negative-length"),
    pytest.param({"train_s": float("nan"), "end_seen_by": 5.0}, id="nan-length"),
    pytest.param({"train_s": 0.1, "end_seen_by": "5"}, id="text-end"),
    pytest.param({"train_s": 0.1, "end_seen_by": 1.5}, id="end-before-start"),
    pytest.param({"train_s": 9.0, "end_seen_by": 5.0}, id="end-before-train-could-end"),
]


class TestTelemetryIsOptional:
    """A dispenser's own timing is read, never relied on: unusable timing
    is unknown timing, and the delivery's result is what deliver() did."""

    @pytest.mark.parametrize("reported", BAD_TELEMETRY)
    def test_bad_timing_is_unknown_and_the_delivery_stands(self, reported):
        device = _Telemetry(reported)
        reward = QueuedReward(device)
        try:
            assert _bounded_deliver(reward) is None
            timing = reward.last_record.timing
            assert timing["hardware_start"] is None and timing["hardware_end"] is None
            assert timing["dispatched"] is not None and timing["returned"] is not None
            note = timing["hardware_timing_note"]
            assert note and len(note) <= 200
            assert device.deliveries == [PAY]  # once: nothing is sent again
            assert not reward.latched
        finally:
            reward.close()

    @pytest.mark.parametrize("reported", BAD_TELEMETRY)
    def test_the_next_job_is_delivered_with_its_own_valid_timing(self, reported):
        import time

        device = _Telemetry(reported)
        reward = QueuedReward(device)
        try:
            assert _bounded_deliver(reward) is None
            first = reward.last_request_id
            now = time.monotonic()
            device.reported = {
                "start_not_before": now,
                "start_not_after": now + 0.001,
                "train_s": 0.02,
                "end_seen_by": now + 0.03,
            }
            assert _bounded_deliver(reward) is None
            timing = reward.last_record.timing
            assert reward.last_request_id != first
            assert timing["hardware_start"]["not_before"] <= timing["hardware_start"]["not_after"]
            assert timing["hardware_end"]["not_before"] <= timing["hardware_end"]["not_after"]
            assert timing["hardware_timing_note"] is None
            assert len(device.deliveries) == 2
        finally:
            reward.close()

    @pytest.mark.parametrize("end", BAD_END)
    def test_a_bad_end_keeps_a_good_start_and_claims_no_end(self, end):
        reward = QueuedReward(_Telemetry({"start_not_before": 1.0, "start_not_after": 2.0, **end}))
        try:
            assert _bounded_deliver(reward) is None
            timing = reward.last_record.timing
            assert timing["hardware_start"]["source"] == TIMING_OUTPUT_COMMAND
            assert timing["hardware_end"] is None
            assert timing["hardware_timing_note"]
        finally:
            reward.close()

    def test_a_long_message_is_cut_short(self):
        reward = QueuedReward(_Telemetry(RuntimeError("x" * 5000)))
        try:
            assert _bounded_deliver(reward) is None
            assert len(reward.last_record.timing["hardware_timing_note"]) <= 200
        finally:
            reward.close()

    def test_a_mid_trial_request_is_still_reported(self):
        device = _Telemetry({"start_not_before": 0.0})
        reward = QueuedReward(device)
        try:
            reward.submit(RewardRequest(PAY, "drop", frame=0))
            _bounded_idle(reward)
            (done,) = reward.completed()
            assert done.error is None and done.cancelled_by is None and not done.uncertain
            assert done.timing["hardware_start"] is None and done.timing["hardware_timing_note"]
            assert device.deliveries == [PAY]
        finally:
            reward.close()

    @pytest.mark.parametrize("reported", BAD_TELEMETRY)
    def test_bad_timing_cannot_suppress_the_latch_of_an_uncertain_delivery(self, reported):
        device = _Telemetry(reported, error=RewardUncertainError("line state unknown"))
        reward = QueuedReward(device)
        try:
            error = _bounded_deliver(reward)
            assert isinstance(error, RewardUncertainError)
            assert reward.latched and "line state unknown" in reward.fault
            timing = reward.last_record.timing
            assert timing["hardware_start"] is None and timing["hardware_end"] is None
            assert isinstance(_bounded_deliver(reward), RewardLatchedError)
            assert device.deliveries == [PAY]  # the refused one never reached it
        finally:
            reward.close()

    def test_an_uncertain_mid_trial_drop_with_bad_timing_latches_and_cancels_the_rest(self):
        import threading

        gate = threading.Event()

        class Held(_Telemetry):
            def deliver(self, pulses):
                gate.wait(5.0)
                super().deliver(pulses)

        device = Held(KeyError("start_not_after"), error=RewardUncertainError("unknown"))
        reward = QueuedReward(device)
        try:
            reward.submit(RewardRequest(PAY, "first", frame=0))
            reward.submit(RewardRequest(PAY, "second", frame=1))
            gate.set()
            _bounded_idle(reward)
            first, second = reward.completed()
            assert first.uncertain and first.timing["hardware_start"] is None
            assert second.cancelled_by == CANCELLED_BY_LINE_FAULT
            assert reward.latched and device.deliveries == [PAY]
        finally:
            reward.close()

    def test_an_ordinary_failure_with_bad_timing_stays_an_ordinary_failure(self):
        reward = QueuedReward(_Telemetry({"start_not_before": 0.0}, error=RewardError("refused")))
        try:
            assert type(_bounded_deliver(reward)) is RewardError
            assert not reward.latched
        finally:
            reward.close()
