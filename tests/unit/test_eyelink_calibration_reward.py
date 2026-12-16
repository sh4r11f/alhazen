"""The EyeLink calibration's per-target hook, and the reward it pays.

pylink reports no per-target acceptance, so the backend infers it
(eyelink_drive.py): a target is taken when the tracker goes on to a position
it had not shown, and the last when the tracker gives a good result for the
whole calibration. These tests run the real backend, and the real session
around it, against the fake tracker of test_devices_eyelink.py, and state
what is and is not paid in each sequence a Host PC can produce.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from test_devices_eyelink import (  # noqa: F401 - fixtures
    CALIBRATE,
    MENU,
    NO_REPLY,
    FakeEyeLink,
    TestTheCameraSection,
    configured,
    fake_psychopy,
    fake_pylink,
    take_each_target,
)

from alhazen import RewardPolicy, RewardPulses
from alhazen.config.models import EyeTrackerConfig
from alhazen.devices.eyetracker.eyelink import EyeLinkTracker
from alhazen.devices.reward import SimulatedReward
from alhazen.errors import RewardLatchedError, SessionError
from alhazen.testing import FakeClock
from support import SCREEN, FakeDisplay, SessionHarness

TARGET_PAY = RewardPulses(n_pulses=1, pulse_ms=100, inter_pulse_ms=0)
TARGET_POLICY = RewardPolicy(on_calibration_target=TARGET_PAY)


def hooked(fake_pylink, **cfg: Any) -> tuple[EyeLinkTracker, FakeEyeLink, list[tuple[int, Any]]]:  # noqa: F811
    """A tracker whose hook records each index with the target then up at
    the tracker (None: none) and whether it was still in its calibration."""
    tracker, connection, _ = configured(fake_pylink, **{"calibration_type": "HV5", **cfg})
    told: list[tuple[int, Any]] = []
    tracker.set_calibration_target_hook(
        lambda index: told.append((index, connection.up, connection.mode == CALIBRATE))
    )
    return tracker, connection, told


def indices(told: list[tuple[int, Any]]) -> list[int]:
    return [index for index, *_ in told]


class TestWhatIsCountedAsTaken:
    @pytest.mark.parametrize("advance", ["manual", "auto"])
    def test_five_targets_are_told_once_each_as_the_walk_goes(
        self,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
        advance,
    ):
        tracker, connection, told = hooked(fake_pylink, calibration_advance=advance)
        if advance == "manual":
            connection.on_turn = take_each_target(fake_psychopy.pressed)
        result = tracker.calibrate()
        assert result.ok is True
        # Target k is told while target k+1 is up, the last with the result
        # and before the tracker has left its calibration: none is held back.
        assert told == [
            (1, 1, True),
            (2, 2, True),
            (3, 3, True),
            (4, 4, True),
            (5, None, True),
        ]

    @pytest.mark.parametrize("advance", ["manual", "auto"])
    def test_a_tracker_that_gives_no_code_and_a_good_text(
        self,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
        advance,
    ):
        # EyeLink CL 4.594 with PyLink 2.2.596: NO_REPLY (1000) throughout,
        # and the text "calibration_result: 0".
        tracker, connection, told = hooked(fake_pylink, calibration_advance=advance)
        connection.text_only = True
        if advance == "manual":
            connection.on_turn = take_each_target(fake_psychopy.pressed)
        result = tracker.calibrate()
        assert result.ok is True and result.host_calibration.no_reply
        assert indices(told) == [1, 2, 3, 4, 5]

    def test_no_code_and_a_failure_text_leaves_the_last_uncounted(
        self,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
    ):
        tracker, connection, told = hooked(fake_pylink, calibration_advance="auto")
        connection.text_only, connection.result_message = True, "calibration_result: -1"
        assert tracker.calibrate().ok is False
        assert indices(told) == [1, 2, 3, 4]

    @pytest.mark.parametrize("code", [-1, 1])
    def test_a_failure_code_leaves_the_last_uncounted(self, fake_pylink, fake_psychopy, code):  # noqa: F811
        tracker, connection, told = hooked(fake_pylink, calibration_advance="auto")
        connection.result_code, connection.result_message = code, "calibration_result: 0"
        assert tracker.calibrate().ok is False
        assert indices(told) == [1, 2, 3, 4]

    def test_no_code_and_no_text_counts_the_last_once_the_fit_is_made(
        self,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
    ):
        # Nothing to read during the walk; the fit alhazen accepted and the
        # tracker left stands (eyelink_result.py), and the last target with it.
        tracker, connection, told = hooked(fake_pylink, calibration_advance="auto")
        connection.text_only, connection.result_message = True, ""
        assert tracker.calibrate().ok is True
        assert told[:4] == [(1, 1, True), (2, 2, True), (3, 3, True), (4, 4, True)]
        # The last is told when doTrackerSetup() has returned, not before.
        assert told[4] == (5, None, False)

    @pytest.mark.parametrize("advance", ["manual", "auto"])
    def test_a_repeat_calibration_that_leaves_the_same_text_counts_all_five(
        self,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
        advance,
    ):
        # EyeLink CL 4.594: no code, and every good fit leaves the same
        # "calibration_result: 0", so a recalibration has no new result to
        # read. Its last target is counted on the fit being made.
        tracker, connection, told = hooked(fake_pylink, calibration_advance=advance)
        connection.text_only = True
        if advance == "manual":
            connection.on_turn = take_each_target(fake_psychopy.pressed)
        for _ in range(3):
            assert tracker.calibrate().ok is True
        assert indices(told) == [1, 2, 3, 4, 5] * 3
        # The first walk's last target on its new text, inside the
        # calibration; the repeats' once the setup has closed.
        assert [in_calibration for index, _, in_calibration in told if index == 5] == [
            True,
            False,
            False,
        ]

    def test_a_good_result_and_the_fit_count_the_last_target_once(
        self,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
    ):
        tracker, _, told = hooked(fake_pylink, calibration_advance="auto")
        result = tracker.calibrate()
        assert result.ok is True and "fit accepted" in result.note
        assert [entry for entry in told if entry[0] == 5] == [(5, None, True)]

    def test_a_fit_and_then_a_failure_text_leaves_the_last_uncounted(
        self,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
    ):
        # Nothing new during the walk, the fit accepted, and the failure
        # text there when the setup has closed.
        tracker, connection, told = hooked(fake_pylink, calibration_advance="auto")
        connection.text_only, connection.result_message = True, ""
        setup = connection.doTrackerSetup

        def setup_then_text() -> None:
            setup()
            connection.held = (NO_REPLY, "calibration_result: -1")

        connection.doTrackerSetup = setup_then_text
        result = tracker.calibrate()
        assert result.ok is False and "fit accepted, but the tracker reports" in result.note
        assert indices(told) == [1, 2, 3, 4]

    def test_a_fit_and_then_a_failure_code_leaves_the_last_uncounted(
        self,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
    ):
        tracker, connection, told = hooked(fake_pylink, calibration_advance="auto")
        connection.text_only, connection.result_message = True, ""
        setup = connection.doTrackerSetup

        def setup_then_code() -> None:
            setup()
            connection.held = (-1, "")

        connection.doTrackerSetup = setup_then_code
        assert tracker.calibrate().ok is False
        assert indices(told) == [1, 2, 3, 4]

    def test_a_fit_discarded_counts_no_last_target(self, fake_pylink, fake_psychopy):  # noqa: F811
        # All five shown and taken down, and the walk abandoned at its
        # result instead of the fit being accepted.
        tracker, connection, told = hooked(fake_pylink, calibration_advance="auto")
        connection.text_only, connection.result_message = True, ""

        def on_turn(host: FakeEyeLink, turn: int) -> None:
            if host.taken == 5 and "escape" not in fake_psychopy.pressed:
                fake_psychopy.pressed.append("escape")

        connection.on_turn = on_turn
        result = tracker.calibrate()
        assert result.aborted and "after 5 of 5 targets" in result.note
        assert indices(told) == [1, 2, 3, 4]

    def test_each_walk_counts_its_own_targets(self, fake_pylink, fake_psychopy):  # noqa: F811
        tracker, _, told = hooked(fake_pylink, calibration_advance="auto")
        tracker.calibrate()
        tracker.calibrate()
        assert indices(told) == [1, 2, 3, 4, 5] * 2

    def test_a_position_shown_again_is_not_counted_again(self, fake_pylink, fake_psychopy):  # noqa: F811
        tracker, connection, told = hooked(fake_pylink)
        connection.repeats_first_target = True
        connection.on_turn = take_each_target(fake_psychopy.pressed)
        assert tracker.calibrate().ok is True
        assert indices(told) == [1, 2, 3, 4, 5]

    def test_back_and_the_target_taken_again_count_once(self, fake_pylink, fake_psychopy):  # noqa: F811
        tracker, connection, told = hooked(fake_pylink)
        script = iter(["space", "space", "backspace", "space", "backspace", *["space"] * 5])
        seen: list[Any] = [None]

        def on_turn(host: FakeEyeLink, turn: int) -> None:
            now = (host.up, host.taken) if host.mode == CALIBRATE else None
            if now is not None and host.up is not None and now != seen[0]:
                fake_psychopy.pressed.append(next(script))
            seen[0] = now

        connection.on_turn = on_turn
        assert tracker.calibrate().ok is True
        assert indices(told) == [1, 2, 3, 4, 5]

    def test_space_the_tracker_does_not_take_counts_nothing(self, fake_pylink, fake_psychopy):  # noqa: F811
        tracker, connection, told = hooked(fake_pylink)
        connection.no_eye = True

        def on_turn(host: FakeEyeLink, turn: int) -> None:
            if turn in (5, 10, 15):
                fake_psychopy.pressed.append("space")
            if turn == 100:
                fake_psychopy.pressed.append("escape")

        connection.on_turn = on_turn
        assert tracker.calibrate().aborted
        assert told == []

    def test_a_target_redrawn_or_erased_and_drawn_again_counts_nothing(
        self,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
    ):
        tracker, connection, told = hooked(fake_pylink)

        def on_turn(host: FakeEyeLink, turn: int) -> None:
            if host.mode == CALIBRATE and host.up == 0:
                if turn % 2:
                    host.graphics.erase_cal_target()
                host._show(0)
            if turn == 100:
                fake_psychopy.pressed.append("escape")

        connection.on_turn = on_turn
        assert tracker.calibrate().aborted
        assert told == []

    def test_a_cleared_display_between_targets_counts_nothing(self, fake_pylink, fake_psychopy):  # noqa: F811
        # Not what pylink's loop does between targets; if a tracker did,
        # nothing would say a target was taken, and none is counted.
        tracker, connection, told = hooked(fake_pylink, calibration_advance="auto")
        erase = connection.graphics.erase_cal_target
        connection.graphics.erase_cal_target = lambda: (
            erase(),
            connection.graphics.clear_cal_display(),
        )
        assert tracker.calibrate().ok is True
        assert told == []

    def test_an_abandoned_walk_counts_only_what_the_tracker_went_on_from(
        self,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
    ):
        tracker, connection, told = hooked(fake_pylink)
        script = iter(["space", "space", "escape"])
        seen: list[Any] = [None]

        def on_turn(host: FakeEyeLink, turn: int) -> None:
            if host.mode == CALIBRATE and host.up is not None and host.up != seen[0]:
                fake_psychopy.pressed.append(next(script))
            seen[0] = host.up if host.mode == CALIBRATE else None

        connection.on_turn = on_turn
        assert tracker.calibrate().aborted
        # The third target was up when it was abandoned: not counted.
        assert indices(told) == [1, 2]

    def test_the_tracker_leaving_after_the_last_erase_counts_no_last_target(
        self,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
    ):
        tracker, connection, told = hooked(fake_pylink, calibration_advance="auto")
        connection.leaves_after = 5
        assert tracker.calibrate().ok is not True
        assert indices(told) == [1, 2, 3, 4]

    def test_a_lost_link_counts_only_what_came_before(self, fake_pylink, fake_psychopy):  # noqa: F811
        tracker, connection, told = hooked(fake_pylink, calibration_advance="auto")
        connection.link_dies_after = 3
        assert tracker.calibrate().ok is False
        assert indices(told) == [1, 2]

    def test_the_camera_section_discards_the_walk_and_the_next_counts_anew(
        self,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
    ):
        told: list[int] = []
        section = TestTheCameraSection()
        tracker, connection, _ = section.run(
            fake_pylink,
            fake_psychopy,
            [(CALIBRATE, "image_request"), (MENU, "resume")],
            calibration_type="HV5",
        )
        tracker.set_calibration_target_hook(told.append)
        state = {"walk": 0, "was": MENU}

        def on_turn(host: FakeEyeLink, turn: int) -> None:
            if host.mode == CALIBRATE and state["was"] != CALIBRATE:
                state["walk"] += 1
            state["was"] = host.mode
            host.auto = state["walk"] == 2

        connection.on_turn = on_turn
        assert tracker.calibrate().ok is True
        assert state["walk"] == 2
        assert told == [1, 2, 3, 4, 5]

    def test_without_a_hook_the_calibration_is_what_it_was(self, fake_pylink, fake_psychopy):  # noqa: F811
        tracker, _, _ = configured(fake_pylink, calibration_advance="auto")
        assert tracker.calibrate().note.startswith("9 of 9 targets taken, fit accepted")


class TestAHookThatFails:
    def test_it_ends_the_calibration_and_is_raised_once_pylink_has_returned(
        self,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
    ):
        tracker, connection, _ = configured(
            fake_pylink, calibration_type="HV5", calibration_advance="auto"
        )
        told: list[int] = []
        inside: list[bool] = []
        setup = connection.doTrackerSetup

        def tracked_setup() -> None:
            inside.append(True)
            try:
                setup()  # raises nothing: the hook's error is not pylink's
            finally:
                inside.append(False)

        connection.doTrackerSetup = tracked_setup

        def hook(index: int) -> None:
            told.append(index)
            if index == 2:
                raise ValueError("pump unplugged")

        tracker.set_calibration_target_hook(hook)
        with pytest.raises(ValueError, match="pump unplugged"):
            tracker.calibrate()
        # No target after the failure, none told twice, and the tracker's
        # calibration was ended rather than left running.
        assert told == [1, 2]
        assert inside == [True, False]
        assert connection.exits >= 1 and connection.mode == MENU

        # The next calibration starts clean, with whatever hook is set then.
        again: list[int] = []
        tracker.set_calibration_target_hook(again.append)
        assert tracker.calibrate().ok is True
        assert again == [1, 2, 3, 4, 5]

    def test_a_failure_at_the_last_target_is_raised_too(self, fake_pylink, fake_psychopy):  # noqa: F811
        tracker, _, _ = configured(fake_pylink, calibration_type="HV5", calibration_advance="auto")
        told: list[int] = []

        def hook(index: int) -> None:
            told.append(index)
            if index == 5:
                raise ValueError("pump unplugged")

        tracker.set_calibration_target_hook(hook)
        with pytest.raises(ValueError, match="pump unplugged"):
            tracker.calibrate()
        assert told == [1, 2, 3, 4, 5]


# ----------------------------------------------------------------------
# Through the session: the policy, the reward device and the event journal
# ----------------------------------------------------------------------


def eyelink_session(
    tmp_path,
    fake_pylink,  # noqa: F811
    *,
    reward: Any = "simulated",
    policy: RewardPolicy | None = TARGET_POLICY,
    **cfg: Any,
) -> tuple[SessionHarness, FakeEyeLink, Any]:
    """A session on the EyeLink backend, built as every session is: the
    runner gives the eye-tracker monitor its target payer, and the monitor
    gives the backend its hook for the length of a calibration."""
    config = EyeTrackerConfig(
        backend="eyelink",
        validate_after_calibration=False,
        **{"calibration_type": "HV5", "calibration_opens_camera": False, **cfg},
    )
    clock = FakeClock()
    display = FakeDisplay(clock, 1 / 60)
    # What the calibration graphics ask of a PsychoPy window.
    display.window.color = (0.0, 0.0, 0.0)
    display.window.flip = lambda: None
    tracker = EyeLinkTracker(config, display, SCREEN, clock)
    tracker.connect()
    tracker.configure(SCREEN, clock)
    (connection,) = fake_pylink.connections
    connection.clock = clock
    pump = SimulatedReward() if reward == "simulated" else reward
    harness = SessionHarness(
        tmp_path,
        tracker=tracker,
        clock=clock,
        display=display,
        reward=pump,
        reward_policy=policy,
        eyetracker_config=config,
    )
    return harness, connection, pump


def journal(harness: SessionHarness, *names: str) -> list[tuple[str, dict]]:
    return [(e.name, e.payload) for e in harness.collector.events if e.name in names]


REWARD_EVENTS = ("REWARD", "REWARD_FAILED", "REWARD_CANCELLED")


class TestTheSessionPaysEachTarget:
    @pytest.mark.parametrize("advance", ["manual", "auto"])
    @pytest.mark.parametrize("text_only", [True, False])
    def test_hv5_pays_five_calibration_rewards(
        self,
        tmp_path,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
        advance,
        text_only,
    ):
        harness, connection, pump = eyelink_session(
            tmp_path, fake_pylink, calibration_advance=advance, monocular=True, eye="left"
        )
        connection.text_only = text_only
        if advance == "manual":
            connection.on_turn = take_each_target(fake_psychopy.pressed)
        result = harness.eyetracker.calibrate()
        assert result.ok is True
        rows = journal(harness, *REWARD_EVENTS)
        assert [name for name, _ in rows] == ["REWARD"] * 5
        assert [(p["procedure"], p["target_index"]) for _, p in rows] == [
            ("calibration", i) for i in range(1, 6)
        ]
        assert all(p["pulses"] == TARGET_PAY.model_dump(mode="json") for _, p in rows)
        assert pump.deliveries == [TARGET_PAY] * 5
        # The same five rows are the recorder's, for the run's journal.
        recorded = [row for row in harness.recorder.events if row["event"] == "REWARD"]
        assert [json.loads(row["payload_json"])["target_index"] for row in recorded] == [
            1,
            2,
            3,
            4,
            5,
        ]
        # The hook is the session's for the calibration only.
        assert harness.tracker._on_calibration_target is None

    def test_each_reward_is_delivered_before_the_next_target_is_taken(
        self,
        tmp_path,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
    ):
        harness, connection, pump = eyelink_session(
            tmp_path, fake_pylink, calibration_advance="auto"
        )
        paid_at_taken: list[int] = []
        connection.on_turn = lambda host, turn: paid_at_taken.append(
            (host.taken, len(pump.deliveries))
        )
        harness.eyetracker.calibrate()
        # At every turn of pylink's loop all but the newest taken are paid.
        assert all(paid >= taken - 1 for taken, paid in paid_at_taken)
        assert len(pump.deliveries) == 5

    def test_a_second_calibration_pays_again_and_a_failed_fit_withholds_the_last(
        self,
        tmp_path,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
    ):
        harness, connection, pump = eyelink_session(
            tmp_path, fake_pylink, calibration_advance="auto"
        )
        harness.eyetracker.calibrate()
        connection.result_code, connection.result_message = -1, "calibration_result: -1"
        assert harness.eyetracker.calibrate().ok is False
        rows = journal(harness, "REWARD")
        assert [p["target_index"] for _, p in rows] == [1, 2, 3, 4, 5, 1, 2, 3, 4]

    def test_recalibrations_that_leave_the_same_text_each_pay_five(
        self,
        tmp_path,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
    ):
        # The rig's case: CL 4.594, no code, "calibration_result: 0" after
        # every good fit, and the operator calibrating again and again.
        harness, connection, pump = eyelink_session(
            tmp_path, fake_pylink, calibration_advance="auto", monocular=True, eye="left"
        )
        connection.text_only = True
        for _ in range(3):
            assert harness.eyetracker.calibrate().ok is True
        rows = journal(harness, *REWARD_EVENTS)
        assert [(name, p["target_index"]) for name, p in rows] == [
            ("REWARD", i) for i in range(1, 6)
        ] * 3
        assert pump.deliveries == [TARGET_PAY] * 15

    def test_a_pump_that_fails_at_the_last_target_of_a_repeat_stops_the_session(
        self,
        tmp_path,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
    ):
        class Broken(SimulatedReward):
            def deliver(self, pulses: Any) -> None:
                self.deliveries.append(pulses)
                if len(self.deliveries) == 10:
                    raise RuntimeError("pump unplugged")

        harness, connection, pump = eyelink_session(
            tmp_path, fake_pylink, reward=Broken(), calibration_advance="auto"
        )
        connection.text_only = True
        harness.eyetracker.calibrate()
        with pytest.raises(SessionError, match="calibration target 5.*Check the pump"):
            harness.eyetracker.calibrate()
        assert [name for name, _ in journal(harness, *REWARD_EVENTS)] == [
            *["REWARD"] * 9,
            "REWARD_FAILED",
        ]
        assert len(pump.deliveries) == 10
        assert harness.tracker._on_calibration_target is None

    def test_a_policy_without_a_target_reward_pays_nothing(
        self,
        tmp_path,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
    ):
        harness, _, pump = eyelink_session(
            tmp_path,
            fake_pylink,
            policy=RewardPolicy(by_outcome={"COMPLETED": TARGET_PAY}),
            calibration_advance="auto",
        )
        assert harness.eyetracker.calibrate().ok is True
        assert journal(harness, *REWARD_EVENTS) == [] and pump.deliveries == []

    def test_a_session_with_no_reward_line_pays_nothing(self, tmp_path, fake_pylink, fake_psychopy):  # noqa: F811
        # A human session: no line is opened, and no hook is installed.
        harness, _, _ = eyelink_session(
            tmp_path, fake_pylink, reward=None, policy=None, calibration_advance="auto"
        )
        installed: list[Any] = []
        set_hook = harness.tracker.set_calibration_target_hook
        harness.tracker.set_calibration_target_hook = lambda hook: (
            installed.append(hook),
            set_hook(hook),
        )
        assert harness.eyetracker.calibrate().ok is True
        assert journal(harness, *REWARD_EVENTS) == [] and installed == []

    def test_a_pump_that_fails_stops_the_walk_and_the_session_hears_it(
        self,
        tmp_path,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
    ):
        class Broken(SimulatedReward):
            def deliver(self, pulses: Any) -> None:
                self.deliveries.append(pulses)
                if len(self.deliveries) == 2:
                    raise RuntimeError("pump unplugged")

        harness, connection, pump = eyelink_session(
            tmp_path, fake_pylink, reward=Broken(), calibration_advance="auto"
        )
        with pytest.raises(SessionError, match="calibration target 2.*Check the pump"):
            harness.eyetracker.calibrate()
        rows = journal(harness, *REWARD_EVENTS)
        assert [(name, p["target_index"]) for name, p in rows] == [
            ("REWARD", 1),
            ("REWARD_FAILED", 2),
        ]
        # One attempt at the failed target, none after it, the tracker's
        # calibration ended and the hook taken back.
        assert len(pump.deliveries) == 2
        assert connection.exits >= 1 and connection.mode == MENU
        assert harness.tracker._on_calibration_target is None

    def test_a_latched_line_cancels_and_stops(self, tmp_path, fake_pylink, fake_psychopy):  # noqa: F811
        class Latched(SimulatedReward):
            def deliver(self, pulses: Any) -> None:
                self.deliveries.append(pulses)
                raise RewardLatchedError("the reward line is latched")

        harness, _, pump = eyelink_session(
            tmp_path, fake_pylink, reward=Latched(), calibration_advance="auto"
        )
        with pytest.raises(SessionError, match="Reward refused during calibration target 1"):
            harness.eyetracker.calibrate()
        assert [name for name, _ in journal(harness, *REWARD_EVENTS)] == ["REWARD_CANCELLED"]
        assert len(pump.deliveries) == 1
