"""Choices, frames, stream and readout on a TrialPlan; the trial's result on the
trial channel; the running trial's phase and live values (/api/trial_state)."""

from __future__ import annotations

import json
import time
import urllib.request
from pathlib import Path

import pytest

from alhazen.core.events import Event
from alhazen.core.trial import CircleRegion, TrialContext
from alhazen.live_monitor.runtime import LiveMonitorController, _TrialStateState, live_monitor_state
from alhazen.live_monitor.spec import LiveMonitorSpec
from alhazen.live_monitor.trial_state import TrialStateFeed, state_payload
from alhazen.task import Choice, Frame, Readout, StreamItem, TrialPlan
from alhazen.task.choices import choice_labels, match_choice, response_time_ms, trial_result
from alhazen.task.schematic import trial_view
from support import COMPLETED, SCREEN, FakeClock, RunForFrames, SessionHarness

# ---------------------------------------------------------------------------
# The types and TrialPlan's checks
# ---------------------------------------------------------------------------


class TestTypes:
    def test_payloads_are_plain_json(self):
        assert Choice("left", "Left", correct=True).payload() == {
            "key": "left",
            "label": "Left",
            "correct": True,
            "region": None,
        }
        assert Frame("Cue", "200 ms", event="CUE_ON").payload() == {
            "name": "Cue",
            "duration": "200 ms",
            "event": "CUE_ON",
        }
        assert StreamItem("X", "probe").payload() == {"text": "X", "mark": "probe"}
        payload = Readout("ratio", "Ratio", lo=0.2, hi=5, log=True, start=1).payload([1.0, 2])
        assert payload["history"] == [1.0, 2.0] and payload["log"] is True
        json.dumps(payload, allow_nan=False)

    @pytest.mark.parametrize(
        "build",
        [
            lambda: Choice("", "Left"),
            lambda: Choice("left", ""),
            lambda: Choice("left", "Left", correct=1),
            lambda: Choice("saccade", "Target"),
            lambda: Choice("x" * 33, "Left"),
            lambda: Frame(""),
            lambda: StreamItem("A", mark="distractor"),
            lambda: Readout("r", "R", lo=1, hi=1),
            lambda: Readout("r", "R", lo=0, hi=1, log=True),
            lambda: Readout("r", "R", lo=0.1, hi=1, log=True, start=0),
            lambda: Readout("r", "R", lo=0, hi=1, start=float("nan")),
            lambda: Readout("r", "R", lo=True, hi=2),
        ],
    )
    def test_refuses_what_it_cannot_describe(self, build):
        with pytest.raises(ValueError):
            build()

    def test_plan_checks_its_choices_frames_stream_and_readout(self):
        regions = {"left": CircleRegion((-200.0, 0.0), 60.0)}
        plan = TrialPlan(
            phases=[],
            regions=regions,
            choices=[Choice("saccade", "Left target", True, region="left")],
            frames=[Frame("Fixation"), Frame("Target", event="TARGET_ON")],
            stream=[StreamItem("K"), StreamItem("W", "target")],
            readout=Readout("v", "Value", lo=0, hi=1),
            result_line=lambda row: "x",
        )
        assert isinstance(plan.choices, tuple) and isinstance(plan.frames, tuple)
        assert isinstance(plan.stream, tuple)

    @pytest.mark.parametrize(
        "kwargs, words",
        [
            ({"choices": [Choice("left", "L"), Choice("left", "L2")]}, "listed twice"),
            ({"choices": [Choice("saccade", "T", region="left")]}, "does not have"),
            ({"choices": "left"}, "sequence"),
            ({"choices": [("left", "Left")]}, "must be a Choice"),
            ({"frames": [Frame("A"), Frame("A")]}, "unique"),
            ({"stream": [StreamItem("A"), "B"]}, "StreamItem"),
            ({"readout": {"name": "v"}}, "Readout"),
            ({"result_line": "row"}, "callable"),
        ],
    )
    def test_plan_refuses_a_malformed_description(self, kwargs, words):
        # No regions at all: a saccade choice must still name one the plan has.
        with pytest.raises(ValueError, match=words):
            TrialPlan(phases=[], **kwargs)

    def test_a_shape_shown_in_an_unknown_frame_is_refused(self):
        from alhazen.display.schematic import Circle

        shape = Circle((0, 0), 1.0, name="Cue")
        try:
            object.__setattr__(shape, "phase", "Cue")
        except Exception:  # pragma: no cover - a shape that refuses attributes
            pytest.skip("shape takes no phase here")
        with pytest.raises(ValueError, match="Cue"):
            TrialPlan(phases=[], schematic=[shape], frames=[Frame("Fixation")])

    def test_trial_view_carries_only_what_the_task_gave(self):
        common = dict(
            schematic=None,
            regions={},
            screen=SCREEN,
            trial_index=1,
            attempt=1,
            condition={},
            t=0.0,
        )
        bare = trial_view(**common)
        assert not {"choices", "frames", "stream", "readout"} & set(bare)
        full = trial_view(
            **common,
            choices=[Choice("j", "Same", True)],
            frames=[Frame("Pair", "until response")],
            stream=[StreamItem("X", "probe")],
            readout=Readout("v", "Value", lo=0, hi=1, group="a"),
            readout_history=[0.4],
        )
        assert full["choices"][0]["label"] == "Same"
        assert full["frames"] == [{"name": "Pair", "duration": "until response", "event": None}]
        assert full["stream"] == [{"text": "X", "mark": "probe"}]
        assert full["readout"]["history"] == [0.4]
        json.dumps(full, allow_nan=False)


# ---------------------------------------------------------------------------
# The result
# ---------------------------------------------------------------------------

LR = (Choice("left", "Left", correct=True), Choice("right", "Right", correct=False))


class TestResult:
    def test_a_canonical_key_is_matched_with_its_verdict_and_rt(self):
        row = {
            "outcome": "CORRECT",
            "success": True,
            "completed": True,
            "response_key": "left",
            "rt_ms": 412.3,
        }
        result = trial_result(row, LR)
        assert result == {
            "outcome": "CORRECT",
            "success": True,
            "completed": True,
            "chosen_key": "left",
            "chosen_label": "Left",
            "chosen_region": None,
            "correct": True,
            "rt_ms": 412.3,
            "line": "Left · correct · 412 ms",
            "values": {},
        }

    def test_a_wrong_choice_is_false_and_no_choice_says_so(self):
        assert trial_result({"response_key": "right"}, LR)["correct"] is False
        nothing = trial_result({"outcome": "NO_RESPONSE", "completed": True}, LR)
        assert nothing["chosen_key"] is None and nothing["correct"] is None
        assert nothing["line"] == "No response · no response"

    def test_a_gaze_response_is_a_saccade_not_a_missing_key(self):
        """A saccade task records no key, so "No response" would be said of
        every trial, the completed ones included."""
        landed = {"outcome": "CORRECT", "completed": True, "correct": True, "rt_ms": 212.4}
        assert trial_result(landed)["line"] == "No response · correct · 212 ms"
        assert trial_result(landed, by_gaze=True)["line"] == "Saccade · correct · 212 ms"
        missed = {"outcome": "MISSED_TARGET", "completed": True, "rt_ms": 180.0}
        assert trial_result(missed, by_gaze=True)["line"] == "Saccade · missed target · 180 ms"
        # No response time: gaze never left, so the outcome says it all.
        broke = {"outcome": "FIX_BREAK", "completed": False}
        assert trial_result(broke, by_gaze=True)["line"] == "Fix break"
        stayed = {"outcome": "NO_SACCADE", "completed": False}
        assert trial_result(stayed, by_gaze=True)["line"] == "No saccade"
        # A declared choice the saccade matched still names itself.
        to_left = (Choice("saccade", "Left target", correct=True, region="left"),)
        chose = trial_result({"chosen_region": "left", "rt_ms": 200.0}, to_left, by_gaze=True)
        assert chose["line"] == "Left target · correct · 200 ms"

    def test_a_raw_key_without_a_choice_is_still_named(self):
        result = trial_result({"response_key": "space", "rt_ms": 300}, None)
        assert result["chosen_key"] == "space" and result["chosen_label"] == "space"
        assert result["correct"] is None

    def test_the_rows_own_correct_column_is_the_fallback_verdict(self):
        judgment = (Choice("j", "Same"), Choice("f", "Different"))
        assert trial_result({"response_key": "j", "correct": False}, judgment)["correct"] is False
        assert trial_result({"response_key": "j", "correct": "yes"}, judgment)["correct"] is None

    def test_a_tasks_own_key_column_and_its_rt(self):
        # Raymond: target_key / probe_key with their own _rt_ms columns.
        choices = (Choice("y", "Probe seen", True), Choice("n", "No probe", False))
        row = {"target_key": "k", "probe_key": "y", "probe_rt_ms": 640.0, "target_rt_ms": 900.0}
        choice, key, _region, field = match_choice(
            row, choices, response_fields=("target_key", "probe_key")
        )
        assert (choice.label, key, field) == ("Probe seen", "y", "probe_key")
        assert (
            trial_result(row, choices, response_fields=("target_key", "probe_key"))["rt_ms"]
            == 640.0
        )

    def test_start_and_early_presses_are_read_last(self):
        choices = (Choice("space", "Seen", True),)
        main = {"early_key": "space", "early_rt_ms": 50.0, "seen_key": "space", "seen_rt_ms": 700.0}
        assert (
            match_choice(main, choices, response_fields=("early_key", "seen_key"))[3] == "seen_key"
        )
        assert (
            trial_result(main, choices, response_fields=("early_key", "seen_key"))["rt_ms"] == 700.0
        )
        only_early = {"early_key": "space", "early_rt_ms": 50.0}
        assert match_choice(only_early, choices, response_fields=("early_key",))[3] == "early_key"
        # start_rt_ms is never the response's own time.
        assert response_time_ms({"start_rt_ms": 10.0}) is None

    def test_a_saccade_is_matched_by_its_region(self):
        choices = (
            Choice("saccade", "Left target", True, region="left"),
            Choice("saccade", "Right target", False, region="right"),
        )
        row = {"chosen_region": "right", "saccade_latency_ms": 210.0, "outcome": "WRONG"}
        result = trial_result(row, choices)
        assert result["chosen_label"] == "Right target" and result["chosen_region"] == "right"
        assert result["correct"] is False and result["rt_ms"] == 210.0
        assert choice_labels(choices) == {"left": "Left target", "right": "Right target"}

    def test_a_typed_report(self):
        choices = (Choice("typed", "Typed letter"),)
        result = trial_result({"typed_response": "K", "outcome": "COMPLETED"}, choices)
        assert result["chosen_key"] == "typed" and result["chosen_label"] == "Typed letter"
        assert choice_labels(choices) == {}

    def test_result_line_is_used_and_a_failing_one_falls_back_once(self, caplog):
        assert (
            trial_result({"response_key": "left"}, LR, result_line=lambda r: "custom")["line"]
            == "custom"
        )

        def broken(row):
            raise KeyError("rt_ms")

        for _ in range(3):
            result = trial_result({"response_key": "left"}, LR, result_line=broken)
            assert result["line"] == "Left · correct"
        assert caplog.text.count("broken") == 1
        assert trial_result({}, LR, result_line=lambda r: 5)["line"].startswith("No response")

    def test_malformed_rows_and_values_never_raise(self):
        row = {
            "outcome": 3,
            "success": "yes",
            "completed": None,
            "response_key": ["left"],
            "rt_ms": float("nan"),
        }
        result = trial_result(row, LR, values={"v": float("inf"), "w": 2, "b": "x"})
        assert result["outcome"] is None and result["success"] is None
        assert result["completed"] is False and result["rt_ms"] is None
        assert result["values"] == {"w": 2.0}
        json.dumps(result, allow_nan=False)


# ---------------------------------------------------------------------------
# The phase and value channel
# ---------------------------------------------------------------------------


class _Sink:
    def __init__(self) -> None:
        self.accept = True
        self.states: list = []

    def __call__(self, state) -> bool:
        if not self.accept:
            return False
        self.states.append(state)
        return True


class _Wall:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def _feed(sink, wall):
    return TrialStateFeed(
        sink, lambda: 5.0, wall=wall, sleep=lambda s: setattr(wall, "t", wall.t + s)
    )


class TestTrialStateFeed:
    def test_values_reach_the_sink_at_most_ten_times_a_second(self):
        sink, wall = _Sink(), _Wall()
        feed = _feed(sink, wall)
        feed.begin(3, 1)
        assert sink.states[-1] == (3, 1, 5.0, None, (), {})
        for frame in range(120):  # two seconds at 60 Hz
            wall.t = frame / 60
            feed.set_value("ratio", frame)
        sent = sink.states[1:]
        assert 16 <= len(sent) <= 20  # never more than ten a second
        feed.end()
        assert sink.states[-1][5] == {"ratio": 119.0}

    def test_a_frames_event_is_sent_at_once_and_passed_frames_travel(self):
        sink, wall = _Sink(), _Wall()
        feed = _feed(sink, wall)
        feed.begin(4, 2, [Frame("Fix", event="FIX_ON"), Frame("Cue", event="CUE_ON"), Frame("ISI")])
        sink.accept = False  # the child is behind: both phases coalesce
        feed.on_event(Event(name="FIX_ON", t=0.0, trial_index=4, payload={}))
        feed.on_event(Event(name="CUE_ON", t=0.1, trial_index=4, payload={}))
        sink.accept = True
        feed.on_event(Event(name="OTHER", t=0.2, trial_index=4, payload={}))  # a chance to send
        assert sink.states[-1][3:5] == ("Cue", ("Fix", "Cue"))
        assert feed.superseded == 2

    def test_another_trials_event_and_values_after_the_end_are_ignored(self):
        sink, wall = _Sink(), _Wall()
        feed = _feed(sink, wall)
        feed.begin(1, 1, [Frame("Fix", event="FIX_ON")])
        feed.on_event(Event(name="FIX_ON", t=0.0, trial_index=9, payload={}))
        assert feed.phase is None
        feed.end()
        n = len(sink.states)
        feed.set_value("v", 1.0)
        assert len(sink.states) == n
        feed.begin(2, 1)  # nothing of trial 1 survives
        assert sink.states[-1] == (2, 1, 5.0, None, (), {})

    def test_end_retries_a_full_slot_briefly_then_gives_up(self):
        sink, wall = _Sink(), _Wall()
        feed = _feed(sink, wall)
        feed.begin(1, 1)
        wall.t = 1.0
        sink.accept = False
        feed.set_value("v", 2.0)
        start = time.perf_counter()
        feed.end()
        assert time.perf_counter() - start < 0.5
        assert sink.states[-1][5] == {}

    def test_junk_values_are_dropped(self):
        sink, wall = _Sink(), _Wall()
        feed = _feed(sink, wall)
        feed.begin(1, 1)
        for value in (float("nan"), "x", None, float("inf")):
            feed.set_value("v", value)
        feed.set_value(7, 1.0)
        assert feed.values == {}

    def test_publish_value_is_a_no_op_without_a_monitor(self):
        ctx = TrialContext(clock=FakeClock(), screen=SCREEN, rng=None, trial_index=1, params={})
        ctx.publish_value("v", 1.0)  # no sink: nothing happens, nothing raises


class TestTrialStateChannel:
    def test_publish_trial_state_never_blocks(self):
        controller = LiveMonitorController(auto_open=False)  # not started: nobody collects
        start = time.perf_counter()
        state = (1, 1, 0.0, None, (), {})
        assert controller.publish_trial_state(state) is True
        assert controller.publish_trial_state(state) is False
        assert time.perf_counter() - start < 0.5

    def test_the_child_keeps_the_newest_state(self):
        held = _TrialStateState()
        held.set(None)
        assert held.wait_after(0, 0.01) is None
        held.set((1, 1, 0.5, "Cue", ("Fix", "Cue"), {"v": 1.0}))
        held.set((1, 1, 0.6, "Cue", ("Fix", "Cue"), {"v": 2.0}))
        assert held.wait_after(0, 0) == state_payload(
            2, (1, 1, 0.6, "Cue", ("Fix", "Cue"), {"v": 2.0})
        )
        assert held.wait_after(2, 0.01) is None

    def test_end_to_end(self):
        controller = LiveMonitorController(auto_open=False)
        url = controller.start()
        token = url.partition("token=")[2]
        root = url.partition("/?")[0]
        try:
            # The slot may still hold start()'s put until the child takes it.
            deadline = time.monotonic() + 3
            while not controller.publish_trial_state(
                (7, 2, 1.5, "Cue", ("Fix", "Cue"), {"v": 0.25})
            ):
                assert time.monotonic() < deadline
                time.sleep(0.01)
            with urllib.request.urlopen(
                f"{root}/api/trial_state?token={token}&after=0&wait_ms=3000", timeout=5
            ) as response:
                body = json.loads(response.read())
            assert body == {
                "seq": 1,
                "trial_index": 7,
                "attempt": 2,
                "t": 1.5,
                "phase": "Cue",
                "passed": ["Fix", "Cue"],
                "values": {"v": 0.25},
            }
            with urllib.request.urlopen(
                f"{root}/api/trial_state?token={token}&after=1&wait_ms=50", timeout=5
            ) as response:
                assert response.status == 204
            with pytest.raises(urllib.error.HTTPError) as forbidden:
                urllib.request.urlopen(f"{root}/api/trial_state?after=0", timeout=2)
            assert forbidden.value.code == 403
        finally:
            controller.stop()


# ---------------------------------------------------------------------------
# The session
# ---------------------------------------------------------------------------


class _Monitor:
    """The live monitor's interface, recording the trial channels."""

    def __init__(self, *, trial_state: bool = True) -> None:
        self.url = "http://127.0.0.1:0/"
        self.views: list[dict] = []
        self.states: list[dict] = []
        self.trial_states: list = []
        if trial_state:
            self.publish_trial_state = self._take_state

    def _take_state(self, state) -> bool:
        self.trial_states.append(state)
        return True

    def publish(self, state):
        self.states.append(state)

    def publish_camera(self, pixels, t, eyes=None):
        pass

    def publish_trial(self, view):
        self.views.append(json.loads(json.dumps(view, allow_nan=False)))

    def publish_gaze(self, samples):
        return True

    def poll_commands(self):
        return []

    def poll_settings(self):
        return []

    def save(self, figures_dir, state):
        pass

    def stop(self):
        pass


class _Adjust(RunForFrames):
    """Publishes a live value every frame and records its final value."""

    def on_frame(self, ctx):
        ctx.publish_value("level", 0.1 * len(self.frames_seen))
        action = super().on_frame(ctx)
        if action is COMPLETED:
            ctx.record["final_level"] = 0.5 + ctx.trial_index
            ctx.record["response_key"] = "left"
            ctx.record["rt_ms"] = 300.0
        return action


def _build(setup):
    return TrialPlan(
        phases=[_Adjust(4, COMPLETED, emit_on_enter="FIX_ON")],
        choices=LR,
        frames=[Frame("Fixation", "4 frames", event="FIX_ON"), Frame("Done")],
        readout=Readout("level", "Level", lo=0, hi=5, group="g", record_key="final_level"),
    )


class TestSessionPublishesResults:
    def test_each_trial_gets_its_picture_then_its_result(self, tmp_path: Path):
        monitor = _Monitor()
        harness = SessionHarness(
            tmp_path,
            n_trials=2,
            build_trial=_build,
            live_monitor=monitor,
            on_pause=lambda m: "resume",
        )
        harness.runner.run()
        kinds = [(v["trial_index"], "result" in v) for v in monitor.views]
        assert kinds == [(1, False), (1, True), (2, False), (2, True)]
        first, first_result, second, second_result = monitor.views
        assert first["choices"][0]["label"] == "Left"
        assert first["readout"]["history"] == []
        result = first_result["result"]
        assert result["chosen_label"] == "Left" and result["correct"] is True
        assert result["rt_ms"] == 300.0
        assert result["values"]["level"] == 1.5  # the recorded final wins over the live value
        # History is EARLIER trials only; this trial's final is the result's value.
        assert first_result["readout"]["history"] == []
        assert second["readout"]["history"] == [1.5]
        assert second_result["readout"]["history"] == [1.5]
        assert second_result["result"]["values"]["level"] == 2.5
        # The same picture as the trial's own, with its result added.
        assert {k: v for k, v in first_result.items() if k != "result"} == first

    def test_phase_and_values_travel_on_their_own_channel(self, tmp_path: Path):
        monitor = _Monitor()
        harness = SessionHarness(
            tmp_path,
            n_trials=1,
            build_trial=_build,
            live_monitor=monitor,
            on_pause=lambda m: "resume",
        )
        harness.runner.run()
        states = monitor.trial_states
        assert states[0] == (1, 1, states[0][2], None, (), {})
        assert any(s[3] == "Fixation" and s[4] == ("Fixation",) for s in states)
        final = states[-1]
        assert final[0] == 1 and final[3] == "Fixation" and "level" in final[5]

    def test_the_state_carries_choice_labels_and_the_tracker_flag(self, tmp_path: Path):
        monitor = _Monitor()
        harness = SessionHarness(
            tmp_path,
            n_trials=1,
            build_trial=_build,
            live_monitor=monitor,
            on_pause=lambda m: "resume",
        )
        harness.runner.run()
        assert monitor.states[-1]["has_eye_tracker"] is False
        assert harness.runner._trial_choice_labels == {"left": "Left", "right": "Right"}

    def test_a_monitor_without_the_new_channels_still_runs(self, tmp_path: Path):
        monitor = _Monitor(trial_state=False)
        harness = SessionHarness(
            tmp_path,
            n_trials=1,
            build_trial=_build,
            live_monitor=monitor,
            on_pause=lambda m: "resume",
        )
        harness.runner.run()
        assert [("result" in v) for v in monitor.views] == [False, True]

    def test_no_monitor_publish_value_does_nothing(self, tmp_path: Path):
        harness = SessionHarness(
            tmp_path, n_trials=1, build_trial=_build, on_pause=lambda m: "resume"
        )
        harness.runner.run()
        assert harness.runner._trial_state is None

    def test_a_failing_result_line_does_not_stop_the_session(self, tmp_path: Path):
        def build(setup):
            plan = _build(setup)
            plan.result_line = lambda row: row["missing"]
            return plan

        monitor = _Monitor()
        harness = SessionHarness(
            tmp_path,
            n_trials=2,
            build_trial=build,
            live_monitor=monitor,
            on_pause=lambda m: "resume",
        )
        harness.runner.run()
        results = [v["result"]["line"] for v in monitor.views if "result" in v]
        assert results == ["Left · correct · 300 ms"] * 2


class _GazeDeparture(RunForFrames):
    """A stand-in for a gaze-response phase: it marks itself as one and
    records the reaction time, as StimulusResponse does."""

    response_by_gaze = True

    def on_enter(self, ctx: TrialContext) -> None:
        super().on_enter(ctx)
        ctx.record["rt_ms"] = 180.0


def _responses_message(monitor) -> str:
    """What the last published state's Responses panel says when it is empty."""
    panels = [p for p in monitor.states[-1]["panels"] if p.get("kind") == "responses"]
    assert len(panels) == 1
    return panels[0]["data"]["message"]


class TestAGazeResponseTask:
    def test_the_session_says_saccade_for_a_plan_with_a_gaze_response(self, tmp_path: Path):
        monitor = _Monitor()
        harness = SessionHarness(
            tmp_path,
            n_trials=1,
            build_trial=lambda setup: TrialPlan(phases=[_GazeDeparture(2, COMPLETED)]),
            live_monitor=monitor,
            on_pause=lambda m: "resume",
        )
        harness.runner.run()
        lines = [v["result"]["line"] for v in monitor.views if "result" in v]
        assert lines == ["Saccade · completed · 180 ms"]
        assert _responses_message(monitor) == (
            "This task is answered by saccade; no key responses to show"
        )

    def test_the_responses_panel_says_so_from_the_first_trials_start(self, tmp_path: Path):
        monitor = _Monitor()
        harness = SessionHarness(
            tmp_path,
            n_trials=1,
            build_trial=lambda setup: TrialPlan(phases=[_GazeDeparture(2, COMPLETED)]),
            live_monitor=monitor,
            on_pause=lambda m: "resume",
        )
        harness.runner.run()
        # Published while no trial had finished: the first trial was running.
        during_first = [
            panel["data"].get("message")
            for state in monitor.states
            if state["n_trials"] == 0
            for panel in state["panels"]
            if panel.get("kind") == "responses"
        ]
        assert during_first[0] == "No response key recorded yet"
        assert during_first[-1] == "This task is answered by saccade; no key responses to show"

    def test_a_plan_that_also_takes_a_key_keeps_no_response(self, tmp_path: Path):
        monitor = _Monitor()
        harness = SessionHarness(
            tmp_path,
            n_trials=1,
            build_trial=lambda setup: TrialPlan(phases=[_GazeDeparture(2, COMPLETED)], choices=LR),
            live_monitor=monitor,
            on_pause=lambda m: "resume",
        )
        harness.runner.run()
        lines = [v["result"]["line"] for v in monitor.views if "result" in v]
        assert lines == ["No response · completed · 180 ms"]
        assert _responses_message(monitor) == "No response key recorded yet"

    def test_the_library_gaze_phases_mark_themselves(self):
        from alhazen.task.phases import gaze

        for phase in (gaze.StimulusResponse, gaze.LandingCheck, gaze.LandingSample):
            assert phase.response_by_gaze is True
        assert not getattr(gaze.HoldFixation, "response_by_gaze", False)


class TestLiveMonitorState:
    def test_keyboard_flag_is_published(self):
        state = live_monitor_state(
            revision=1,
            status="running",
            identity={},
            trials=[],
            events=[],
            spec=LiveMonitorSpec(),
            has_eye_tracker=False,
            choice_labels={"left": "Left"},
        )
        assert state["has_eye_tracker"] is False
        default = live_monitor_state(
            revision=1, status="running", identity={}, trials=[], events=[], spec=LiveMonitorSpec()
        )
        assert default["has_eye_tracker"] is True


def test_repeated_frame_marker_and_value_names_are_bounded():
    from types import SimpleNamespace

    from alhazen.live_monitor.trial_state import TrialStateFeed

    published = []
    feed = TrialStateFeed(lambda state: published.append(state) or True, lambda: 0.0)
    feed.begin(1, 1, [Frame("Flicker", event="IMAGE_ON")])
    event = SimpleNamespace(trial_index=1, name="IMAGE_ON")
    for _ in range(1000):
        feed.on_event(event)
    assert len(published) == 2
    assert published[-1][4] == ("Flicker",)
    feed.set_value("x" * 41, 1)
    feed.set_value("", 1)
    assert feed.values == {}


def test_no_report_sentinels_are_not_a_chosen_key():
    from alhazen.task.choices import Choice, match_choice, trial_result

    choices = [Choice("left", "Left", correct=True), Choice("right", "Right", correct=False)]
    for value in ("none", "None", "", "  ", "null"):
        choice, raw_key, _region, _field = match_choice({"choice": value}, choices)
        assert choice is None and raw_key is None
        result = trial_result({"choice": value, "outcome": "NO_RESPONSE"}, choices)
        assert result["chosen_key"] is None and result["chosen_label"] is None
    # A declared choice named like a sentinel still matches explicitly.
    odd = [Choice("none", "None of these", correct=False)]
    assert match_choice({"choice": "none"}, odd)[0] == odd[0]


def test_answer_metadata_columns_are_never_responses():
    from alhazen.task.choices import Choice, trial_result

    choices = [
        Choice("space", "Seen it"),
        Choice("2", "Box 2", correct=True),
        Choice("down", "Moved"),
    ]
    row = {
        "outcome": "NO_DETECTION",
        "probe_correct_key": "2",
        "type_correct_key": "down",
        "correct_key": "2",
        "expected_key": "2",
        "answer_key": "down",
    }
    result = trial_result(row, choices)
    assert result["chosen_key"] is None and result["correct"] is None
    row["detect_key"] = "space"
    assert trial_result(row, choices, response_fields=("detect_key",))["chosen_key"] == "space"


def test_uncompleted_trials_are_never_scored():
    from alhazen.task.choices import Choice, trial_result

    row = {"outcome": "ANTICIPATION", "completed": False, "success": None, "early_key": "space"}
    result = trial_result(
        row, [Choice("space", "Seen", correct=True)], response_fields=("early_key",)
    )
    assert result["chosen_key"] == "space" and result["correct"] is None
    assert "ANTICIPATION" in result["line"].upper() or "anticipation" in result["line"].lower()


@pytest.mark.parametrize("outcome,completed", [("NO_RESPONSE", True), ("ABORTED", False)])
def test_planned_key_mappings_are_not_subject_responses(outcome, completed):
    choices = [Choice("a", "Red", True), Choice("l", "Purple (competing)", False)]
    planned = {"target_key": "a", "competing_key": "l", "correct_key": "a", "response_key": "l"}
    row = {**planned, "outcome": outcome, "completed": completed, "success": False}
    result = trial_result(
        row, choices, planned_fields=tuple(planned), response_fields=("target_key",)
    )
    assert result["chosen_key"] is None
    assert result["chosen_label"] is None
    assert result["correct"] is None
    assert "Purple" not in result["line"]


def test_suffixes_are_not_reports_without_explicit_provenance():
    row = {"target_key": "a", "competing_key": "l", "arbitrary_key": "l", "outcome": "NO_RESPONSE"}
    choices = [Choice("a", "Red", True), Choice("l", "Purple", False)]
    assert trial_result(row, choices)["chosen_key"] is None
    assert (
        trial_result({**row, "report_key": "a"}, choices, response_fields=("report_key",))[
            "chosen_key"
        ]
        == "a"
    )


def test_response_fields_are_validated():
    for bad in ["report_key", [None], [""], ["x" * 81]]:
        with pytest.raises(ValueError, match="response_fields"):
            TrialPlan(phases=[], response_fields=bad)
    assert TrialPlan(phases=[], response_fields=["detect_key", "detect_key"]).response_fields == (
        "detect_key",
    )


@pytest.mark.parametrize(
    "planned,choices",
    [
        (
            {"competing_key": "l", "correct_key": "a"},
            [Choice("a", "Red", True), Choice("l", "Purple (competing)", False)],
        ),
        (
            {"absent_key": "f", "present_key": "j"},
            [Choice("f", "Absent", False), Choice("j", "Present", True)],
        ),
        ({"report": "partial"}, [Choice("typed", "Expected: W1M8")]),
        ({"chosen_region": "left"}, [Choice("saccade", "Left", region="left")]),
    ],
)
def test_no_response_excludes_every_planned_channel(planned, choices):
    row = {**planned, "outcome": "NO_RESPONSE", "completed": True, "success": False}
    result = trial_result(row, choices, planned_fields=tuple(planned))
    assert result["chosen_key"] is None
    assert result["chosen_label"] is None
    assert result["chosen_region"] is None
    assert result["correct"] is None


def test_excluding_planned_report_keeps_actual_typed_response():
    result = trial_result(
        {"report": "partial", "typed_response": "W1M8"},
        [Choice("typed", "Expected: W1M8")],
        planned_fields=("report",),
    )
    assert result["chosen_key"] == "typed"
