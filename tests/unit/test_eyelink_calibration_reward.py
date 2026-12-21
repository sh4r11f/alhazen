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
from alhazen.devices.eyetracker.protocol import AcceptPays
from alhazen.devices.reward import SimulatedReward
from alhazen.errors import RewardLatchedError, SessionError
from alhazen.testing import FakeClock
from support import SCREEN, FakeDisplay, SessionHarness

TARGET_PAY = RewardPulses(n_pulses=1, pulse_ms=100, inter_pulse_ms=0)
TARGET_POLICY = RewardPolicy(on_calibration_target=TARGET_PAY)
MEASURED_POLICY = RewardPolicy(on_calibration_target=TARGET_PAY, accept_pays="measured")


def hooked(
    fake_pylink,  # noqa: F811
    accept_pays: str = "press",
    **cfg: Any,
) -> tuple[EyeLinkTracker, FakeEyeLink, list[tuple[int, Any]]]:
    """A tracker whose hook records each index with the target then up at
    the tracker (None: none) and whether it was still in its calibration."""
    tracker, connection, _ = configured(fake_pylink, **{"calibration_type": "HV5", **cfg})
    tracker.set_calibration_accept_pays(accept_pays)
    told: list[tuple[int, Any]] = []
    tracker.set_calibration_target_hook(
        lambda index, how: told.append((index, connection.up, connection.mode == CALIBRATE))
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
        if advance == "manual":
            # Each is told as its SPACE goes to the tracker, while it is
            # still up, and not again when the tracker is seen to have
            # taken it.
            assert told == [(k, k - 1, True) for k in range(1, 6)]
            return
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
        # calibration; the repeats' once the setup has closed. A target
        # accepted by SPACE is told at the press, inside the calibration.
        assert [in_calibration for index, _, in_calibration in told if index == 5] == (
            [True, True, True] if advance == "manual" else [True, False, False]
        )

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

    def test_space_the_tracker_does_not_take_is_told_once_as_the_experimenters(
        self,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
    ):
        # The accept is the experimenter's judgement that the eye is on the
        # target, and is paid at the press whatever the tracker makes of the
        # key; pressing again for the same target tells nothing more.
        tracker, connection, told = hooked(fake_pylink)
        connection.no_eye = True

        def on_turn(host: FakeEyeLink, turn: int) -> None:
            if turn in (5, 10, 15):
                fake_psychopy.pressed.append("space")
            if turn == 100:
                fake_psychopy.pressed.append("escape")

        connection.on_turn = on_turn
        assert tracker.calibrate().aborted
        assert told == [(1, 0, True)]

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
        tracker.set_calibration_target_hook(lambda index, how: told.append(index))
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

        def hook(index: int, how: str) -> None:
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
        tracker.set_calibration_target_hook(lambda index, how: again.append(index))
        assert tracker.calibrate().ok is True
        assert again == [1, 2, 3, 4, 5]

    def test_a_failure_at_the_last_target_is_raised_too(self, fake_pylink, fake_psychopy):  # noqa: F811
        tracker, _, _ = configured(fake_pylink, calibration_type="HV5", calibration_advance="auto")
        told: list[int] = []

        def hook(index: int, how: str) -> None:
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


# ----------------------------------------------------------------------
# An accept is paid as it is sent to the tracker, and not again
# ----------------------------------------------------------------------


def hows(
    fake_pylink,  # noqa: F811
    accept_pays: AcceptPays | None = "press",
    **cfg: Any,
) -> tuple[EyeLinkTracker, FakeEyeLink, list[tuple[int, str]]]:
    tracker, connection, _ = configured(fake_pylink, **{"calibration_type": "HV5", **cfg})
    if accept_pays is not None:
        tracker.set_calibration_accept_pays(accept_pays)
    told: list[tuple[int, str]] = []
    tracker.set_calibration_target_hook(lambda index, how: told.append((index, how)))
    return tracker, connection, told


class TestSpaceIsPaidAtThePress:
    def test_each_accept_is_told_as_manual_sent_and_the_inference_adds_nothing(
        self,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
    ):
        tracker, connection, told = hows(fake_pylink)
        connection.on_turn = take_each_target(fake_psychopy.pressed)
        assert tracker.calibrate().ok is True
        # Five targets, five tellings: the tracker going on from each (the
        # inferred acceptance) does not tell it a second time.
        assert told == [(i, "manual_sent") for i in range(1, 6)]

    def test_the_trackers_own_routine_is_told_as_auto(self, fake_pylink, fake_psychopy):  # noqa: F811
        tracker, _, told = hows(fake_pylink, calibration_advance="auto")
        assert tracker.calibrate().ok is True
        assert told == [(i, "auto") for i in range(1, 6)]

    def test_space_during_the_trackers_routine_is_the_experimenters_for_that_target(
        self,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
    ):
        tracker, connection, told = hows(fake_pylink, calibration_advance="auto")
        pressed = [False]

        def on_turn(host: FakeEyeLink, turn: int) -> None:
            if host.mode == CALIBRATE and host.up == 2 and not pressed[0]:
                pressed[0] = True
                fake_psychopy.pressed.append("space")

        connection.on_turn = on_turn
        assert tracker.calibrate().ok is True
        assert sorted(index for index, _ in told) == [1, 2, 3, 4, 5]
        assert dict(told)[3] == "manual_sent"
        assert {how for index, how in told if index != 3} == {"auto"}

    def test_a_second_walk_tells_its_own_targets(self, fake_pylink, fake_psychopy):  # noqa: F811
        tracker, connection, told = hows(fake_pylink)
        connection.on_turn = take_each_target(fake_psychopy.pressed)
        assert tracker.calibrate().ok is True
        connection.on_turn = take_each_target(fake_psychopy.pressed)
        assert tracker.calibrate().ok is True
        assert told == [(i, "manual_sent") for i in range(1, 6)] * 2

    @pytest.mark.parametrize(("advance", "how"), [("manual", "manual_sent"), ("auto", "auto")])
    def test_the_session_pays_five_rewards_and_says_how_each_was_accepted(
        self,
        tmp_path,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
        advance,
        how,
    ):
        harness, connection, pump = eyelink_session(
            tmp_path, fake_pylink, calibration_advance=advance
        )
        if advance == "manual":
            connection.on_turn = take_each_target(fake_psychopy.pressed)
        assert harness.eyetracker.calibrate().ok is True
        rows = journal(harness, *REWARD_EVENTS)
        assert [(name, p["procedure"], p["target_index"], p["accepted"]) for name, p in rows] == [
            ("REWARD", "calibration", i, how) for i in range(1, 6)
        ]
        assert {p["accept_pays"] for _, p in rows} == {"press"}
        # Paid once each: the SPACE's pay and the inferred pay are one.
        assert pump.deliveries == [TARGET_PAY] * 5

    def test_the_manual_reward_is_delivered_while_its_target_is_still_up(
        self,
        tmp_path,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
    ):
        harness, connection, pump = eyelink_session(tmp_path, fake_pylink)
        press = take_each_target(fake_psychopy.pressed)
        seen: list[tuple[int, int]] = []

        def on_turn(host: FakeEyeLink, turn: int) -> None:
            seen.append((host.taken, len(pump.deliveries)))
            press(host, turn)

        connection.on_turn = on_turn
        harness.eyetracker.calibrate()
        # Never behind the tracker: a target the tracker has taken was paid
        # no later than the turn that sent its SPACE.
        assert all(paid >= taken for taken, paid in seen)
        assert len(pump.deliveries) == 5

    def test_a_pump_that_fails_at_a_press_stops_the_walk(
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

        harness, connection, pump = eyelink_session(tmp_path, fake_pylink, reward=Broken())
        connection.on_turn = take_each_target(fake_psychopy.pressed)
        with pytest.raises(SessionError, match="calibration target 2.*Check the pump"):
            harness.eyetracker.calibrate()
        rows = journal(harness, *REWARD_EVENTS)
        assert [(name, p["target_index"], p["accepted"]) for name, p in rows] == [
            ("REWARD", 1, "manual_sent"),
            ("REWARD_FAILED", 2, "manual_sent"),
        ]
        assert len(pump.deliveries) == 2


class TestAnAcceptSentIsNotATargetTaken:
    """The Host PC acknowledges no key: what is paid at SPACE is the
    experimenter's judgement, recorded as ``manual_sent``, and only a key
    that goes to the tracker for a target that is up."""

    def test_a_space_the_tracker_does_not_act_on_is_paid_once_and_said_to_be_only_sent(
        self,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
        caplog,
    ):
        tracker, connection, told = hows(fake_pylink)
        connection.no_eye = True  # the tracker takes nothing
        presses = [0]

        def on_turn(host: FakeEyeLink, turn: int) -> None:
            if host.mode == CALIBRATE and host.up == 0 and presses[0] < 3:
                presses[0] += 1
                fake_psychopy.pressed.append("space")
            elif presses[0] == 3:
                presses[0] += 1
                fake_psychopy.pressed.append("escape")

        connection.on_turn = on_turn
        with caplog.at_level("INFO"):
            tracker.calibrate()
        # Three SPACEs reached the tracker; the target was told once.
        assert told == [(1, "manual_sent")]
        sent = [r.getMessage() for r in caplog.records if "accept sent for target" in r.message]
        assert len(sent) == 1 and "has not been seen to take the target" in sent[0]
        # Nothing says the tracker took it.
        assert not [r for r in caplog.records if "counted as taken" in r.getMessage()]

    def test_the_trackers_taking_is_logged_apart_from_the_accept_sent(
        self,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
        caplog,
    ):
        tracker, connection, told = hows(fake_pylink)
        connection.on_turn = take_each_target(fake_psychopy.pressed)
        with caplog.at_level("INFO"):
            assert tracker.calibrate().ok is True
        messages = [r.getMessage() for r in caplog.records]
        assert sum("accept sent for target" in m for m in messages) == 5
        assert sum("counted as taken (inferred" in m for m in messages) == 5
        assert told == [(i, "manual_sent") for i in range(1, 6)]

    def test_an_accept_with_no_target_up_is_not_paid(self):
        from alhazen.devices.eyetracker.eyelink_drive import (
            RESUME,
            CalibrationDrive,
            TrackerSays,
        )

        drive = CalibrationDrive(5, "manual", FakeClock())
        drive.step(TrackerSays(calibrating=False), [])
        assert drive.step(TrackerSays(calibrating=True), [RESUME]) == []
        assert drive.take_asked() == []

    def test_an_accept_that_was_not_sent_is_not_paid(
        self,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
        caplog,
    ):
        class Drive:
            walks = 1

            def take_new_pictures(self) -> int:
                return 0

            def take_asked(self) -> list[int]:
                return [1]

            def take_accepted(self) -> list[int]:
                return []

        tracker, _, told = hows(fake_pylink)
        with caplog.at_level("WARNING"):
            tracker._report_accepted(Drive(), [])  # the step sent no key
        assert told == []
        assert "was not sent to the tracker; nothing is paid" in caplog.text
        # The same accept, sent: paid.
        tracker._report_accepted(Drive(), ["space"])
        assert told == [(1, "manual_sent")]

    def test_the_reward_event_says_sent_not_accepted(
        self,
        tmp_path,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
    ):
        harness, connection, pump = eyelink_session(tmp_path, fake_pylink)
        connection.no_eye = True
        state = [0]

        def on_turn(host: FakeEyeLink, turn: int) -> None:
            if host.mode == CALIBRATE and host.up == 0 and state[0] < 2:
                state[0] += 1
                fake_psychopy.pressed.append("space")
            elif state[0] == 2:
                state[0] += 1
                fake_psychopy.pressed.append("escape")

        connection.on_turn = on_turn
        harness.eyetracker.calibrate()
        rows = journal(harness, *REWARD_EVENTS)
        assert [(name, p["target_index"], p["accepted"]) for name, p in rows] == [
            ("REWARD", 1, "manual_sent")
        ]
        assert pump.deliveries == [TARGET_PAY]


class TestTheDriveTakesANewPictureAndNoSkip:
    def test_new_picture_sends_the_tracker_nothing(self):
        from alhazen.devices.eyetracker.eyelink_drive import (
            COMMANDS,
            NEW_PICTURE,
            CalibrationDrive,
            TrackerSays,
        )

        assert NEW_PICTURE in COMMANDS and "skip_target" not in COMMANDS
        drive = CalibrationDrive(5, "manual", FakeClock())
        assert drive.step(TrackerSays(calibrating=False), []) == ["c"]
        drive.step(TrackerSays(calibrating=True), [])
        # No target up yet: the command is not offered and does nothing.
        walking = TrackerSays(calibrating=True)
        assert NEW_PICTURE not in drive.accepts(walking)
        drive.target((0.0, 0.0))
        assert NEW_PICTURE in drive.accepts(walking)
        assert drive.step(walking, [NEW_PICTURE, NEW_PICTURE]) == []
        assert drive.take_new_pictures() == 2 and drive.take_new_pictures() == 0
        assert drive.take_asked() == [] and drive.take_accepted() == []

    def test_n_puts_a_new_picture_on_the_target_and_takes_nothing(
        self,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
    ):
        tracker, connection, told = hows(fake_pylink)
        swaps: list[int | None] = []
        tracker._graphics.new_target_picture = lambda: swaps.append(connection.up) or True
        press = take_each_target(fake_psychopy.pressed)
        asked = [False]

        def on_turn(host: FakeEyeLink, turn: int) -> None:
            if host.mode == CALIBRATE and host.up == 0 and not asked[0]:
                asked[0] = True
                fake_psychopy.pressed.append("n")
                return
            press(host, turn)

        connection.on_turn = on_turn
        assert tracker.calibrate().ok is True
        assert swaps == [0]
        # The Host heard nothing of it: its five SPACEs, and no other key.
        assert [key for mode, key in connection.keys_received if mode == "calibration"][:5] == [
            32
        ] * 5
        assert told == [(i, "manual_sent") for i in range(1, 6)]


class TestAWalkStartedOverPaysAgain:
    def test_targets_told_in_a_walk_left_for_the_camera_are_told_in_the_next(
        self,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
    ):
        class Drive:
            walks = 1
            asked: list[int] = []
            taken: list[int] = []

            def take_new_pictures(self) -> int:
                return 0

            def take_asked(self) -> list[int]:
                asked, self.asked = self.asked, []
                return asked

            def take_accepted(self) -> list[int]:
                taken, self.taken = self.taken, []
                return taken

        tracker, _, told = hows(fake_pylink)
        drive = Drive()
        drive.asked, drive.taken = [1, 2], [1]
        tracker._report_accepted(drive, ["space"])
        assert told == [(1, "manual_sent"), (2, "manual_sent")]
        # The same walk: neither is told again. A walk started over: both are.
        drive.taken = [2]
        tracker._report_accepted(drive, [])
        assert len(told) == 2
        drive.walks, drive.asked = 2, [1]
        tracker._report_accepted(drive, ["space"])
        drive.taken = [1, 2]
        tracker._report_accepted(drive, [])
        assert told[2:] == [(1, "manual_sent"), (2, "auto")]


# The default: an accept is paid when the tracker is inferred to have taken it
# ----------------------------------------------------------------------


class TestAnAcceptPaidWhenMeasured:
    """``accept_pays: measured``: SPACE goes to the tracker and pays
    nothing; the target is paid when the tracker is inferred to have taken
    it, as before accepts were paid at the press."""

    def test_a_tracker_without_a_mode_reports_measured_accepts(self, fake_pylink, fake_psychopy):  # noqa: F811
        tracker, connection, told = hows(fake_pylink, accept_pays=None)
        connection.on_turn = take_each_target(fake_psychopy.pressed)
        assert tracker.calibrate().ok is True
        assert told == [(i, "manual") for i in range(1, 6)]

    def test_each_target_is_told_once_the_tracker_has_gone_on_from_it(
        self,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
    ):
        tracker, connection, told = hooked(fake_pylink, accept_pays="measured")
        connection.on_turn = take_each_target(fake_psychopy.pressed)
        assert tracker.calibrate().ok is True
        # Target k is told while target k+1 is up, the last with the result:
        # not at its SPACE, when it was itself still up.
        assert told == [(1, 1, True), (2, 2, True), (3, 3, True), (4, 4, True), (5, None, True)]

    def test_it_is_told_as_the_experimenters_and_never_as_only_sent(
        self,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
        caplog,
    ):
        tracker, connection, told = hows(fake_pylink, accept_pays="measured")
        connection.on_turn = take_each_target(fake_psychopy.pressed)
        with caplog.at_level("INFO"):
            assert tracker.calibrate().ok is True
        assert told == [(i, "manual") for i in range(1, 6)]
        assert not [r for r in caplog.records if "accept sent for target" in r.getMessage()]

    def test_the_trackers_own_routine_is_told_as_auto(self, fake_pylink, fake_psychopy):  # noqa: F811
        tracker, _, told = hows(fake_pylink, accept_pays="measured", calibration_advance="auto")
        assert tracker.calibrate().ok is True
        assert told == [(i, "auto") for i in range(1, 6)]

    def test_a_space_the_tracker_does_not_act_on_is_not_paid(
        self,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
    ):
        tracker, connection, told = hows(fake_pylink, accept_pays="measured")
        connection.no_eye = True  # the tracker takes nothing
        presses = [0]

        def on_turn(host: FakeEyeLink, turn: int) -> None:
            if host.mode == CALIBRATE and host.up == 0 and presses[0] < 3:
                presses[0] += 1
                fake_psychopy.pressed.append("space")
            elif presses[0] == 3:
                presses[0] += 1
                fake_psychopy.pressed.append("escape")

        connection.on_turn = on_turn
        tracker.calibrate()
        assert told == []

    def test_the_session_pays_five_rewards_after_the_press_and_records_the_mode(
        self,
        tmp_path,
        fake_pylink,  # noqa: F811
        fake_psychopy,  # noqa: F811
    ):
        harness, connection, pump = eyelink_session(tmp_path, fake_pylink, policy=MEASURED_POLICY)
        connection.on_turn = take_each_target(fake_psychopy.pressed)
        assert harness.eyetracker.calibrate().ok is True
        rows = journal(harness, *REWARD_EVENTS)
        assert [
            (name, p["procedure"], p["target_index"], p["accepted"], p["accept_pays"])
            for name, p in rows
        ] == [("REWARD", "calibration", i, "manual", "measured") for i in range(1, 6)]
        assert pump.deliveries == [TARGET_PAY] * 5
