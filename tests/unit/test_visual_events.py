"""Task 5.1: visual events on the neural clock.

Synthetic throughout: FakeLibdpx for the DATAPixx3, the engine harness's
fake display and clock, and arrays for recordings. No device is opened.
"""

from __future__ import annotations

import threading

import numpy as np
import pytest

from alhazen.analysis.photodiode import pair_edges
from alhazen.config.models import (
    PhotodiodeConfig,
    SyncHwConfig,
    VisualTriggerConfig,
)
from alhazen.core.commands import Command
from alhazen.core.events import Event
from alhazen.devices.eyetracker.messages import TrackerMessageSubscriber, split_tag
from alhazen.devices.reward import QueuedReward, SimulatedReward
from alhazen.devices.sync import DatapixxSync, SimulatedSync
from alhazen.devices.visual_trigger import VisualTrigger
from alhazen.errors import ConfigError
from alhazen.stimuli.photodiode import PhotodiodePatch
from alhazen.testing import ScriptedCommands
from fake_sdk import install_fake_libdpx
from support import COMPLETED, FRAME_S, SCREEN, EngineHarness, RunForFrames

TRIGGER = VisualTriggerConfig(event_bits={"FIX_ON": 0, "STIM_ON": 1}, trial_bits=[4, 5, 6])


class Queues(RunForFrames):
    """A phase shown for ``n_frames`` flips that queues ``names`` on its first."""

    def __init__(self, names, n_frames=2):
        super().__init__(n_frames - 1, COMPLETED)
        self._names = names

    def on_enter(self, ctx):
        for name in self._names:
            ctx.emit_on_flip(name)


class EmitsOffFlip(RunForFrames):
    """Two frames; on the second, emits ``name`` straight onto the bus, with
    no flip of its own (what emit_on_flip exists to prevent)."""

    def __init__(self, bus, name):
        super().__init__(2, COMPLETED)
        self._bus, self._event = bus, name

    def on_frame(self, ctx):
        if len(self.frames_seen) == 1:
            self._bus.emit(
                Event(name=self._event, t=ctx.clock.now(), trial_index=ctx.trial_index, payload={})
            )
        return super().on_frame(ctx)


class QueuesOnEnter(RunForFrames):
    """Queues ``name`` (and asks for a reward) as it is entered. With a
    SKIP_TRIAL waiting, the trial ends before any frame is flipped, so
    nothing follows but the blank."""

    def __init__(self, name, reward=None):
        super().__init__(1, COMPLETED)
        self._event, self._reward = name, reward

    def on_enter(self, ctx):
        ctx.emit_on_flip(self._event)
        if self._reward is not None:
            ctx.request_reward(self._reward, "test")


def skip_at_once():
    return ScriptedCommands([[Command.SKIP_TRIAL]])


def trigger_harness(cfg=TRIGGER, **kwargs):
    sync = SimulatedSync({})
    harness = EngineHarness()
    trigger = VisualTrigger(
        sync, cfg, harness.clock, frame_period_s=FRAME_S, emit=lambda e: harness.bus.emit(e)
    )
    harness = EngineHarness(flip_markers=[trigger], clock=harness.clock, **kwargs)
    harness.bus.subscribe(trigger.on_event)
    return harness, sync, trigger


class TestTheWord:
    def test_two_events_of_one_flip_are_one_word_with_the_trial_in_it(self):
        word = TRIGGER.word(["FIX_ON", "STIM_ON"], trial_index=5)
        assert word == 0b101_0011
        assert TRIGGER.decode(word) == (["FIX_ON", "STIM_ON"], 5)

    def test_the_trial_index_wraps_at_the_bits_given(self):
        assert TRIGGER.decode(TRIGGER.word(["FIX_ON"], trial_index=11))[1] == 11 % 8

    def test_a_flip_with_no_mapped_event_has_no_word(self):
        assert TRIGGER.word(["OTHER"], trial_index=3) == 0

    @pytest.mark.parametrize(
        "kwargs, match",
        [
            ({"event_bits": {}}, "names no event"),
            ({"event_bits": {"A": 24}}, "DOUT 0-23"),
            ({"event_bits": {"A": 1}, "trial_bits": [1]}, "more than once"),
        ],
    )
    def test_bad_bits_are_refused(self, kwargs, match):
        with pytest.raises(ValueError, match=match):
            VisualTriggerConfig(**kwargs)

    def test_a_board_that_cannot_latch_on_the_video_sync_is_refused(self):
        with pytest.raises(ValueError, match="latched"):
            SyncHwConfig(backend="nidaq", visual_trigger=TRIGGER)

    def test_an_event_cannot_be_both_pulsed_and_in_the_word(self):
        with pytest.raises(ValueError, match="one event, one mark"):
            SyncHwConfig(backend="simulated", event_lines={"FIX_ON": "x"}, visual_trigger=TRIGGER)

    def test_a_rig_without_one_is_as_before(self):
        assert SyncHwConfig(backend="simulated").visual_trigger is None


class TestTheEngineWritesTheWordBeforeTheFlip:
    def test_the_word_is_scheduled_before_its_flip_and_cleared_on_the_next(self):
        harness, sync, _ = trigger_harness()
        order = []
        flip = harness.display.flip
        harness.display.flip = lambda: (order.append("flip"), flip())[1]
        schedule = sync.schedule_word
        sync.schedule_word = lambda word: (order.append(word), schedule(word))[1]
        harness.engine.run_trial(harness.ctx(trial_index=3), [Queues(["FIX_ON", "STIM_ON"])])
        word = TRIGGER.word(["FIX_ON", "STIM_ON"], 3)
        # One word for both events, before the first flip; cleared before the
        # second; nothing more written for the flips that carry nothing.
        assert order == [word, "flip", 0, "flip", "flip"]

    def test_the_record_names_the_word_and_calls_its_time_software(self):
        harness, _, _ = trigger_harness()
        harness.engine.run_trial(harness.ctx(trial_index=3), [Queues(["FIX_ON", "STIM_ON"])])
        events = harness.collector.events
        names = [e.name for e in events]
        row = events[names.index("VISUAL_TRIGGER")]
        assert names.index("VISUAL_TRIGGER") < names.index("FIX_ON")
        assert row.t == events[names.index("FIX_ON")].t == events[names.index("STIM_ON")].t
        assert row.payload["word"] == TRIGGER.word(["FIX_ON", "STIM_ON"], 3)
        assert row.payload["events"] == ["FIX_ON", "STIM_ON"]
        assert row.payload["trial_mod"] == 3
        assert row.payload["latch"] == "video_sync"
        assert row.payload["onset"].startswith("software")
        assert "suspect" not in row.payload

    def test_a_write_more_than_a_frame_before_the_flip_returned_is_flagged(self):
        harness, sync, _ = trigger_harness()
        schedule = sync.schedule_word

        def slow(word):
            schedule(word)
            harness.clock.advance(2 * FRAME_S)

        sync.schedule_word = slow
        harness.engine.run_trial(harness.ctx(), [Queues(["STIM_ON"])])
        row = next(e for e in harness.collector.events if e.name == "VISUAL_TRIGGER")
        assert row.payload["suspect"] is True
        assert row.payload["lead_ms"] > 2 * FRAME_S * 1000

    def test_a_mapped_event_emitted_off_a_flip_is_recorded_and_the_trial_goes_on(self, caplog):
        harness, sync, trigger = trigger_harness()
        ctx = harness.ctx()
        with caplog.at_level("WARNING"):
            result = harness.engine.run_trial(ctx, [EmitsOffFlip(harness.bus, "STIM_ON")])
        assert result.outcome is COMPLETED
        names = [e.name for e in harness.collector.events]
        assert "TRIAL_END" in names and "VISUAL_TRIGGER" not in names
        (missing,) = [e for e in harness.collector.events if e.name == "VISUAL_TRIGGER_MISSING"]
        assert missing.payload == {
            "event": "STIM_ON",
            "trial": ctx.trial_index,
            "why": "emitted with no flip of its own, so no word carried it",
        }
        assert missing.trial_index == ctx.trial_index
        assert sync.words == []
        assert trigger.summary() == {"words": 0, "missing": 1}
        assert "no valid mark for STIM_ON" in caplog.text

    def test_a_word_whose_event_never_came_is_recorded_not_raised(self):
        harness, _, trigger = trigger_harness()
        from alhazen.core.engine import UpcomingFlip

        trigger.before_flip(UpcomingFlip(trial_index=3, events=("STIM_ON",)))
        list(trigger.after_flip(0.0))
        trigger.flip_done()  # the event was announced and never emitted
        (missing,) = [e for e in harness.collector.events if e.name == "VISUAL_TRIGGER_MISSING"]
        assert missing.payload["event"] == "STIM_ON" and missing.payload["trial"] == 3
        assert "was not emitted" in missing.payload["why"]
        assert trigger.summary() == {"words": 1, "missing": 1}

    def test_what_is_still_queued_at_the_trials_blank_is_neither_marked_nor_missing(self):
        # Queued, and then the trial is skipped before its flip: the engine
        # never emits it (as before), so the blank raises no word for it.
        harness, sync, trigger = trigger_harness(commands=skip_at_once())
        harness.engine.run_trial(harness.ctx(), [QueuesOnEnter("STIM_ON")])
        names = [e.name for e in harness.collector.events]
        assert "STIM_ON" not in names
        assert "VISUAL_TRIGGER" not in names and "VISUAL_TRIGGER_MISSING" not in names
        assert sync.words == []
        assert trigger.summary() == {"words": 0, "missing": 0}

    def test_a_blank_flip_is_never_told_of_events_or_rewards(self):
        from alhazen.config.models import RewardPulses

        seen = []

        class Spy:
            def before_flip(self, flip):
                seen.append(flip)

            def after_flip(self, t):
                return ()

            def flip_done(self):
                pass

        wrapper = QueuedReward(SimulatedReward())
        harness = EngineHarness(
            flip_markers=[Spy()], commands=skip_at_once(), reward_requests=wrapper
        )
        ctx = harness.ctx()
        reward = RewardPulses(n_pulses=1, pulse_ms=10)
        harness.engine.run_trial(ctx, [QueuesOnEnter("STIM_ON", reward=reward)])
        # Both were still queued when the blank came, and it carried neither.
        assert ctx.pending_flip_events and ctx.pending_reward_requests
        assert [flip.blank for flip in seen] == [True]
        assert seen[0].events == ()
        harness.engine.settle_rewards(ctx)
        wrapper.close()
        assert "REWARD" not in [e.name for e in harness.collector.events]

    def test_without_a_trigger_the_engine_emits_what_it_did(self):
        harness = EngineHarness()
        harness.engine.run_trial(harness.ctx(), [Queues(["FIX_ON"])])
        assert "VISUAL_TRIGGER" not in [e.name for e in harness.collector.events]


class TestTheDatapixxLatchesOnTheVideoSync:
    @pytest.fixture
    def lib(self, monkeypatch):
        return install_fake_libdpx(monkeypatch)

    def test_the_word_goes_out_with_the_after_video_sync_write(self, lib):
        sync = DatapixxSync(SyncHwConfig(backend="datapixx", visual_trigger=TRIGGER))
        try:
            updates = lib.cache_updates
            sync.schedule_word(0b101_0011)
            assert lib.video_sync_writes == [0b101_0011]
            assert lib.dout_writes[-1] == (0b101_0011, TRIGGER.mask())
            # Not the immediate write: that would raise the lines now.
            assert lib.cache_updates == updates
        finally:
            sync.close()

    def test_a_pulse_never_touches_the_words_bits(self, lib):
        cfg = SyncHwConfig(
            backend="datapixx",
            event_lines={"TRIAL_START": "DATAPIXX3/dout10"},
            visual_trigger=TRIGGER,
        )
        sync = DatapixxSync(cfg)
        try:
            sync.schedule_word(0b11)
            sync.pulse("DATAPIXX3/dout10")
            assert all(mask == 1 << 10 for _, mask in lib.dout_writes[-2:])
            assert lib.dout_register & TRIGGER.mask() == 0b11
        finally:
            sync.close()

    def test_a_shared_line_is_refused_in_the_config(self):
        with pytest.raises(ValueError, match="one line cannot carry both"):
            SyncHwConfig(
                backend="datapixx",
                event_lines={"TRIAL_START": "DATAPIXX3/dout1"},
                visual_trigger=TRIGGER,
            )


class TestThePhotodiodePatch:
    def patch(self, harness_display, events):
        return PhotodiodePatch(harness_display, SCREEN, events=events)

    def test_it_is_black_on_the_blank_flip_that_ends_the_trial(self):
        probe = EngineHarness()
        patch = self.patch(probe.display, ["STIM_ON"])
        harness = EngineHarness(flip_markers=[patch], clock=probe.clock)
        harness.engine.run_trial(harness.ctx(), [Queues(["STIM_ON"], n_frames=2)])
        # Two drawn frames and the blank: drawn, and black, on all three.
        assert patch.states == [True, False, False]

    def test_trial_start_flashes_the_first_flip_and_the_record_says_so(self):
        probe = EngineHarness()
        patch = self.patch(probe.display, ["TRIAL_START"])
        harness = EngineHarness(flip_markers=[patch], clock=probe.clock)
        harness.engine.run_trial(harness.ctx(), [Queues([], n_frames=2)])
        assert patch.states == [True, False, False]
        events = harness.collector.events
        flash = next(e for e in events if e.name == "PHOTODIODE_FLASH")
        start = next(e for e in events if e.name == "TRIAL_START")
        assert flash.payload["events"] == ["TRIAL_START"]
        assert "first flip after" in flash.payload["marks"]
        assert flash.t > start.t  # the flash is the flip's time, not the event's

    def test_an_event_on_its_own_flip_needs_no_flash_row(self):
        probe = EngineHarness()
        patch = self.patch(probe.display, ["STIM_ON"])
        harness = EngineHarness(flip_markers=[patch], clock=probe.clock)
        harness.engine.run_trial(harness.ctx(), [Queues(["STIM_ON"])])
        assert "PHOTODIODE_FLASH" not in [e.name for e in harness.collector.events]

    def test_the_config_is_unchanged(self):
        assert PhotodiodeConfig().events == []


class Tracker:
    def __init__(self):
        self.sent = []
        self.threads = []

    def send_message(self, text):
        self.sent.append(text)
        self.threads.append(threading.current_thread().name)


class SafeTracker(Tracker):
    messages_thread_safe = True


class TestTrackerMessagesLeaveTheFrameLoop:
    def run(self, delivery, tracker=None):
        probe = EngineHarness()
        tracker = tracker or SafeTracker()
        messages = TrackerMessageSubscriber(tracker, clock=probe.clock, delivery=delivery)
        markers = [] if delivery == "inline" else [messages]
        harness = EngineHarness(flip_markers=markers, clock=probe.clock)
        order = []
        # Subscribed first, as the builder does; the recorder after it.
        harness.bus.subscribe(messages)
        harness.bus.subscribe(lambda e: order.append(e.name))
        send = tracker.send_message
        tracker.send_message = lambda text: (order.append(f"msg:{text.split(' ')[0]}"), send(text))
        harness.engine.run_trial(harness.ctx(), [Queues(["FIX_ON", "STIM_ON"])])
        messages.close()
        return order, tracker

    def test_inline_is_the_default_and_sends_ahead_of_the_next_event(self):
        order, _ = self.run("inline")
        assert order.index("msg:fix_on") < order.index("STIM_ON")

    def test_after_frame_sends_once_the_flips_events_are_all_recorded(self):
        order, tracker = self.run("after_frame")
        assert order.index("STIM_ON") < order.index("msg:fix_on") < order.index("msg:stim_on")
        # Events outside a flip are still sent as they come.
        assert order.index("msg:trial_start") == order.index("TRIAL_START") - 1
        assert len(tracker.sent) == len([o for o in order if not o.startswith("msg:")])

    def test_the_offset_is_read_when_the_message_is_sent(self):
        probe = EngineHarness()
        tracker = Tracker()
        messages = TrackerMessageSubscriber(tracker, clock=probe.clock, delivery="after_frame")
        messages.before_flip(None)
        messages(Event(name="STIM_ON", t=probe.clock.now(), trial_index=2, payload={}))
        assert tracker.sent == []
        probe.clock.advance(0.004)
        messages.flip_done()
        text, tag = split_tag(tracker.sent[0])
        assert text == "stim_on" and tag.trial_index == 2
        assert tag.offset_ms == pytest.approx(4.0)

    def test_a_worker_thread_sends_in_order_off_the_main_thread(self):
        order, tracker = self.run("thread")
        sent = [text.split(" ")[0] for text in tracker.sent]
        assert sent.index("fix_on") < sent.index("stim_on")
        assert set(tracker.threads) == {"tracker-messages"}

    def test_a_tracker_that_does_not_say_it_is_thread_safe_is_refused(self):
        with pytest.raises(ConfigError, match="after_frame"):
            TrackerMessageSubscriber(Tracker(), delivery="thread")

    def test_a_failure_in_the_worker_is_raised_not_dropped(self):
        class Broken(SafeTracker):
            def send_message(self, text):
                raise OSError("link down")

        messages = TrackerMessageSubscriber(Broken(), delivery="thread")
        messages(Event(name="STIM_ON", t=0.0, trial_index=1, payload={}))
        with pytest.raises(RuntimeError, match="link down"):
            messages.close()


class TestPairingDiodeWithTtl:
    def test_a_diode_edge_before_its_ttl_is_a_negative_lag_not_a_miss(self):
        ttl = np.array([1.0, 2.0, 3.0])
        pairing = pair_edges(ttl, ttl - 0.002)
        assert pairing.lag_ms == pytest.approx((-2.0, -2.0, -2.0))
        assert pairing.unmatched_ttl == pairing.unmatched_diode == 0

    def test_one_diode_edge_serves_one_ttl(self):
        pairing = pair_edges(np.array([1.0, 1.010]), np.array([1.012]))
        assert pairing.lag_ms == pytest.approx((2.0,))
        assert pairing.unmatched_ttl == 1
        assert pairing.ambiguous == 1

    def test_an_edge_outside_the_bound_stays_unmatched(self):
        pairing = pair_edges(np.array([1.0]), np.array([1.2]), max_abs_ms=50)
        assert pairing.n_matched == 0
        assert pairing.to_dict()["median_ms"] is None


class TestTheRigCheckMeasuresPhotonTiming:
    """monitor.photon: flashes with the rig's trigger, and reports a lag only
    from a recording that holds both the diode and the trigger."""

    def rig(self, sync=None):
        from alhazen.config.models import DisplayConfig, MonitorConfig, RigConfig

        monitor = MonitorConfig(
            width_px=1920, height_px=1080, width_cm=52.0, distance_cm=57.0, refresh_rate_hz=60.0
        )
        devices = {"sync": sync} if sync is not None else {}
        return RigConfig(
            monitor=monitor,
            data_root="data",
            display=DisplayConfig(photodiode=PhotodiodeConfig()),
            devices=devices,
        )

    def flash(self, rig_cfg, sync):
        from alhazen.modes.measure_builtin import PHOTON_GAP_FRAMES, flash_patch

        probe = EngineHarness()
        patch = PhotodiodePatch(probe.display, SCREEN)
        order = []
        flip = probe.display.flip
        probe.display.flip = lambda: (order.append("flip"), flip())[1]
        if sync is not None:
            schedule, pulse = sync.schedule_word, sync.pulse
            sync.schedule_word = lambda word: (order.append(("word", word)), schedule(word))[1]
            sync.pulse = lambda line: (order.append(("pulse", line)), pulse(line))[1]
        result = flash_patch(rig_cfg, probe.display, sync, 5, patch=patch)
        assert patch.states == ([True] + [False] * PHOTON_GAP_FRAMES) * 5
        return result, order

    def test_the_flash_and_the_latched_word_share_a_flip(self):
        cfg = SyncHwConfig(backend="simulated", visual_trigger=TRIGGER)
        result, order = self.flash(self.rig(cfg), SimulatedSync({}))
        assert order[:4] == [("word", 0b11), "flip", ("word", 0), "flip"]
        assert result.ok is None and result.detail["measured"] is False
        assert "NOT measured" in result.summary

    def test_a_rig_with_pulsed_lines_says_its_trigger_is_software(self):
        cfg = SyncHwConfig(backend="simulated", event_lines={"STIM_ON": "Dev1/port0/line1"})
        result, order = self.flash(self.rig(cfg), SimulatedSync(cfg.event_lines))
        assert order[:2] == ["flip", ("pulse", "Dev1/port0/line1")]
        assert "software pulse" in result.summary and "after flip() returned" in result.summary

    def _job(self, tmp_path, inputs):
        from alhazen.modes.measure_jobs import Devices, installed_jobs, run_jobs

        rig_file = tmp_path / "rig-test.yaml"
        rig_file.write_text("monitor: {}\n", encoding="utf-8")
        return run_jobs(
            self.rig(),
            str(rig_file),
            [installed_jobs(lambda: [])["monitor.photon"]],
            devices=Devices({}),
            operator=None,
            inputs={f"monitor.photon.{k}": v for k, v in inputs.items()},
            output_dir=tmp_path / "out",
            echo=lambda _line: None,
        )

    def test_a_recording_gives_diode_minus_ttl_signed(self, tmp_path):
        from fixtures_neural import write_nidq

        times = [1.0 + 0.25 * i for i in range(20)]
        write_nidq(tmp_path / "run", {3: times}, analog_edges=[t + 0.006 for t in times])
        report = self._job(
            tmp_path, {"recording": str(tmp_path / "run"), "diode_channel": "0", "ttl_bit": "3"}
        )
        detail = report.records[0].detail
        assert detail["measured"] is True and detail["n_matched"] == 20
        assert detail["median_ms"] == pytest.approx(6.0, abs=0.1)
        assert detail["unmatched_ttl"] == detail["unmatched_diode"] == 0

    def test_a_recording_whose_edges_do_not_pair_is_not_a_measurement(self, tmp_path):
        from fixtures_neural import write_nidq

        write_nidq(tmp_path / "run", {3: [1.0, 2.0]}, analog_edges=[4.0, 5.0])
        report = self._job(
            tmp_path, {"recording": str(tmp_path / "run"), "diode_channel": "0", "ttl_bit": "3"}
        )
        assert report.records[0].detail["measured"] is False
        assert "not measured" in report.records[0].summary

    def test_the_channel_and_bit_are_never_guessed(self, tmp_path):
        report = self._job(tmp_path, {"recording": str(tmp_path)})
        assert "neither is guessed" in report.records[0].summary
