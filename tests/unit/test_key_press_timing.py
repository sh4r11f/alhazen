"""Key presses timed by the keyboard, not the frame (review D-07, A-13, D-09, D-26).

Every timestamp here is synthetic: a scripted keyboard hands over presses
with times on a clock of its own, and the tests check where they land on the
session clock, what is recorded when they cannot be placed there, and that
the frame-based figure stays beside the keyboard's.
"""

from __future__ import annotations

import json
import sys
import types

import pytest

from alhazen.config.models import DevicesConfig, ResponseConfig
from alhazen.core.commands import (
    DEFAULT_KEYMAP,
    Command,
    KeyboardCommands,
    MergedCommands,
    NullCommands,
)
from alhazen.core.events import RESERVED_EVENTS, Event, EventBus
from alhazen.core.trial import InputFrame, Outcome
from alhazen.devices.response import (
    TIMING_KEYBOARD,
    TIMING_UNAVAILABLE,
    TIMING_UNSYNCHRONIZED,
    ClockBridge,
    KeyPress,
    ResponseSample,
    SubjectKeyboard,
    TimestampedKeyboard,
    make_response,
)
from alhazen.session.builder import make_input_provider
from alhazen.session.feedback import TONE_ONSET_SOFTWARE, FeedbackSounder
from alhazen.session.recorder import DataRecorder
from alhazen.task.phases import AdjustmentLoop, ResponseWindow
from alhazen.testing import FakeClock, FakeStimulus, ScriptedInputs
from support import FRAME_S, SCREEN, EngineHarness

LEFT = Outcome("LEFT", completed=True)
RIGHT = Outcome("RIGHT", completed=True)
NO_RESPONSE = Outcome("NO_RESPONSE", completed=False)
NOTHING = InputFrame()

# The keyboard's clock runs this far ahead of the session clock: on Linux
# psychtoolbox's GetSecs is wall time, ~1.8e9 s from perf_counter's zero.
DEVICE_AHEAD_S = 1_796_046_477.25


class FakeDown:
    """One key-down as psychopy's keyboard reports it."""

    def __init__(self, name: str, t_down: float) -> None:
        self.name = name
        self.tDown = t_down


class ScriptedPtbKeyboard:
    """psychopy.hardware.keyboard.Keyboard, scripted: batches of key-downs."""

    def __init__(self, batches: list[list[FakeDown]]) -> None:
        self.batches = list(batches)
        self.calls: list[dict] = []

    def getKeys(self, keyList=None, waitRelease=True, clear=True):
        self.calls.append({"keyList": keyList, "waitRelease": waitRelease, "clear": clear})
        return self.batches.pop(0) if self.batches else []


def keyboard(clock, batches, **kwargs):
    kwargs.setdefault("device_now", lambda: clock.now() + DEVICE_AHEAD_S)
    kwargs.setdefault("drain", lambda: None)
    return TimestampedKeyboard(clock=clock, keyboard=ScriptedPtbKeyboard(batches), **kwargs)


def press(name: str, t: float | None, timing: str = TIMING_KEYBOARD) -> InputFrame:
    return InputFrame(keys=(name,), presses=(KeyPress(name=name, t=t, timing=timing),))


def run(phases, inputs, **harness_kwargs):
    harness = EngineHarness(
        input_provider=ScriptedInputs(inputs),
        declared_events=("RESPONSE_CUE", "RESPONSE"),
        **harness_kwargs,
    )
    ctx = harness.ctx(stimuli={"target": FakeStimulus("target")})
    return harness, harness.engine.run_trial(ctx, list(phases))


def window(**kwargs):
    defaults = dict(
        keys={"left": LEFT, "right": RIGHT}, timeout_s=10 * FRAME_S, on_timeout=NO_RESPONSE
    )
    return ResponseWindow(**{**defaults, **kwargs})


class TestClockConversion:
    def test_a_press_lands_on_the_session_clock_at_its_own_time(self):
        clock = FakeClock()
        clock.advance(12.0)
        device = keyboard(clock, [[FakeDown("left", 11.9873 + DEVICE_AHEAD_S)]])

        (p,) = device.poll().presses

        assert p.name == "left"
        assert p.timing == TIMING_KEYBOARD
        assert p.t == pytest.approx(11.9873, abs=1e-6)
        assert p.t != clock.now()  # the press's time, never the time it was read

    def test_keys_and_presses_agree_and_keep_their_order(self):
        clock = FakeClock()
        clock.advance(5.0)
        device = keyboard(
            clock,
            [[FakeDown("left", 4.990 + DEVICE_AHEAD_S), FakeDown("right", 4.995 + DEVICE_AHEAD_S)]],
        )

        sample = device.poll()

        assert sample.keys == ("left", "right")
        assert [p.t for p in sample.presses] == pytest.approx([4.990, 4.995], abs=1e-6)

    def test_key_downs_are_read_without_waiting_for_the_release(self):
        clock = FakeClock()
        device = keyboard(clock, [[]])

        device.poll()

        assert device._keyboard.calls == [{"keyList": None, "waitRelease": False, "clear": True}]

    def test_a_loose_clock_comparison_is_unsynchronized_not_measured(self):
        """The two clocks are compared by reading the keyboard's between two
        reads of the session's. When those two reads are far apart, where the
        keyboard's read fell between them is unknown by that much."""
        clock = FakeClock()
        clock.advance(3.0)

        def slow_device_now() -> float:
            clock.advance(0.004)  # the read took 4 ms
            return clock.now() + DEVICE_AHEAD_S

        device = keyboard(
            clock,
            [[FakeDown("left", 2.99 + DEVICE_AHEAD_S)]],
            device_now=slow_device_now,
            max_sync_uncertainty_s=0.0005,
        )

        (p,) = device.poll().presses

        assert p.timing == TIMING_UNSYNCHRONIZED
        assert p.t is None
        assert p.sync_uncertainty_s == pytest.approx(0.002, abs=1e-6)

    def test_a_press_from_the_future_is_unsynchronized(self):
        """A key cannot have gone down after it was read. A timestamp that
        says so is on a clock the comparison did not capture."""
        clock = FakeClock()
        clock.advance(3.0)
        device = keyboard(clock, [[FakeDown("left", 3.5 + DEVICE_AHEAD_S)]])

        (p,) = device.poll().presses

        assert (p.timing, p.t) == (TIMING_UNSYNCHRONIZED, None)

    @pytest.mark.parametrize("bad", [None, float("nan"), "soon"])
    def test_a_press_with_no_usable_timestamp_is_unsynchronized(self, bad):
        clock = FakeClock()
        device = keyboard(clock, [[FakeDown("left", bad)]])

        sample = device.poll()

        assert sample.keys == ("left",)
        assert (sample.presses[0].timing, sample.presses[0].t) == (TIMING_UNSYNCHRONIZED, None)

    def test_the_bridge_reports_offset_and_half_the_bracket(self):
        clock = FakeClock()
        clock.advance(10.0)

        def device_now() -> float:
            clock.advance(0.0002)
            return 99.0

        offset, uncertainty = ClockBridge(clock.now, device_now, reads=1).measure()

        assert uncertainty == pytest.approx(0.0001)
        assert offset == pytest.approx(10.0001 - 99.0)

    def test_the_window_queue_is_drained_so_stale_keys_do_not_reach_the_pause_menu(self):
        clock = FakeClock()
        drained: list[int] = []
        device = keyboard(clock, [[], []], drain=lambda: drained.append(1))

        device.poll()
        device.poll()

        assert drained == [1, 1]

    def test_a_key_press_cannot_claim_a_time_it_did_not_measure(self):
        with pytest.raises(ValueError, match="unavailable"):
            KeyPress(name="left", t=1.0, timing=TIMING_UNAVAILABLE)
        with pytest.raises(ValueError, match="keyboard"):
            KeyPress(name="left", t=None, timing=TIMING_KEYBOARD)

    def test_a_sample_refuses_presses_that_disagree_with_its_keys(self):
        with pytest.raises(ValueError, match="presses"):
            ResponseSample(keys=("left",), presses=(KeyPress("right"),))


class TestLegacyDevice:
    def test_the_window_queue_keyboard_reports_no_press_times(self):
        device = SubjectKeyboard(key_getter=lambda: ["left"], wheel_getter=lambda: 0.0)

        sample = device.poll()

        assert sample.keys == ("left",)
        assert sample.presses == (KeyPress(name="left", t=None, timing=TIMING_UNAVAILABLE),)

    def test_a_device_that_reports_only_keys_still_reaches_the_phase(self):
        class KeysOnly:
            def poll(self):
                return ResponseSample(keys=("right",))

        frame = make_input_provider(SCREEN, response=KeysOnly())()

        assert frame.keys == ("right",)
        assert frame.presses == ()

    def test_presses_ride_into_the_input_frame(self):
        clock = FakeClock()
        clock.advance(2.0)
        device = keyboard(clock, [[FakeDown("left", 1.99 + DEVICE_AHEAD_S)]])

        frame = make_input_provider(SCREEN, response=device)()

        assert frame.keys == ("left",)
        assert frame.presses[0].t == pytest.approx(1.99, abs=1e-6)


class TestReactionTime:
    def test_keyboard_rt_is_the_press_minus_the_cue_flip_with_the_frame_value_beside_it(self):
        # The cue's flip is at 1 frame; the key goes down 7.3 ms after it and
        # is read at the start of frame 3, a whole frame after the flip.
        pressed_at = FRAME_S + 0.0073
        _, result = run([window()], [NOTHING, NOTHING, press("left", pressed_at)])

        record = result.record
        assert record["rt_ms_keyboard"] == pytest.approx(7.3, abs=1e-6)
        assert record["rt_ms_frame"] == pytest.approx(FRAME_S * 1000, abs=1.0)
        assert record["rt_ms_timing"] == TIMING_KEYBOARD
        assert record["response_key_t"] == pytest.approx(pressed_at)
        assert record["response_key"] == "left"

    def test_rt_ms_stays_the_frame_value_by_default(self):
        _, result = run([window()], [NOTHING, NOTHING, press("left", FRAME_S + 0.0073)])

        assert result.record["rt_ms"] == result.record["rt_ms_frame"]

    def test_rt_ms_is_the_keyboard_value_when_the_task_asks_for_it(self):
        _, result = run(
            [window(rt_source="keyboard")], [NOTHING, NOTHING, press("left", FRAME_S + 0.0073)]
        )

        assert result.record["rt_ms"] == pytest.approx(7.3, abs=1e-6)
        assert result.record["rt_ms_frame"] == pytest.approx(FRAME_S * 1000, abs=1.0)

    @pytest.mark.parametrize("timing", [TIMING_UNAVAILABLE, TIMING_UNSYNCHRONIZED])
    def test_an_unmeasured_press_has_no_keyboard_rt_and_says_why(self, timing):
        _, result = run([window()], [NOTHING, NOTHING, press("left", None, timing)])

        record = result.record
        assert record["rt_ms_keyboard"] is None
        assert record["response_key_t"] is None
        assert record["rt_ms_timing"] == timing
        assert record["rt_ms"] == pytest.approx(FRAME_S * 1000, abs=1.0)

    def test_keyboard_rt_is_never_filled_in_from_the_frame(self):
        """A task that asked for the keyboard's figure gets none when there
        is none, never the frame's under the keyboard's name."""
        _, result = run(
            [window(rt_source="keyboard")],
            [NOTHING, NOTHING, press("left", None, TIMING_UNSYNCHRONIZED)],
        )

        assert result.record["rt_ms"] is None
        assert result.record["rt_ms_frame"] == pytest.approx(FRAME_S * 1000, abs=1.0)

    def test_a_device_with_no_presses_records_unavailable(self):
        """Old devices and scripted inputs give key names only."""
        _, result = run([window()], [NOTHING, NOTHING, InputFrame(keys=("right",))])

        record = result.record
        assert record["rt_ms"] == pytest.approx(FRAME_S * 1000, abs=1.0)
        assert record["rt_ms_frame"] == record["rt_ms"]
        assert record["rt_ms_keyboard"] is None
        assert record["rt_ms_timing"] == TIMING_UNAVAILABLE

    def test_the_scored_press_is_the_one_timed_not_an_unbound_one_before_it(self):
        frame = InputFrame(
            keys=("x", "right"),
            presses=(
                KeyPress("x", FRAME_S + 0.001, TIMING_KEYBOARD),
                KeyPress("right", FRAME_S + 0.009, TIMING_KEYBOARD),
            ),
        )
        _, result = run([window()], [NOTHING, NOTHING, frame])

        assert result.record["response_key"] == "right"
        assert result.record["rt_ms_keyboard"] == pytest.approx(9.0, abs=1e-6)

    def test_custom_record_keys_name_the_new_columns(self):
        _, result = run(
            [window(rt_record_key="choice_rt_ms", key_record_key="choice_key")],
            [NOTHING, NOTHING, press("left", FRAME_S + 0.004)],
        )

        assert result.record["choice_rt_ms_keyboard"] == pytest.approx(4.0, abs=1e-6)
        assert result.record["choice_rt_ms_timing"] == TIMING_KEYBOARD
        assert "choice_key_t" in result.record

    def test_an_unknown_rt_source_is_refused_when_built(self):
        with pytest.raises(ValueError, match="rt_source"):
            window(rt_source="photodiode")


class TestPressTimedBeforeTheReference:
    """Which presses count is decided by the frame they were read on, so a
    counted press can carry a time from before the cue's flip returned. The
    signed figure is recorded as measured and the row says so."""

    @pytest.mark.parametrize("rt_source", ["frame", "keyboard"])
    def test_a_press_timed_before_the_cue_flip_is_recorded_signed_and_flagged(self, rt_source):
        # Down 2 ms before the cue's flip (1 frame) returned, read after it.
        pressed_at = FRAME_S - 0.002
        _, result = run(
            [window(rt_source=rt_source)], [NOTHING, NOTHING, press("left", pressed_at)]
        )

        record = result.record
        assert result.outcome is LEFT  # it still counts, as before
        assert record["rt_ms_keyboard"] == pytest.approx(-2.0, abs=1e-6)
        assert record["rt_ms_before_onset"] is True
        assert record["rt_ms_timing"] == TIMING_KEYBOARD
        assert record["response_key_t"] == pytest.approx(pressed_at)
        assert record["rt_ms_frame"] == pytest.approx(FRAME_S * 1000, abs=1.0)
        if rt_source == "keyboard":
            assert record["rt_ms"] == pytest.approx(-2.0, abs=1e-6)
        else:
            assert record["rt_ms"] == record["rt_ms_frame"]

    def test_a_press_timed_after_the_cue_flip_is_not_flagged(self):
        _, result = run([window()], [NOTHING, NOTHING, press("left", FRAME_S + 0.0073)])

        assert result.record["rt_ms_before_onset"] is False

    def test_a_press_timed_exactly_at_the_reference_is_not_before_it(self):
        _, result = run([window()], [NOTHING, NOTHING, press("left", FRAME_S)])

        assert result.record["rt_ms_keyboard"] == pytest.approx(0.0, abs=1e-9)
        assert result.record["rt_ms_before_onset"] is False

    @pytest.mark.parametrize("timing", [TIMING_UNAVAILABLE, TIMING_UNSYNCHRONIZED])
    def test_an_untimed_press_is_neither(self, timing):
        _, result = run([window()], [NOTHING, NOTHING, press("left", None, timing)])

        assert result.record["rt_ms_before_onset"] is None

    def test_a_device_with_no_presses_is_neither(self):
        _, result = run([window()], [NOTHING, NOTHING, InputFrame(keys=("right",))])

        assert result.record["rt_ms_before_onset"] is None

    @pytest.mark.parametrize("rt_source", ["frame", "keyboard"])
    def test_without_an_onset_event_a_press_before_phase_entry_is_flagged(self, rt_source):
        """onset_event=None: keys count from the first frame and the
        reference is on_enter, so a key read on that frame can have gone
        down before the phase began."""
        phase = window(onset_event=None, rt_source=rt_source)
        entered_at = 0.0  # the harness enters the first phase at clock zero
        _, result = run([phase], [press("left", entered_at - 0.004)])

        record = result.record
        assert result.outcome is LEFT
        assert record["rt_ms_keyboard"] == pytest.approx(-4.0, abs=1e-6)
        assert record["rt_ms_before_onset"] is True
        assert record["rt_ms_frame"] >= 0.0
        assert record["rt_ms"] == (
            record["rt_ms_keyboard"] if rt_source == "keyboard" else record["rt_ms_frame"]
        )

    def test_without_an_onset_event_a_press_after_phase_entry_is_not_flagged(self):
        _, result = run([window(onset_event=None)], [NOTHING, press("left", 0.003)])

        assert result.record["rt_ms_keyboard"] == pytest.approx(3.0, abs=1e-6)
        assert result.record["rt_ms_before_onset"] is False

    def test_a_custom_rt_record_key_names_the_column(self):
        _, result = run(
            [window(rt_record_key="choice_rt_ms")],
            [NOTHING, NOTHING, press("left", FRAME_S - 0.001)],
        )

        assert result.record["choice_rt_ms_before_onset"] is True


class TestResponseKeysAreNotCommandKeys:
    def test_a_response_key_that_is_a_command_key_is_refused(self):
        commands = KeyboardCommands(key_getter=lambda names: [])
        harness = EngineHarness(commands=commands, declared_events=("RESPONSE_CUE", "RESPONSE"))
        phase = window(keys={"p": LEFT, "right": RIGHT})

        with pytest.raises(ValueError, match=r"'p'.*PAUSE"):
            harness.engine.run_trial(harness.ctx(), [phase])

    def test_the_bare_key_of_a_modifier_combination_is_refused_too(self):
        """ctrl+c reaches the keyboard as 'c'; the command poll takes it."""
        commands = KeyboardCommands(keymap={"ctrl+q": Command.QUIT}, key_getter=lambda names: [])
        harness = EngineHarness(commands=commands, declared_events=("RESPONSE_CUE", "RESPONSE"))

        with pytest.raises(ValueError, match="'q'"):
            harness.engine.run_trial(harness.ctx(), [window(keys={"q": LEFT})])

    def test_an_adjustment_commit_key_is_checked_as_well(self):
        commands = KeyboardCommands(key_getter=lambda names: [])
        harness = EngineHarness(commands=commands)
        phase = AdjustmentLoop(
            adjust=lambda ctx, d: None, value=lambda ctx: 0.0, commit_key="r", on_commit=LEFT
        )

        with pytest.raises(ValueError, match="'r'"):
            harness.engine.run_trial(harness.ctx(), [phase])

    def test_keys_outside_the_command_map_run(self):
        commands = KeyboardCommands(key_getter=lambda names: [])
        _, result = run(
            [window()], [NOTHING, NOTHING, InputFrame(keys=("left",))], commands=commands
        )

        assert result.outcome is LEFT

    def test_the_merged_source_reserves_what_the_keyboard_does(self):
        merged = MergedCommands(KeyboardCommands(key_getter=lambda names: []), lambda: None)

        assert set(merged.reserved_keys()) == {name.split("+")[-1] for name in DEFAULT_KEYMAP}
        assert merged.reserved_keys()["p"] is Command.PAUSE
        assert NullCommands().reserved_keys() == {}

    def test_with_nobody_at_the_command_keys_nothing_is_reserved(self):
        _, result = run(
            [window(keys={"p": LEFT})],
            [NOTHING, NOTHING, InputFrame(keys=("p",))],
            commands=NullCommands(),
        )

        assert result.outcome is LEFT


class TestSeparateDevice:
    def test_no_response_section_keeps_the_window_queue_keyboard(self):
        assert DevicesConfig().response is None

        device = make_response(None, clock=FakeClock(), window=None)

        assert isinstance(device, SubjectKeyboard)

    def test_the_ptb_backend_builds_a_timestamped_keyboard_on_the_named_device(self):
        opened: list[object] = []
        fake = ScriptedPtbKeyboard([])
        cfg = ResponseConfig(backend="ptb", device=3, max_sync_uncertainty_ms=0.25)

        device = make_response(
            cfg,
            clock=FakeClock(),
            window=None,
            open_keyboard=lambda dev: opened.append(dev) or fake,
        )

        assert isinstance(device, TimestampedKeyboard)
        assert opened == [3]
        assert device.max_sync_uncertainty_s == pytest.approx(0.00025)

    def _named(self, name, found, opened=None):
        return make_response(
            ResponseConfig(backend="ptb", device_name=name),
            clock=FakeClock(),
            window=None,
            open_keyboard=lambda dev: (
                (opened.append(dev) if opened is not None else None) or ScriptedPtbKeyboard([])
            ),
            list_keyboards=lambda: found,
        )

    def test_a_device_is_found_by_its_exact_product_name_whatever_the_case(self):
        opened: list[object] = []

        self._named(
            "acme button box 5",
            [
                {"index": 4, "product": "Laptop Keyboard"},
                {"index": 9, "product": "ACME Button Box 5"},
            ],
            opened,
        )

        assert opened == [9]

    def test_two_keyboards_sharing_a_prefix_are_told_apart(self):
        """The name is the whole product name, so the shorter of two names
        is not also a match for the longer."""
        found = [
            {"index": 4, "product": "ACME Button Box"},
            {"index": 5, "product": "ACME Button Box Pro"},
        ]
        opened: list[object] = []

        self._named("ACME Button Box", found, opened)
        self._named("acme button box pro", found, opened)

        assert opened == [4, 5]

    @pytest.mark.parametrize("name", ["button box", "ACME Button", "ACME Button Box 55"])
    def test_part_of_a_product_name_is_not_a_match(self, name):
        found = [
            {"index": 4, "product": "Laptop Keyboard"},
            {"index": 9, "product": "ACME Button Box 5"},
        ]

        with pytest.raises(RuntimeError) as refused:
            self._named(name, found)

        # The attached names are listed, so the rig file can be corrected.
        assert "matches 0 keyboards" in str(refused.value)
        assert "ACME Button Box 5" in str(refused.value)
        assert "Laptop Keyboard" in str(refused.value)

    def test_two_keyboards_with_the_same_product_name_are_refused(self):
        found = [
            {"index": 4, "product": "ACME Button Box"},
            {"index": 5, "product": "acme button box"},
        ]

        with pytest.raises(RuntimeError, match="matches 2 keyboards"):
            self._named("ACME Button Box", found)

    def test_a_keyboard_that_did_not_open_on_psychtoolbox_is_refused_not_downgraded(self):
        def refuse(dev):
            raise RuntimeError("psychopy's keyboard came up on the 'event' backend")

        with pytest.raises(RuntimeError, match="event"):
            make_response(
                ResponseConfig(backend="ptb"), clock=FakeClock(), window=None, open_keyboard=refuse
            )

    def test_device_and_device_name_together_are_refused(self):
        with pytest.raises(ValueError, match="device"):
            ResponseConfig(backend="ptb", device=2, device_name="box")

    def test_a_device_on_the_event_backend_is_refused(self):
        with pytest.raises(ValueError, match="ptb"):
            ResponseConfig(backend="event", device=2)


class TestFeedbackToneStamp:
    @pytest.fixture
    def fake_sound(self, monkeypatch):
        played: list[float] = []

        class Sound:
            def __init__(self, hz, secs):
                self.hz = hz

            def play(self):
                played.append(self.hz)
                clock.advance(0.003)  # play() took 3 ms to return

        clock = FakeClock()
        clock.advance(20.0)
        module = types.ModuleType("psychopy.sound")
        module.Sound = Sound
        package = types.ModuleType("psychopy")
        package.sound = module
        monkeypatch.setitem(sys.modules, "psychopy", package)
        monkeypatch.setitem(sys.modules, "psychopy.sound", module)
        return clock, played

    def test_the_tone_request_is_stamped_and_labelled_software(self, fake_sound):
        clock, played = fake_sound
        emitted: list[Event] = []
        display = types.SimpleNamespace(kind="psychopy")
        sounder = FeedbackSounder(display, clock=clock, emit=emitted.append)

        sounder(Event("FEEDBACK", t=19.99, trial_index=7, payload={"success": True}))

        (tone,) = emitted
        assert tone.name == "FEEDBACK_TONE"
        assert tone.trial_index == 7
        assert tone.t == pytest.approx(20.0)  # when play() was called
        assert tone.payload == {
            "success": True,
            "onset": TONE_ONSET_SOFTWARE,
            "t_requested": pytest.approx(20.0),
            "t_returned": pytest.approx(20.003),
            "t_feedback": pytest.approx(19.99),
        }
        assert len(played) == 1

    def test_no_tone_played_means_no_tone_event(self):
        emitted: list[Event] = []
        sounder = FeedbackSounder(
            types.SimpleNamespace(kind="simulated"), clock=FakeClock(), emit=emitted.append
        )

        sounder(Event("FEEDBACK", t=1.0, trial_index=1, payload={"success": False}))

        assert emitted == []
        assert sounder.played == [False]

    def test_the_recorder_gets_the_tone_once_after_its_feedback(self, fake_sound, tmp_path):
        """The session's wiring: the recorder subscribes before the sounder,
        and the sounder emits FEEDBACK_TONE on the same bus from inside its
        FEEDBACK call. The nested emit must not play a second tone, and the
        recorder must hold each event once, FEEDBACK first."""
        clock, played = fake_sound
        bus = EventBus()
        recorder = DataRecorder(tmp_path / "trials.csv", tmp_path / "events.csv")
        late: list[str] = []
        bus.subscribe(recorder.on_event)
        sounder = FeedbackSounder(
            types.SimpleNamespace(kind="psychopy"), clock=clock, emit=bus.emit
        )
        bus.subscribe(sounder)
        bus.subscribe(lambda event: late.append(event.name))

        for trial, success in enumerate([True, False]):
            bus.emit(
                Event("FEEDBACK", t=clock.now(), trial_index=trial, payload={"success": success})
            )

        rows = recorder.events
        assert [(row["trial_index"], row["event"]) for row in rows] == [
            (0, "FEEDBACK"),
            (0, "FEEDBACK_TONE"),
            (1, "FEEDBACK"),
            (1, "FEEDBACK_TONE"),
        ]
        assert all(rows[i].get("t") <= rows[i + 1].get("t") for i in range(3))
        assert json.loads(rows[1]["payload_json"])["onset"] == TONE_ONSET_SOFTWARE
        assert len(played) == 2  # one tone per FEEDBACK, none for the tone event
        assert sounder.played == [True, False]
        # A subscriber after the sounder hears the tone first: the tone is
        # emitted from inside the FEEDBACK dispatch.
        assert late == ["FEEDBACK_TONE", "FEEDBACK"] * 2

    def test_the_event_name_is_reserved(self):
        assert "FEEDBACK_TONE" in RESERVED_EVENTS


class TestShippedBindingsDoNotCollide:
    """The refusal must not stop anything this repository ships."""

    def test_the_default_commit_key_and_the_shipped_response_keys_are_free(self):
        import inspect

        from alhazen.task.phases.response import AdjustmentLoop as Loop

        reserved = KeyboardCommands(key_getter=lambda names: []).reserved_keys()
        commit_key = inspect.signature(Loop.__init__).parameters["commit_key"].default

        # "left"/"right": examples/staircase_detection and the platform's
        # experiment-anatomy example, the only shipped ResponseWindow keys.
        assert not {commit_key, "left", "right"} & set(reserved)
