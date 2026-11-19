"""The automated calibration routine: a target is accepted, and the next one
shown, once the eye has stayed on it for the rig's
``calibration_auto_fixation_ms`` (500 ms unless the rig config says
otherwise). The operator chooses it on the live monitor — before a calibration
or while one runs — and every key of the manual walk still works in it: SPACE
takes the target now, BACKSPACE goes back one, the pause key stops.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from test_calibration_targets import SCREEN, WalkDisplay, walk, walk_sdk  # noqa: F401
from test_eyetracker_procedures import Rig
from test_mouse_sim_calibration import mouse_sdk  # noqa: F401
from test_session_eyetracker import IrisTracker, session  # noqa: F401

from alhazen.config.models import EyeTrackerConfig
from alhazen.devices.eyetracker.mouse_sim import MouseSimTracker
from alhazen.devices.eyetracker.procedures import DEFAULT_TIMING
from alhazen.devices.eyetracker.viewpixx import calibration_targets
from alhazen.testing import FakeClock

GRID = calibration_targets("HV5", SCREEN, 0.6)


def mouse(sdk, *, keys, advance="auto", on_progress=None, commands=None, **cfg):
    """The mouse's calibration walk with ``cfg`` on top of an HV5 rig."""
    clock = FakeClock()
    display = WalkDisplay(clock, 60.0)
    sdk.state.clock, sdk.state.window = clock, display.window
    sdk.state.schedule = list(keys)
    config = EyeTrackerConfig(
        backend="mouse_sim", calibration_type="HV5", calibration_advance=advance, **cfg
    )
    tracker = MouseSimTracker(display, SCREEN, clock, config)
    tracker.configure(SCREEN, clock)
    if on_progress is not None:
        tracker.set_progress_hook(lambda stage, detail: on_progress(tracker, stage, detail))
    if commands is not None:
        tracker.set_command_source(commands)
    return tracker.calibrate()


def gaps(result) -> list[float]:
    times = [shown.t for shown in result.shown]
    return [b - a for a, b in zip(times, times[1:], strict=False)]


START = (0.05, "space")
FAR = (300.0, "escape")  # never reached by a walk that finishes


class TestTheConfig:
    def test_the_fixation_time_is_500_ms_unless_the_rig_says_otherwise(self):
        cfg = EyeTrackerConfig(backend="mouse_sim")
        assert cfg.calibration_auto_fixation_ms == 500
        assert cfg.calibration_auto_settle_ms == 500
        assert (
            EyeTrackerConfig(
                backend="mouse_sim", calibration_auto_fixation_ms=250
            ).calibration_auto_fixation_ms
            == 250
        )

    @pytest.mark.parametrize(
        "bad",
        [
            {"calibration_auto_fixation_ms": 0},
            # Shorter than a few frames: no window of gaze could ever fill it.
            {"calibration_auto_fixation_ms": 10},
            # Longer than a walk waits for a target: every one would be missed.
            {"calibration_auto_fixation_ms": 15000},
            {"calibration_auto_fixation_ms": float("inf")},
            {"calibration_auto_settle_ms": -1},
            {"calibration_auto_settle_ms": 5000},
        ],
    )
    def test_a_time_that_cannot_be_waited_is_refused(self, bad):
        with pytest.raises(ValidationError):
            EyeTrackerConfig(backend="mouse_sim", **bad)


class TestTheAutomatedWalk:
    def test_each_target_moves_on_after_the_default_settle_and_fixation(self, mouse_sdk):  # noqa: F811
        result = mouse(mouse_sdk, keys=[START, FAR])
        assert not result.aborted and len(result.shown) == 5
        # 0.5 s settle + 0.5 s fixation, to within the walk's refresh period.
        assert all(1.0 <= gap <= 1.25 for gap in gaps(result))

    def test_the_rig_config_sets_the_fixation_time(self, mouse_sdk):  # noqa: F811
        result = mouse(
            mouse_sdk,
            keys=[START, FAR],
            calibration_auto_fixation_ms=1500,
            calibration_auto_settle_ms=0,
        )
        assert len(result.shown) == 5
        assert all(1.5 <= gap <= 1.75 for gap in gaps(result))

    def test_backspace_goes_back_to_the_previous_target(self, mouse_sdk):  # noqa: F811
        # Target 1 is accepted by ~1.1 s; BACKSPACE during target 2.
        result = mouse(mouse_sdk, keys=[START, (1.5, "backspace"), FAR])
        assert not result.aborted
        assert [s.target_px for s in result.shown] == [GRID[0], GRID[1], GRID[0], *GRID[1:]]

    def test_space_takes_the_target_at_once(self, mouse_sdk):  # noqa: F811
        result = mouse(mouse_sdk, keys=[START, (0.3, "space"), FAR])
        assert gaps(result)[0] < 0.5

    @pytest.mark.parametrize(("key", "how"), [("p", "stopped"), ("escape", "aborted")])
    def test_the_pause_key_stops_the_walk(self, mouse_sdk, key, how):  # noqa: F811
        result = mouse(mouse_sdk, keys=[START, (1.5, key)])
        assert result.aborted and result.note.startswith(how)
        assert "target 2 of 5" in result.note

    def test_the_live_monitors_back_and_pause_work(self, mouse_sdk):  # noqa: F811
        pending = ["resume", "back", "pause"]
        on_target_2 = [False]

        def page(accepted):
            # Start at the guide; Back, then Pause, each once target 2 is up.
            ready = pending[:1] == ["resume"] or on_target_2[0]
            if not pending or not ready or pending[0] not in accepted:
                return []
            on_target_2[0] = False
            return [pending.pop(0)]

        def progress(_tracker, _stage, detail):
            on_target_2[0] = detail.startswith("target 2")

        result = mouse(mouse_sdk, keys=[FAR], commands=page, on_progress=progress)
        assert result.aborted and result.note == "stopped for the pause menu at target 2 of 5"
        assert [s.target_px for s in result.shown] == [GRID[0], GRID[1], GRID[0], GRID[1]]


class TestTheTrackPixxWalk:
    """The same keys in the TRACKPixx3's automated walk, the one a rig runs."""

    def test_it_finishes_by_itself(self, walk_sdk):  # noqa: F811
        result, _ = walk(walk_sdk, keys=[START, FAR], advance="auto")
        assert result.ok and len(walk_sdk.device.calibration_points) == 5
        assert all(1.0 <= gap <= 1.3 for gap in gaps(result))

    def test_backspace_goes_back_to_the_previous_target(self, walk_sdk):  # noqa: F811
        result, _ = walk(walk_sdk, keys=[START, (1.5, "backspace"), FAR], advance="auto")
        assert result.ok
        assert [s.target_px for s in result.shown] == [GRID[0], GRID[1], GRID[0], *GRID[1:]]

    def test_the_pause_key_stops_it_and_keeps_the_previous_calibration(self, walk_sdk):  # noqa: F811
        result, _ = walk(walk_sdk, keys=[START, (1.5, "p")], advance="auto")
        assert result.aborted and "stopped for the pause menu at target 2 of 5" in result.note
        assert not walk_sdk.device.finished_calibration


class TestChoosingTheRoutineDuringAWalk:
    def test_a_manual_walk_switched_to_automated_finishes_by_itself(self, mouse_sdk):  # noqa: F811
        def switch(tracker, _stage, detail):
            if detail.startswith("target 2"):
                tracker.set_calibration_advance("auto")

        # SPACE starts the walk and accepts target 1; nothing is pressed after.
        result = mouse(
            mouse_sdk, keys=[START, (0.8, "space"), FAR], advance="manual", on_progress=switch
        )
        assert not result.aborted and len(result.shown) == 5
        assert result.advance == "auto"

    def test_an_automated_walk_switched_to_manual_waits_for_the_key(self, mouse_sdk):  # noqa: F811
        def switch(tracker, _stage, detail):
            if detail.startswith("target 2"):
                tracker.set_calibration_advance("manual")

        result = mouse(mouse_sdk, keys=[START, (20.0, "p")], on_progress=switch)
        assert result.aborted and "target 2 of 5" in result.note

    def test_a_validation_follows_the_routine_as_it_changes(self):
        rig = Rig(calibration_type="HV5", calibration_advance="manual")
        routine = {"now": "manual"}
        # One manual accept, then the operator picks the automated routine.
        rig.experimenter.press(0.3, "space")

        def progress(_stage, detail):
            if detail.startswith("target 2"):
                routine["now"] = "auto"

        result = rig.validate(advance=lambda: routine["now"], progress=progress)
        assert len(result.targets) == 5 and result.accepted
        assert result.advance == "auto"

    def test_a_validations_window_is_the_rigs_fixation_time(self):
        quick = Rig(calibration_type="HV5", calibration_advance="auto")
        quick.validate(timing=DEFAULT_TIMING)
        slow = Rig(
            calibration_type="HV5", calibration_advance="auto", calibration_auto_fixation_ms=1500
        )
        slow.validate(timing=DEFAULT_TIMING)
        # Five targets, each held about a second longer.
        assert 4.0 <= slow.clock.now() - quick.clock.now() <= 5.5


class TestTheLiveMonitorsChoice:
    def test_the_page_is_told_the_routine_and_its_parameters(self, session):  # noqa: F811
        s = session(IrisTracker)
        routine = s.monitor.calibration_routine
        assert routine["setting"] == "calibration_routine"
        assert routine["advance"] == "manual"
        assert routine["fixation_ms"] == 500

    def test_choosing_automated_is_applied_recorded_and_said(self, session):  # noqa: F811
        s = session(IrisTracker)
        chosen: list[str] = []
        s.tracker.set_calibration_advance = chosen.append
        s.monitor.settings_source = lambda: [("calibration_routine", 1)]
        lines = s.monitor.service_live_monitor()
        assert lines == ["Calibration routine set to automated (was manual)."]
        assert chosen == ["auto"]
        assert s.monitor.calibration_routine["advance"] == "auto"
        assert [e for e in s.events if e[0] == "CALIBRATION_ROUTINE"] == [
            ("CALIBRATION_ROUTINE", {"advance": "auto", "previous": "manual"})
        ]

    def test_choosing_the_routine_in_force_changes_nothing(self, session):  # noqa: F811
        s = session(IrisTracker)
        s.monitor.settings_source = lambda: [("calibration_routine", 0)]
        assert s.monitor.service_live_monitor() == ["Calibration routine is already manual."]
        assert s.events == []

    def test_a_running_walks_instruction_follows_the_choice(self, session):  # noqa: F811
        s = session(IrisTracker)
        queued = [[("calibration_routine", 1)]]
        s.monitor.settings_source = lambda: queued.pop(0) if queued else []
        s.monitor._display.kind = "psychopy"  # somebody is at the rig
        with s.monitor._procedure("calibration", "calibrating", "manual"):
            s.monitor._on_progress("calibrating", "target 1 of 5")
            assert "moves on by itself" in s.monitor.procedure["instruction"]
