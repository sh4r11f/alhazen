"""The live monitor's Reward button during an eye-tracker procedure: one
reward is delivered while the walk carries on — the target on screen is
neither accepted nor stepped back — and it is refused, with the reason, on a
rig with no reward line.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from test_live_monitor import FakeLiveMonitor
from test_session_eyetracker import SCREEN, PageEvery, session  # noqa: F401

from alhazen import RewardPulses
from alhazen.core.commands import Command
from alhazen.devices.eyetracker import GazeSample
from alhazen.devices.eyetracker.scripted import ScriptedTracker
from alhazen.devices.reward import SimulatedReward
from alhazen.live_monitor.controls import status_refusal
from alhazen.live_monitor.runtime import LiveMonitorCommand
from alhazen.session.operator_commands import Capabilities, OperatorCommands
from alhazen.session.procedure_control import ProcedureControl
from alhazen.testing import FakeClock, ScriptedCommands
from support import SessionHarness


class Script:
    """A page that clicks each of ``names`` in turn, one a second of walk time."""

    def __init__(self, names: list[str]) -> None:
        self.names = list(names)
        self.polls = 0
        self.sent = 0

    def poll_commands(self) -> list[LiveMonitorCommand]:
        self.polls += 1
        if self.polls % 60 == 0 and self.names:
            self.sent += 1
            return [LiveMonitorCommand(f"c{self.sent}", self.names.pop(0), status="calibrating")]
        return []

    def publish_commands(self, records: list[dict]) -> None:
        pass


def wire(s: Any, page: Any, reward: Any) -> dict[str, Any]:
    operator = OperatorCommands(page)
    events: list = []
    operator.bind(
        emit=lambda name, payload: events.append((name, payload)),
        capabilities=Capabilities(tracker=True, reward=reward is not None),
        clock=s.clock,
    )
    said: list[str] = []
    controls: list[dict] = []

    def publisher(status: str, message: str) -> None:
        said.append(message)
        controls.append(operator.controls(status))

    s.monitor.publisher = publisher
    s.monitor.control = ProcedureControl(
        operator=operator,
        screen=SCREEN,
        clock=s.clock,
        publish_view=lambda view: None,
        camera=lambda: {"live": True, "has_frames": True, "reason": "live"},
        trial_index=lambda: 7,
        manual_reward=reward,
    )
    return {"operator": operator, "events": events, "said": said, "controls": controls}


def commands(w: dict[str, Any]) -> list[tuple[str, str]]:
    return [(p["name"], p["result"]) for name, p in w["events"] if name == "OPERATOR_COMMAND"]


class TestRewardDuringAWalk:
    def test_the_status_takes_it(self) -> None:
        assert status_refusal("manual_reward", "calibrating") is None

    def test_each_click_delivers_one_reward_and_the_walk_is_untouched(self, session) -> None:  # noqa: F811
        delivered: list[float] = []

        def reward() -> tuple[str, str, str]:
            delivered.append(s.clock.now())
            return "applied", "one reward delivered", "Manual reward delivered."

        s = session()
        plain = s.monitor.validate(advance="auto")

        s = session()
        w = wire(s, PageEvery("manual_reward", limit=3), reward)
        result = s.monitor.validate(advance="auto")

        assert len(delivered) == 3
        assert commands(w) == [("manual_reward", "applied")] * 3
        assert sum("Manual reward delivered." in line for line in w["said"]) == 3
        assert "manual_reward" in w["controls"][0]["available"]
        # The walk with rewards is the walk without: same targets, none
        # accepted early, none repeated.
        assert not result.aborted
        assert len(result.measured) == len(plain.measured) == 5
        assert [m.target_px for m in result.measured] == [m.target_px for m in plain.measured]

    def test_a_manual_walk_still_waits_for_its_key_and_pause_still_stops_it(
        self,
        session,  # noqa: F811
    ) -> None:
        delivered: list[int] = []
        s = session()
        page = Script(["manual_reward", "manual_reward", "pause"])
        w = wire(s, page, lambda: delivered.append(1) or ("applied", "ok", "ok"))
        result = s.monitor.validate(advance="manual")
        assert len(delivered) == 2
        # Nobody pressed SPACE: no target was measured, and Pause stopped it.
        assert result.aborted and len(result.measured) == 0
        assert commands(w) == [("manual_reward", "applied")] * 2 + [("pause", "applied")]

    def test_a_rig_with_no_reward_line_refuses_it(self, session) -> None:  # noqa: F811
        s = session()
        w = wire(s, PageEvery("manual_reward", limit=1), None)
        assert w["operator"].refusal("manual_reward", "calibrating") == (
            "this session has no reward line"
        )
        s.monitor.validate(advance="auto")
        assert "manual_reward" not in w["controls"][0]["available"]


class RewardingPage(FakeLiveMonitor):
    """A page whose Reward button is clicked ``clicks`` times while a
    procedure runs, on top of the pause menu's scripted clicks."""

    def __init__(self, batches: list[list[str]], clicks: int) -> None:
        super().__init__(batches)
        self.clicks = clicks

    def poll_commands(self) -> list[LiveMonitorCommand]:
        if self.clicks and self.states and self.states[-1]["status"] == "calibrating":
            self.clicks -= 1
            return [LiveMonitorCommand(f"r{self.clicks}", "manual_reward", status="calibrating")]
        return super().poll_commands()


class TestTheSession:
    def run(self, tmp_path: Path, reward: Any, clicks: int = 2) -> tuple[Any, RewardingPage]:
        clock = FakeClock()
        gaze = GazeSample(gx=SCREEN.width_px / 2 + 20.0, gy=SCREEN.height_px / 2, t=0.0)
        page = RewardingPage([[], ["validate"], [], ["resume"]], clicks)
        pulses = RewardPulses(n_pulses=1, pulse_ms=25, inter_pulse_ms=0)
        harness = SessionHarness(
            tmp_path,
            n_trials=1,
            commands=ScriptedCommands([[Command.PAUSE]]),
            tracker=ScriptedTracker([(0.0, gaze)], clock),
            clock=clock,
            reward=reward,
            manual_reward=lambda: reward.deliver(pulses),
            manual_reward_payload={"pulses": pulses.model_dump(mode="json")},
            live_monitor=page,
            on_pause=lambda menu: "resume",
        )
        harness.runner.run()
        return harness, page

    def test_a_reward_clicked_during_a_validation_is_delivered_and_recorded(
        self, tmp_path: Path
    ) -> None:
        reward = SimulatedReward()
        harness, page = self.run(tmp_path, reward)
        assert len(reward.deliveries) == 2
        manual = [e for e in harness.collector.events if e.name == "REWARD"]
        assert len(manual) == 2 and all(e.payload["manual"] is True for e in manual)
        said = [s["message"] for s in page.states if s["status"] == "calibrating"]
        assert any("Manual reward delivered." in line for line in said)
        offered = [s for s in page.states if s["status"] == "calibrating"]
        assert "manual_reward" in offered[0]["controls"]["available"]
        assert page.states[-1]["status"] == "complete"

    def test_a_reward_that_fails_is_recorded_and_the_walk_carries_on(self, tmp_path: Path) -> None:
        class Broken(SimulatedReward):
            def deliver(self, pulses: Any) -> Any:
                raise RuntimeError("pump unplugged")

        harness, page = self.run(tmp_path, Broken(), clicks=1)
        names = [e.name for e in harness.collector.events]
        assert names.count("REWARD_FAILED") == 1 and "REWARD" not in names
        acks = [
            e.payload
            for e in harness.collector.events
            if e.name == "OPERATOR_COMMAND" and e.payload["name"] == "manual_reward"
        ]
        assert [a["result"] for a in acks] == ["failed"]
        assert "pump unplugged" in acks[0]["note"]
        said = [s["message"] for s in page.states if s["status"] == "calibrating"]
        assert any("Manual reward failed" in line for line in said)
        assert page.states[-1]["status"] == "complete"
