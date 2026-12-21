"""The session's eye-tracker monitor (session/eyetracker.py).

The monitor sits between the runner and the tracker: it runs the three
procedures, keeps their results, tells the live monitor, and files the events.
It measures nothing itself, so it is tested against a tracker whose gaze
follows the target (the procedures' own test subject) and trackers that
report a chosen calibration outcome, with the live monitor publisher and the
event bus replaced by lists.
"""

from __future__ import annotations

import base64
import logging
import math
from typing import Any

import numpy as np
import pytest

from alhazen.config.models import EyeTrackerConfig
from alhazen.devices.eyetracker import procedures
from alhazen.devices.eyetracker.procedures import DriftResult, TargetError, ValidationResult
from alhazen.devices.eyetracker.protocol import (
    CalibrationResult,
    CameraEye,
    CameraFrame,
    GazeSample,
)
from alhazen.devices.eyetracker.scripted import ScriptedTracker
from alhazen.devices.eyetracker.viewpixx import eye_status_text
from alhazen.errors import TrackerError
from alhazen.live_monitor.runtime import LiveMonitorCommand
from alhazen.session.eyetracker import (
    CAMERA_OFF,
    CAMERA_STREAM_S,
    PROCEDURE_STATUS,
    PROGRESS_PUBLISH_S,
    SECTION,
    EyeTrackerMonitor,
    encode_image,
    eye_alert,
    eye_markers,
    eye_stat,
)
from alhazen.session.operator_commands import Capabilities, OperatorCommands
from alhazen.session.procedure_control import ProcedureControl
from alhazen.testing import FakeClock, FakeDisplay, FakeStimulus
from support import FRAME_S, SCREEN


class FollowingTracker(ScriptedTracker):
    """Gaze wherever the target on screen is, plus a fixed offset, reported
    in screen px so the procedures' conversion is exercised. ``looking_at``
    is set by the target factory the ``session`` fixture installs."""

    def __init__(self, clock: FakeClock) -> None:
        super().__init__([], clock)
        self.looking_at = (0.0, 0.0)  # centered px
        self.offset_px = (0.0, 0.0)
        self.calibration: CalibrationResult | None = None
        self.calibrate_error: Exception | None = None
        self.hooks: list[Any] = []

    def get_gaze(self) -> GazeSample | None:
        cx = self.looking_at[0] + self.offset_px[0]
        cy = self.looking_at[1] + self.offset_px[1]
        gx, gy = SCREEN.centered_to_screen(cx, cy)
        return GazeSample(gx=gx, gy=gy, t=self._clock.now())

    def calibrate(self) -> CalibrationResult | None:  # type: ignore[override]
        if self.calibrate_error is not None:
            raise self.calibrate_error
        return self.calibration


class HookedTracker(FollowingTracker):
    """A tracker with the optional progress hook: reports two stages a
    second apart, the way a real procedure takes time."""

    def set_progress_hook(self, hook: Any) -> None:
        self.hooks.append(hook)

    def calibrate(self) -> CalibrationResult | None:  # type: ignore[override]
        hook = self.hooks[-1]
        if hook is not None:
            self._clock.advance(1.0)  # type: ignore[attr-defined]
            hook("calibration guide", "waiting for SPACE")
            self._clock.advance(1.0)  # type: ignore[attr-defined]
            hook("calibrating", "target 1 of 5")
        return super().calibrate()


class CameraTracker(FollowingTracker):
    """A tracker with a camera and an eye status, like the viewpixx."""

    def __init__(self, clock: FakeClock) -> None:
        super().__init__(clock)
        self.pixels = np.arange(12, dtype=np.uint8).reshape(3, 4)
        self.camera_error: TrackerError | None = None
        self.eye_error: TrackerError | None = None
        self.eyes = (True, True)
        # Where the tracker found each eye in its image (CameraFrame.eyes):
        # None is a tracker that cannot say, the default for any backend.
        self.found: tuple[CameraEye, ...] | None = None
        self.reads = 0

    def camera_frame(self) -> CameraFrame:
        self.reads += 1
        if self.camera_error is not None:
            raise self.camera_error
        return CameraFrame(self.pixels, t=self._clock.now(), eyes=self.found)

    def eye_status(self) -> str:
        if self.eye_error is not None:
            raise self.eye_error
        return eye_status_text(*self.eyes)


def result(ok: bool | None, *, aborted: bool = False, note: str = "") -> CalibrationResult:
    return CalibrationResult(
        ok=ok,
        layout="HV5",
        n_targets=5,
        eye="left",
        advance="manual",
        t=1.0,
        note=note,
        aborted=aborted,
    )


class Session:
    """A monitor with its collaborators, and lists where the runner's
    publisher and event bus would be."""

    def __init__(
        self,
        tracker_cls: type = FollowingTracker,
        poll_keys: Any = None,
        **cfg_kwargs: Any,
    ) -> None:
        self.clock = FakeClock()
        self.display = FakeDisplay(self.clock, FRAME_S)
        self.tracker = tracker_cls(self.clock)
        self.cfg = EyeTrackerConfig(backend="scripted", **cfg_kwargs)
        # Nobody at the keyboard unless the test says otherwise.
        self.monitor = EyeTrackerMonitor(
            self.tracker,
            self.display,
            SCREEN,
            self.clock,
            self.cfg,
            poll_keys=poll_keys if poll_keys is not None else lambda: [],
        )
        self.published: list[tuple[str, str]] = []
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.monitor.publisher = lambda status, message: self.published.append((status, message))
        self.monitor.emit = lambda name, payload: self.events.append((name, payload))

    def make_target(self, pos) -> FakeStimulus:
        """Stands in for the calibration target's maker (procedures.target_maker):
        the subject looks where the target is."""
        self.tracker.looking_at = pos
        return FakeStimulus("target")

    def panel(self, title: str, **kwargs: Any) -> dict[str, Any]:
        kwargs.setdefault("camera", False)
        panels = {p["title"]: p for p in self.monitor.panels(**kwargs)}
        return panels[title]


def picture(data: dict[str, Any]) -> dict[str, Any]:
    """A Camera panel's data about its image: without the camera setup that
    stands beside it (test_camera_setup.py)."""
    return {key: value for key, value in data.items() if key != "setup"}


def brief(events: list[tuple[str, dict[str, Any]]]) -> list[tuple[str, dict[str, Any]]]:
    """A setting event's first three fields: what every reader has had since
    the event existed. The rest is the camera setup's (test_camera_setup.py)."""
    return [
        (name, {key: payload[key] for key in ("setting", "value", "previous")})
        for name, payload in events
    ]


@pytest.fixture
def session(monkeypatch):
    """A Session factory whose targets the fake subject can see: the
    procedures draw a recording stand-in on a simulated display, which has
    no position, so the target maker is replaced with one that tells the
    tracker where to look."""

    def make(
        tracker_cls: type = FollowingTracker, poll_keys: Any = None, **cfg_kwargs: Any
    ) -> Session:
        s = Session(tracker_cls, poll_keys, **cfg_kwargs)
        monkeypatch.setattr(
            procedures, "target_maker", lambda targets, display, screen, clock: s.make_target
        )
        return s

    return make


class SpaceEverySecond:
    """An experimenter who presses SPACE about once a second of session time:
    the walk polls once per frame, so once per 60 polls — once per target,
    well after each one's settle, which is what a manual walk needs to end."""

    def __init__(self) -> None:
        self.polls = 0

    def __call__(self) -> list[str]:
        self.polls += 1
        return ["space"] if self.polls % round(1.0 / FRAME_S) == 0 else []


# ----------------------------------------------------------------------
# calibrate()
# ----------------------------------------------------------------------


class TestCalibrate:
    def test_tracker_without_a_result_gets_a_record_that_says_so(self, session) -> None:
        s = session(validate_after_calibration=False)
        got = s.monitor.calibrate()
        assert got.ok is None
        assert got.layout == "HV5" and got.n_targets == 5
        assert got.advance == "manual"
        assert "no eye" in got.eye
        assert got.note == "this tracker reports no calibration result"
        assert got.t == s.clock.now()
        assert s.monitor.calibration is got

    def test_result_is_kept_and_filed_as_an_event(self, session) -> None:
        s = session(validate_after_calibration=False)
        s.tracker.calibration = result(True, note="Host PC: GOOD")
        got = s.monitor.calibrate()
        assert got is s.tracker.calibration
        assert s.events == [
            (
                "CALIBRATION",
                {
                    "ok": True,
                    "aborted": False,
                    "layout": "HV5",
                    "n_targets": 5,
                    "eye": "left",
                    "advance": "manual",
                    "note": "Host PC: GOOD",
                    "correction_reset": True,
                    "t_result": 1.0,
                    "targets": [],
                },
            )
        ]

    def test_good_calibration_resets_the_corrections_and_the_old_results(self, session) -> None:
        s = session(validate_after_calibration=False)
        s.monitor.correction.shift_by(10.0, -4.0, 0.5)
        s.monitor.validation = ValidationResult((), 1.0, 0.5)
        s.monitor.drift = DriftResult((0, 0), None, None, None, 3.0, False, 0.5, "x")
        s.tracker.calibration = result(True)
        s.monitor.calibrate()
        assert s.monitor.correction.offset == (0.0, 0.0)
        assert s.monitor.correction.t == 1.0  # stamped with the calibration's time
        assert s.monitor.validation is None and s.monitor.drift is None

    @pytest.mark.parametrize("outcome", [result(False), result(None, aborted=True), result(None)])
    def test_other_outcomes_keep_the_corrections(self, session, outcome) -> None:
        s = session(validate_after_calibration=False)
        s.monitor.correction.shift_by(10.0, -4.0, 0.5)
        s.tracker.calibration = outcome
        s.monitor.calibrate()
        assert s.monitor.correction.offset == (10.0, -4.0)

    def test_summary_is_logged_at_warning_when_not_ok(self, session, caplog) -> None:
        s = session(validate_after_calibration=False)
        s.tracker.calibration = result(False, note="Host PC: POOR")
        with caplog.at_level(logging.WARNING, logger="alhazen.session.eyetracker"):
            s.monitor.calibrate()
        assert any("NOT calibrated" in r.message for r in caplog.records)

    def test_tracker_error_propagates(self, session) -> None:
        s = session(validate_after_calibration=False)
        s.tracker.calibrate_error = TrackerError("no display")
        with pytest.raises(TrackerError, match="no display"):
            s.monitor.calibrate()
        assert s.monitor.calibration is None

    def test_progress_hook_is_set_for_the_call_and_cleared_after(self, session) -> None:
        s = session(HookedTracker, validate_after_calibration=False)
        s.monitor.calibrate()
        assert len(s.tracker.hooks) == 2
        assert callable(s.tracker.hooks[0]) and s.tracker.hooks[1] is None

    def test_progress_hook_is_cleared_even_when_calibration_raises(self, session) -> None:
        s = session(HookedTracker, validate_after_calibration=False)
        s.tracker.calibrate_error = TrackerError("boom")
        with pytest.raises(TrackerError):
            s.monitor.calibrate()
        assert s.tracker.hooks[-1] is None


class TestAutoValidate:
    def test_validates_after_a_good_calibration_when_the_rig_asks(self, session) -> None:
        s = session(validate_after_calibration=True)
        s.tracker.calibration = result(True)
        s.monitor.calibrate()
        assert s.monitor.validation is not None
        assert s.monitor.validation.accepted
        assert [name for name, _ in s.events] == ["CALIBRATION", "VALIDATION"]

    def test_validates_after_a_calibration_of_unknown_outcome(self, session) -> None:
        # The mouse "calibrates" to nothing; a validation of it is still a
        # validation, and the only measure the session has.
        s = session(validate_after_calibration=True)
        s.monitor.calibrate()
        assert s.monitor.validation is not None

    @pytest.mark.parametrize("outcome", [result(False), result(None, aborted=True)])
    def test_no_validation_of_a_failed_or_aborted_calibration(self, session, outcome) -> None:
        s = session(validate_after_calibration=True)
        s.tracker.calibration = outcome
        s.monitor.calibrate()
        assert s.monitor.validation is None
        assert [name for name, _ in s.events] == ["CALIBRATION"]

    def test_not_when_the_rig_says_no(self, session) -> None:
        s = session(validate_after_calibration=False)
        s.tracker.calibration = result(True)
        s.monitor.calibrate()
        assert s.monitor.validation is None


# ----------------------------------------------------------------------
# validate() and drift_correct()
# ----------------------------------------------------------------------


class TestProcedures:
    def test_validation_runs_in_auto_mode_on_a_simulated_display(self, session) -> None:
        # Nobody is at the keyboard of a simulated display: manual mode would
        # wait for an accept that never comes, so the monitor asks for auto.
        s = session(calibration_advance="manual")
        got = s.monitor.validate()
        assert got.advance == "auto"
        assert got.accepted and got.n_missed == 0 and len(got.targets) == 5
        assert s.monitor.validation is got
        assert s.events[-1] == ("VALIDATION", got.payload())

    def test_a_real_display_keeps_the_rigs_advance_mode(self, session, monkeypatch) -> None:
        """On a rig the experimenter IS at the keyboard, and a rig set to
        manual must wait for their key: a monitor that asked for auto
        everywhere would accept targets nobody looked at."""
        presser = SpaceEverySecond()
        s = session(poll_keys=presser, calibration_advance="manual")
        monkeypatch.setattr(s.display, "kind", "psychopy")
        got = s.monitor.validate()
        assert got.advance == "manual"
        assert got.accepted and len(got.targets) == 5
        assert presser.polls > 0  # it was the keys, not a timer, that moved the walk
        # ...and a rig set to auto is left in auto.
        auto = session(calibration_advance="auto")
        monkeypatch.setattr(auto.display, "kind", "psychopy")
        assert auto.monitor.validate().advance == "auto"

    def test_a_caller_can_ask_one_walk_to_advance_by_itself(self, session, monkeypatch) -> None:
        """The validation a block break runs by itself when nobody may be at
        the keyboard (a simulation's rest, which ends by itself) asks for
        "auto" on a manual rig: it must finish with no key pressed at all,
        where the rig's own manual walk would wait for SPACE at every
        target."""
        polls = {"n": 0}

        def nobody() -> list[str]:
            # A walk still asking for keys after ten simulated minutes is
            # waiting for somebody who is not there.
            polls["n"] += 1
            if polls["n"] > 36000:
                raise AssertionError("the walk is waiting for a key nobody will press")
            return []

        s = session(poll_keys=nobody, calibration_advance="manual")
        monkeypatch.setattr(s.display, "kind", "psychopy")
        got = s.monitor.validate(advance="auto")
        assert got.advance == "auto"
        assert got.accepted and got.n_missed == 0 and len(got.targets) == 5
        assert s.events[-1] == ("VALIDATION", got.payload())
        # Asked for this walk only: the next one is the rig's again.
        with pytest.raises(AssertionError, match="waiting for a key nobody will press"):
            s.monitor.validate()

    def test_validation_uses_the_corrections_in_force(self, session) -> None:
        s = session()
        s.tracker.offset_px = (40.0, 0.0)  # one degree to the right, uncorrected
        s.monitor.correction.shift_by(-40.0, 0.0, 0.0)
        got = s.monitor.validate()
        assert got.max_error_deg == pytest.approx(0.0, abs=1e-6)

    def test_drift_correction_applies_and_accumulates(self, session) -> None:
        s = session(drift_max_deg=3.0)
        s.tracker.offset_px = (40.0, 0.0)
        got = s.monitor.drift_correct()
        assert got.applied and got.offset_deg == pytest.approx(1.0)
        assert s.monitor.correction.offset == pytest.approx((-40.0, 0.0))
        assert s.monitor.drift is got
        assert s.events[-1] == ("DRIFT_CORRECTION", got.payload())

    def test_drift_beyond_the_limit_is_refused(self, session) -> None:
        s = session(drift_max_deg=0.5)
        s.tracker.offset_px = (40.0, 0.0)
        got = s.monitor.drift_correct()
        assert not got.applied
        assert s.monitor.correction.offset == (0.0, 0.0)


# ----------------------------------------------------------------------
# Reporting to the live monitor
# ----------------------------------------------------------------------


class TestPublishing:
    def test_stage_boundaries_always_publish_with_the_procedure_status(self, session) -> None:
        """The start, and the end with the verdict: not every caller
        publishes after a procedure (the request before trial 1 does not)."""
        s = session(validate_after_calibration=False)
        s.monitor.calibrate()
        assert s.published == [
            (PROCEDURE_STATUS, "calibrating: starting"),
            (PROCEDURE_STATUS, s.monitor.calibration.summary()),
        ]

    def test_progress_is_throttled(self, session) -> None:
        s = session(validate_after_calibration=False)
        s.monitor._stage("validating", "starting")
        # Eight reports an eighth of a second apart (exact in binary, so the
        # comparison is not at the mercy of rounding): only those
        # PROGRESS_PUBLISH_S after the last publish get through.
        for i in range(8):
            s.clock.advance(0.125)
            s.monitor._on_progress("validating", f"target {i}")
        assert PROGRESS_PUBLISH_S == 0.5
        assert s.published == [
            (PROCEDURE_STATUS, "validating: starting"),
            (PROCEDURE_STATUS, "validating: target 3"),
            (PROCEDURE_STATUS, "validating: target 7"),
        ]

    def test_backend_progress_reaches_the_publisher(self, session) -> None:
        s = session(HookedTracker, validate_after_calibration=False)
        s.monitor.calibrate()
        assert s.published == [
            (PROCEDURE_STATUS, "calibrating: starting"),
            (PROCEDURE_STATUS, "calibration guide: waiting for SPACE"),
            (PROCEDURE_STATUS, "calibrating: target 1 of 5"),
            (PROCEDURE_STATUS, s.monitor.calibration.summary()),
        ]

    def test_a_validation_reports_each_target(self, session) -> None:
        s = session()
        s.monitor.validate()
        messages = [m for _, m in s.published]
        assert messages[0] == "validating: starting"
        assert "validating: target 1 of 5" in messages
        assert "validating: target 5 of 5" in messages

    def test_without_a_publisher_nothing_breaks(self, session) -> None:
        s = session()
        s.monitor.publisher = None
        s.monitor.emit = None
        s.monitor.validate()
        assert s.monitor.validation is not None

    def test_the_verdict_and_every_target_error_go_in_the_log(self, session, caplog) -> None:
        """A design that names a validation limit needs the log to answer
        "which validation was accepted, and how good was it" without
        parsing the event payload's JSON."""
        s = session()
        with caplog.at_level(logging.INFO):
            s.monitor.validate()
        messages = [r.message for r in caplog.records if r.message.startswith("validation")]
        # The procedure's verdict first, then the monitor's per-target line.
        assert messages[0].startswith("validation passed: mean 0.00°, worst 0.00°")
        assert (
            messages[1] == "validation per target: 1: 0.00°, 2: 0.00°, 3: 0.00°, 4: 0.00°, 5: 0.00°"
        )
        assert all(r.levelno == logging.INFO for r in caplog.records if r.message in messages)

    def test_a_failed_validation_is_logged_as_a_warning(self, session, caplog) -> None:
        s = session()
        s.tracker.offset_px = (SCREEN.deg2px(2.0), 0.0)  # every target 2° off, limit 1°
        with caplog.at_level(logging.INFO):
            s.monitor.validate()
        lines = [r for r in caplog.records if r.message.startswith("validation")]
        assert lines[0].message.startswith("validation FAILED")
        assert lines[1].message.startswith("validation per target: 1: 2.00°")
        assert all(r.levelno == logging.WARNING for r in lines)


# ----------------------------------------------------------------------
# Panels
# ----------------------------------------------------------------------


class GuideTracker(FollowingTracker):
    """Reports the TRACKPixx3's stages a tenth of a second apart (its
    refresh), as ``reports`` lists them, then returns ``calibration``. A
    report of None is a moment where the test looks at the monitor."""

    def __init__(self, clock: FakeClock) -> None:
        super().__init__(clock)
        self.reports: list[tuple[str, str] | None] = []
        self.during: list[dict[str, Any] | None] = []
        self.monitor: EyeTrackerMonitor | None = None

    def set_progress_hook(self, hook: Any) -> None:
        self.hooks.append(hook)

    def calibrate(self) -> CalibrationResult | None:  # type: ignore[override]
        for item in self.reports:
            self._clock.advance(0.1)  # type: ignore[attr-defined]
            if item is None:
                assert self.monitor is not None
                self.during.append(self.monitor.procedure)
                self.during.append({"dismissed": self.monitor.dismiss_procedure()})
            else:
                self.hooks[-1](*item)
        return super().calibrate()


TPX_GUIDE = "eyes: both tracked · press SPACE to start, P or ESC to go back to the pause menu"


class TestProcedureGuide:
    """``EyeTrackerMonitor.procedure``: the live monitor's guide panel, on
    every publish from a procedure's start, kept after a failure until
    ``dismiss_procedure`` (session/procedure_guide.py)."""

    @staticmethod
    def guided(session, **cfg: Any) -> Session:
        s = session(GuideTracker, **cfg)
        s.tracker.monitor = s.monitor
        s.states: list[tuple[str, str, dict[str, Any] | None]] = []  # type: ignore[misc]
        s.monitor.publisher = lambda status, message: s.states.append(
            (status, message, s.monitor.procedure)
        )
        return s

    def test_it_opens_with_the_procedure_follows_each_target_and_goes_when_it_took(
        self, session
    ) -> None:
        s = self.guided(session, validate_after_calibration=False)
        s.tracker.reports = [
            ("calibration guide", TPX_GUIDE),
            ("calibrating", "target 1 of 3 · eyes: both tracked"),
            ("calibrating", "target 1 of 3 · eyes: both tracked"),
            ("calibrating", "target 2 of 3 · eyes: left only"),
        ]
        s.tracker.calibration = result(True)
        s.monitor.calibrate()
        guides = [guide for _status, _message, guide in s.states]
        assert all(status == PROCEDURE_STATUS for status, _m, _g in s.states)
        first = guides[0]
        assert first is not None
        assert (first["heading"], first["outcome"], first["instruction"]) == (
            "Calibration",
            "running",
            "Starting",
        )
        guide = guides[1]
        assert guide is not None
        assert guide["instruction"] == (
            "Press SPACE to start, P or ESC to go back to the pause menu"
        )
        assert guide["status_line"] == "eyes: both tracked"
        # Each new target is published at once, inside the 0.5 s throttle; the
        # same target reported again is not.
        steps = [(g["step"], g["n"], g["status_line"]) for g in guides[2:-1] if g is not None]
        assert steps == [(1, 3, "eyes: both tracked"), (2, 3, "eyes: left only")]
        assert guides[2] is not None
        assert guides[2]["instruction"] == "Press SPACE when the subject is looking at the target"
        # The end, with the verdict, takes the panel down.
        assert guides[-1] is None
        assert s.states[-1][1] == s.monitor.calibration.summary()
        assert s.monitor.procedure is None

    def test_a_failure_is_kept_with_what_to_check_until_dismissed(self, session) -> None:
        s = self.guided(session, validate_after_calibration=False)
        s.tracker.reports = [
            ("calibrating", "target 5 of 5 · eyes: both tracked"),
            ("calibration failed", "the tracker reports no calibration"),
        ]
        s.tracker.calibration = result(
            False,
            note="the device reports NO calibration after the walk — check the camera sees "
            "the eyes (position, focus, LED), then calibrate again",
        )
        s.monitor.calibrate()
        # The tracker's own failure report is on the page at once.
        reported = s.states[-2][2]
        assert reported is not None and reported["outcome"] == "failed"
        kept = s.monitor.procedure
        assert kept is not None and s.states[-1][2] == kept
        assert kept["outcome"] == "failed"
        assert kept["failure"] == "The device reports NO calibration after the walk"
        assert kept["check"] == (
            "Check the camera sees the eyes (position, focus, LED), then calibrate again"
        )
        assert s.monitor.dismiss_procedure() is True
        assert s.monitor.procedure is None
        assert s.monitor.dismiss_procedure() is False

    def test_an_aborted_calibration_is_kept_too(self, session) -> None:
        s = self.guided(session, validate_after_calibration=False)
        s.tracker.reports = [("calibration guide", TPX_GUIDE)]
        s.tracker.calibration = result(None, aborted=True, note="stopped at the guide (ESC)")
        s.monitor.calibrate()
        kept = s.monitor.procedure
        assert kept is not None
        assert (kept["outcome"], kept["failure"]) == ("aborted", "Stopped at the guide (ESC)")

    def test_a_running_procedure_is_not_dismissed(self, session) -> None:
        s = self.guided(session, validate_after_calibration=False)
        s.tracker.reports = [("calibration guide", TPX_GUIDE), None]
        s.tracker.calibration = result(True)
        s.monitor.calibrate()
        during, dismissed = s.tracker.during
        assert during is not None and during["outcome"] == "running"
        assert dismissed == {"dismissed": False}

    def test_the_next_procedure_replaces_a_kept_failure(self, session) -> None:
        s = self.guided(session, validate_after_calibration=False)
        s.tracker.calibration = result(False, note="Host PC: POOR")
        s.monitor.calibrate()
        assert s.monitor.procedure is not None
        s.states.clear()
        s.monitor.validate()
        opened = s.states[0][2]
        assert opened is not None
        assert (opened["heading"], opened["outcome"]) == ("Validation", "running")
        # The simulated display walks in auto mode, and the instruction says so.
        targets = [g for _s, _m, g in s.states if g is not None and g["step"] is not None]
        assert [g["step"] for g in targets] == [1, 2, 3, 4, 5]
        assert targets[0]["instruction"] == (
            "Keep the subject looking at the target; it moves on by itself"
        )
        assert s.monitor.procedure is None, "the validation passed"

    def test_a_validation_that_does_not_pass_after_a_calibration_is_what_stays(
        self, session
    ) -> None:
        s = self.guided(session)
        s.tracker.calibration = result(True)
        s.tracker.offset_px = (200.0, 0.0)  # far outside the limit
        s.monitor.calibrate()
        kept = s.monitor.procedure
        assert kept is not None
        assert (kept["heading"], kept["outcome"]) == ("Validation", "failed")
        assert kept["failure"].startswith("Validation FAILED")
        # One end publish, after the validation the calibration ran, with
        # both verdicts.
        assert s.states[-1][1] == (
            f"{s.monitor.calibration.summary()} · {s.monitor.validation.summary()}"
        )

    def test_drift_correction_stopped_with_esc_is_aborted(self, session) -> None:
        s = self.guided(session, poll_keys=lambda: ["escape"])
        s.monitor.drift_correct()
        kept = s.monitor.procedure
        assert kept is not None
        assert (kept["heading"], kept["outcome"]) == ("Drift correction", "aborted")

    def test_a_procedure_that_raises_leaves_its_failure_and_says_so(self, session) -> None:
        s = self.guided(session, validate_after_calibration=False)
        s.tracker.calibrate_error = TrackerError("the device stopped answering")
        with pytest.raises(TrackerError):
            s.monitor.calibrate()
        kept = s.monitor.procedure
        assert kept is not None
        assert kept["outcome"] == "failed"
        assert kept["failure"] == "Stopped with an error: the device stopped answering"
        assert s.states[-1] == (PROCEDURE_STATUS, "calibrating: stopped", kept)

    def test_no_guide_before_any_procedure(self, session) -> None:
        s = session()
        assert s.monitor.procedure is None
        assert s.monitor.dismiss_procedure() is False


class TestPanelSet:
    def test_every_panel_files_under_the_eye_tracker_section(self, session) -> None:
        s = session()
        panels = s.monitor.panels(camera=False)
        assert [p["title"] for p in panels] == ["Calibration", "Validation", "Drift correction"]
        assert all(p["section"] == SECTION for p in panels)
        assert all(set(p) == {"title", "section", "data"} for p in panels)

    def test_a_tracker_with_a_camera_gets_a_camera_panel_first(self, session) -> None:
        s = session(CameraTracker)
        assert s.monitor.has_camera
        assert [p["title"] for p in s.monitor.panels(camera=False)][0] == "Camera"

    def test_a_tracker_without_one_has_no_camera(self, session) -> None:
        assert not session().monitor.has_camera

    def test_empty_panels_say_which_key_runs_the_procedure(self, session) -> None:
        s = session()
        assert "press C" in s.panel("Calibration")["data"]["message"]
        assert "press V" in s.panel("Validation")["data"]["message"]
        assert "press D" in s.panel("Drift correction")["data"]["message"]
        assert all(s.panel(t)["data"]["form"] == "empty" for t in ("Calibration", "Validation"))


class TestCameraPanel:
    def test_no_frame_yet(self, session) -> None:
        s = session(CameraTracker)
        data = picture(s.panel("Camera")["data"])
        assert data == {
            "form": "empty",
            "message": "no camera image yet — read while paused or calibrating",
        }
        assert s.tracker.reads == 0

    def test_reads_a_frame_when_asked(self, session) -> None:
        s = session(CameraTracker)
        s.clock.advance(2.0)
        data = s.panel("Camera", camera=True)["data"]
        assert data["form"] == "image"
        assert (data["width"], data["height"]) == (4, 3)
        assert base64.b64decode(data["pixels"]) == bytes(range(12))
        assert data["stats"] == [
            {"label": "read at", "value": "2.0 s"},
            {"label": "eyes", "value": "both tracked"},
        ]
        assert data["note"] == "live while paused or calibrating"

    def test_no_eye_in_the_image_is_one_red_word_and_an_alert(self, session) -> None:
        """The strip above the image keeps one short line whether or not an
        eye is found. The sentence used to be the strip's value: it wrapped
        onto more lines and pushed the image and the iris control down each
        time the eye was lost, out from under the pointer stepping it. The
        sentence is the panel's alert, which the page shows under the control."""
        s = session(CameraTracker)
        s.tracker.eyes = (False, False)
        data = s.panel("Camera", camera=True)["data"]
        assert data["stats"][1] == {"label": "eyes", "value": "none", "status": "critical"}
        assert data["alert"] == eye_status_text(False, False)
        assert "NO EYE" in data["alert"]

    def test_a_found_eye_has_no_alert(self, session) -> None:
        s = session(CameraTracker)
        assert "alert" not in s.panel("Camera", camera=True)["data"]
        s.tracker.eyes = (False, True)
        assert "alert" not in s.panel("Camera", camera=True)["data"]

    def test_the_strip_is_as_many_entries_with_an_eye_as_without(self, session) -> None:
        """Same labels, and no value longer than a few words, in either
        state: what changes above the image is a word and its colour."""
        s = session(CameraTracker)
        found = s.panel("Camera", camera=True)["data"]["stats"]
        s.tracker.eyes = (False, False)
        lost = s.panel("Camera", camera=True)["data"]["stats"]
        assert [stat["label"] for stat in found] == [stat["label"] for stat in lost]
        assert all(len(stat["value"]) <= 16 for stat in found + lost)

    def test_a_frames_eyes_reach_the_panel_as_markers(self, session) -> None:
        s = session(CameraTracker)
        s.tracker.found = (CameraEye(eye="left", x=1.234, y=2.0, iris_px=1.5),)
        data = s.panel("Camera", camera=True)["data"]
        assert data["marks_eyes"] is True
        assert data["eyes"] == [{"eye": "left", "x": 1.23, "y": 2.0, "iris_px": 1.5}]

    def test_no_eye_found_is_an_empty_list_which_clears_the_circles(self, session) -> None:
        s = session(CameraTracker)
        s.tracker.found = ()
        data = s.panel("Camera", camera=True)["data"]
        assert data["marks_eyes"] is True and data["eyes"] == []

    def test_a_tracker_that_cannot_place_the_eyes_sends_no_markers(self, session) -> None:
        # The panel then says nothing about circles: the page draws no key.
        s = session(CameraTracker)
        data = s.panel("Camera", camera=True)["data"]
        assert "eyes" not in data and "marks_eyes" not in data

    def test_the_saved_copy_has_no_markers_either(self, session) -> None:
        # It has no picture to draw them on.
        s = session(CameraTracker)
        s.tracker.found = (CameraEye(eye="left", x=1.0, y=2.0, iris_px=1.5),)
        s.panel("Camera", camera=True)
        data = s.panel("Camera", camera=False, image=False)["data"]
        assert data["pixels"] == ""
        assert "eyes" not in data and "marks_eyes" not in data

    def test_one_eye_only(self, session) -> None:
        s = session(CameraTracker)
        s.tracker.eyes = (False, True)
        eyes = s.panel("Camera", camera=True)["data"]["stats"][1]
        assert eyes == {"label": "eyes", "value": "right only"}

    def test_an_eye_status_the_tracker_cannot_read_is_shown_as_the_fault(self, session) -> None:
        """A status read that fails is not a reason to lose the frame, nor
        to hide the failure: it goes on the eyes line, marked critical."""
        s = session(CameraTracker)
        s.tracker.eye_error = TrackerError("TPxGetEyePositionDuringCalib returned nothing")
        data = s.panel("Camera", camera=True)["data"]
        assert data["form"] == "image"
        assert data["stats"][1] == {"label": "eyes", "value": "not read", "status": "critical"}
        assert "TPxGetEyePositionDuringCalib" in data["alert"]

    def test_last_frame_is_shown_when_not_reading(self, session) -> None:
        s = session(CameraTracker)
        s.panel("Camera", camera=True)
        data = s.panel("Camera", camera=False)["data"]
        assert data["form"] == "image"
        assert s.tracker.reads == 1
        assert data["note"] == "last frame; live again when paused"
        # No eye line: the status would be as stale as the frame, whose
        # timestamp at least says how old it is.
        assert [st["label"] for st in data["stats"]] == ["read at"]

    def test_saved_copy_leaves_the_pixels_out(self, session) -> None:
        s = session(CameraTracker)
        s.panel("Camera", camera=True)
        data = s.panel("Camera", camera=False, image=False)["data"]
        assert data["form"] == "image" and data["pixels"] == ""
        assert data["note"] == "image left out of the saved copy"

    def test_a_failed_read_is_reported_and_warned_once_per_reason(self, session, caplog) -> None:
        s = session(CameraTracker)
        s.tracker.camera_error = TrackerError("TPxGetImagePtr returned no image")
        with caplog.at_level(logging.WARNING, logger="alhazen.session.eyetracker"):
            first = picture(s.panel("Camera", camera=True)["data"])
            second = picture(s.panel("Camera", camera=True)["data"])
        assert first == {
            "form": "empty",
            "message": "camera image unavailable: TPxGetImagePtr returned no image",
        }
        assert second == first
        warnings = [r for r in caplog.records if "camera image not read" in r.message]
        assert len(warnings) == 1

    def test_a_failed_read_after_a_frame_keeps_the_frame_and_says_so(self, session) -> None:
        s = session(CameraTracker)
        s.panel("Camera", camera=True)
        s.tracker.camera_error = TrackerError("device busy")
        data = s.panel("Camera", camera=True)["data"]
        assert data["form"] == "image"
        assert data["note"] == "last frame; the newest read failed: device busy"

    def test_a_new_reason_is_warned_again(self, session, caplog) -> None:
        s = session(CameraTracker)
        with caplog.at_level(logging.WARNING, logger="alhazen.session.eyetracker"):
            s.tracker.camera_error = TrackerError("one")
            s.panel("Camera", camera=True)
            s.tracker.camera_error = TrackerError("two")
            s.panel("Camera", camera=True)
        assert [r.message for r in caplog.records] == [
            "camera image not read: one",
            "camera image not read: two",
        ]

    def test_eye_status_split_matches_the_viewpixx_wording(self) -> None:
        # eye_stat() splits on the viewpixx prefix; if the wording there
        # changes, this is the test that says so.
        assert eye_stat(eye_status_text(True, True)) == {"label": "eyes", "value": "both tracked"}
        assert eye_stat(eye_status_text(True, False)) == {"label": "eyes", "value": "left only"}
        assert eye_stat(eye_status_text(False, False)) == {
            "label": "eyes",
            "value": "none",
            "status": "critical",
        }
        # ...and only the no-eye line is an alert.
        assert eye_alert(eye_status_text(True, False)) is None
        assert eye_alert(eye_status_text(False, False)) == eye_status_text(False, False)

    def test_encode_image_is_row_major_bytes(self) -> None:
        pixels = np.array([[1, 2], [3, 4]], dtype=np.uint8)
        assert base64.b64decode(encode_image(pixels)) == b"\x01\x02\x03\x04"


class TestCameraStream:
    """With a live monitor open, frames stream on their own channel as often as
    one is due, and the state's Camera panel stops carrying the pixels."""

    @staticmethod
    def streaming(session: Any) -> tuple[Any, list[CameraFrame]]:
        s = session(CameraTracker)
        frames: list[CameraFrame] = []
        s.monitor.camera_sink = frames.append
        return s, frames

    def test_without_a_sink_nothing_is_read(self, session) -> None:
        """A session with no live monitor open must not spend device reads on
        frames nobody will see."""
        s = session(CameraTracker)
        s.monitor.stream_camera()
        assert s.tracker.reads == 0

    def test_a_frame_is_sent_at_most_once_per_interval(self, session) -> None:
        s, frames = self.streaming(session)
        s.monitor.stream_camera()
        s.monitor.stream_camera()  # the same instant: not due
        assert (s.tracker.reads, len(frames)) == (1, 1)
        s.clock.advance(CAMERA_STREAM_S / 2)
        s.monitor.stream_camera()
        assert len(frames) == 1
        s.clock.advance(CAMERA_STREAM_S / 2)
        s.monitor.stream_camera()
        assert len(frames) == 2
        assert frames[1].t == pytest.approx(CAMERA_STREAM_S)

    def test_a_failed_read_sends_nothing_and_says_why(self, session, caplog) -> None:
        s, frames = self.streaming(session)
        s.tracker.camera_error = TrackerError("device busy")
        with caplog.at_level(logging.WARNING, logger="alhazen.session.eyetracker"):
            s.monitor.stream_camera()
        assert frames == []
        assert "camera image not read: device busy" in caplog.text
        data = s.panel("Camera", camera=True)["data"]
        assert data["stream"] is True
        assert data["note"] == "camera image unavailable: device busy"

    def test_every_progress_report_streams_while_publishes_stay_throttled(self, session) -> None:
        """A calibration is when the eye is watched: its 0.1 s reports each
        carry a frame, and only every 0.5 s rebuilds the live monitor state."""
        s, frames = self.streaming(session)
        for _ in range(10):
            s.monitor._on_progress("calibrating", "target 1 of 5")
            s.clock.advance(0.1)
        assert len(frames) == 10
        assert len(s.published) == 2

    def test_a_streaming_panel_leaves_the_markers_to_the_frames(self, session) -> None:
        """Each streamed frame brings its own markers, so a circle is drawn
        on the picture it was read with. The state says only that this
        panel has them."""
        s, frames = self.streaming(session)
        s.tracker.found = (CameraEye(eye="right", x=3.0, y=1.0, iris_px=2.0),)
        s.monitor.stream_camera()
        data = s.panel("Camera", camera=True)["data"]
        assert data["marks_eyes"] is True and "eyes" not in data
        assert eye_markers(frames[0]) == [{"eye": "right", "x": 3.0, "y": 1.0, "iris_px": 2.0}]

    def test_a_streaming_panel_carries_no_pixels_and_reads_no_frame(self, session) -> None:
        s, _frames = self.streaming(session)
        s.clock.advance(2.0)
        s.monitor.stream_camera()
        data = s.panel("Camera", camera=True)["data"]
        assert data["stream"] is True and data["pixels"] == ""
        assert (data["width"], data["height"]) == (4, 3)
        assert data["stats"][0] == {"label": "read at", "value": "2.0 s"}
        assert data["stats"][1] == {"label": "eyes", "value": "both tracked"}
        assert s.tracker.reads == 1  # the stream's read, none of the panel's own

    def test_before_the_first_frame_a_stream_waits_for_it(self, session) -> None:
        s, _frames = self.streaming(session)
        data = s.panel("Camera", camera=True)["data"]
        assert data["form"] == "image" and data["stream"] is True
        assert (data["width"], data["height"], data["pixels"]) == (0, 0, "")
        assert s.tracker.reads == 0

    def test_the_saved_copy_is_never_a_stream(self, session) -> None:
        s, _frames = self.streaming(session)
        s.monitor.stream_camera()
        data = s.panel("Camera", camera=False, image=False)["data"]
        assert "stream" not in data and data["pixels"] == ""
        assert data["note"] == "image left out of the saved copy"

    def test_switched_off_no_frame_is_read_or_sent(self, session) -> None:
        """The operator's Eye camera switch is off at the source: the device
        is not read, nothing goes to the channel, and the panel and the Trial
        view say it is off."""
        s, frames = self.streaming(session)
        on = [False]
        s.monitor.camera_enabled = lambda: on[0]
        for _ in range(5):
            s.monitor.stream_camera()
            s.monitor._on_progress("calibrating", "target 1 of 5")
            s.clock.advance(CAMERA_STREAM_S)
        assert (s.tracker.reads, frames) == (0, [])
        off = picture(s.panel("Camera", camera=True)["data"])
        assert off == {"form": "empty", "message": CAMERA_OFF}
        assert s.tracker.reads == 0, "the panel reads no frame either"
        assert s.monitor.trial_camera() == {
            "live": False,
            "has_frames": False,
            "off": True,
            "reason": CAMERA_OFF,
        }
        on[0] = True
        s.monitor.stream_camera()
        assert (s.tracker.reads, len(frames)) == (1, 1)

    def test_switched_off_the_saved_copy_is_unchanged(self, session) -> None:
        s, _frames = self.streaming(session)
        s.monitor.stream_camera()
        s.monitor.camera_enabled = lambda: False
        data = s.panel("Camera", camera=False, image=False)["data"]
        assert data["note"] == "image left out of the saved copy"

    def test_without_a_live_monitor_the_switch_is_not_consulted(self, session) -> None:
        s = session(CameraTracker)
        s.monitor.camera_enabled = lambda: False
        assert s.monitor.camera_switched_off is False


class TestCalibrationPanel:
    def test_result_as_a_stat_tile(self, session) -> None:
        s = session(validate_after_calibration=False)
        s.tracker.calibration = result(True, note="Host PC: GOOD")
        s.monitor.calibrate()
        data = s.panel("Calibration")["data"]
        assert data == {
            "form": "stat",
            "value": "calibrated",
            "unit": "",
            "label": "HV5 · 5 targets · manual",
            "secondary": "eye: left · at 1 s",
            "note": "Host PC: GOOD",
        }

    def test_failed_calibration_is_critical(self, session) -> None:
        s = session(validate_after_calibration=False)
        s.tracker.calibration = result(False, note="Host PC: POOR")
        s.monitor.calibrate()
        data = s.panel("Calibration")["data"]
        assert data["value"] == "NOT calibrated" and data["status"] == "critical"

    def test_aborted_and_unknown_are_not_critical(self, session) -> None:
        s = session(validate_after_calibration=False)
        s.tracker.calibration = result(None, aborted=True)
        s.monitor.calibrate()
        data = s.panel("Calibration")["data"]
        assert data["value"] == "aborted" and "status" not in data
        s.tracker.calibration = result(None)
        s.monitor.calibrate()
        data = s.panel("Calibration")["data"]
        assert data["value"] == "result unknown" and "status" not in data


class TestCalibrationPlotPanel:
    """A calibration that carries its targets' fitted gaze is plotted like
    the validation; one that does not stays a stat tile."""

    @staticmethod
    def fitted(session: Any) -> Any:
        import dataclasses

        from alhazen.devices.eyetracker.protocol import CalibrationTarget

        s = session(validate_after_calibration=False)
        centre = CalibrationTarget(
            target_px=(0.0, 0.0),
            left_px=(0.0, 0.0),
            right_px=(30.0, 0.0),
            left_error_deg=0.0,
            right_error_deg=SCREEN.px2deg(30.0),
        )
        edge = CalibrationTarget(
            target_px=(100.0, 0.0),
            left_px=None,
            right_px=(100.0, 0.0),
            left_error_deg=None,
            right_error_deg=0.0,
        )
        s.tracker.calibration = dataclasses.replace(result(True), targets=(centre, edge))
        s.monitor.calibrate()
        return s

    def test_targets_and_each_eyes_fitted_gaze_on_a_degree_grid(self, session) -> None:
        s = self.fitted(session)
        data = s.panel("Calibration")["data"]
        assert data["form"] == "scatter" and data["equal_aspect"] is True
        assert data["targets"] == [[0.0, 0.0], [SCREEN.px2deg(100.0), 0.0]]
        assert [series["name"] for series in data["series"]] == ["left eye", "right eye"]
        # The left eye was not measured at the edge target: one point, not two.
        assert len(data["series"][0]["points"]) == 1
        assert len(data["series"][1]["points"]) == 2
        stats = {stat["label"]: stat["value"] for stat in data["stats"]}
        assert stats["verdict"] == "calibrated"
        assert stats["left worst"] == "0.00°"
        assert stats["right worst"] == f"{SCREEN.px2deg(30.0):.2f}°"
        assert "flatters the fit" in data["note"]

    def test_the_event_carries_the_same_numbers(self, session) -> None:
        s = self.fitted(session)
        ((name, payload),) = [event for event in s.events if event[0] == "CALIBRATION"]
        assert [target["target_px"] for target in payload["targets"]] == [[0.0, 0.0], [100.0, 0.0]]
        assert payload["targets"][0]["right_error_deg"] == SCREEN.px2deg(30.0)
        assert payload["targets"][1]["left_px"] is None

    def test_a_result_without_targets_stays_a_stat_tile(self, session) -> None:
        s = session(validate_after_calibration=False)
        s.tracker.calibration = result(True)
        s.monitor.calibrate()
        assert s.panel("Calibration")["data"]["form"] == "stat"
        ((_name, payload),) = [event for event in s.events if event[0] == "CALIBRATION"]
        assert payload["targets"] == []


class TestValidationPanel:
    def test_scatter_in_degrees_with_the_verdict(self, session) -> None:
        s = session(accuracy_max_deg=1.0)
        s.tracker.offset_px = (20.0, 0.0)  # half a degree right of every target
        s.monitor.validate()
        data = s.panel("Validation")["data"]
        assert data["form"] == "scatter" and data["equal_aspect"] is True
        assert (data["x_label"], data["y_label"]) == (
            "Horizontal gaze position (°)",
            "Vertical gaze position (°)",
        )
        assert len(data["targets"]) == 5 and data["targets"][0] == [0.0, 0.0]
        [series] = data["series"]
        assert series["name"] == "gaze" and series["slot"] == 1
        # Targets and points are in the same units: every gaze point sits
        # half a degree to the right of its target.
        for target, point in zip(data["targets"], series["points"], strict=True):
            assert point[0] - target[0] == pytest.approx(0.5)
            assert point[1] - target[1] == pytest.approx(0.0)
        stats = {st["label"]: st for st in data["stats"]}
        assert stats["mean error"]["value"] == "0.50°"
        assert stats["worst"]["value"] == "0.50°" and "status" not in stats["worst"]
        assert stats["missed"]["value"] == "0"
        assert stats["verdict"] == {"label": "verdict", "value": "passed"}
        assert data["note"].startswith("limit: mean 1°, worst 2° · auto · 1: 0.50°, 2: 0.50°")

    def test_failed_validation_is_critical(self, session) -> None:
        s = session(accuracy_max_deg=0.25)
        s.tracker.offset_px = (20.0, 0.0)
        s.monitor.validate()
        stats = {st["label"]: st for st in s.panel("Validation")["data"]["stats"]}
        # Every target is off by the same amount: over the mean limit, and
        # within the worst-target limit of twice that.
        assert stats["mean error"]["status"] == "critical"
        assert "status" not in stats["worst"]
        assert stats["verdict"] == {"label": "verdict", "value": "FAILED", "status": "critical"}

    def test_missed_targets_and_aborts_are_shown(self, session) -> None:
        s = session()
        s.monitor.validation = ValidationResult(
            targets=(
                TargetError((0.0, 0.0), (4.0, 0.0), 0.1, 10),
                TargetError((400.0, 0.0), None, None, 0),
            ),
            threshold_deg=1.0,
            t=3.0,
            advance="manual",
            aborted=True,
        )
        data = s.panel("Validation")["data"]
        assert data["targets"] == [[0.0, 0.0], [10.0, 0.0]]
        assert data["series"][0]["points"] == [[0.1, 0.0]]
        stats = {st["label"]: st for st in data["stats"]}
        assert stats["missed"]["value"] == "1"
        assert stats["verdict"]["value"] == "aborted"
        assert data["note"] == "limit 1° · manual · 1: 0.10°, 2: missed"

    def test_nothing_measured(self, session) -> None:
        s = session()
        s.monitor.validation = ValidationResult(targets=(), threshold_deg=1.0, t=3.0)
        stats = {st["label"]: st for st in s.panel("Validation")["data"]["stats"]}
        assert stats["mean error"]["value"] == "—" and stats["worst"]["value"] == "—"
        assert stats["verdict"]["value"] == "FAILED"


class TestDriftPanel:
    def test_applied(self, session) -> None:
        s = session(drift_max_deg=3.0)
        s.tracker.offset_px = (40.0, -20.0)
        s.monitor.drift_correct()
        data = s.panel("Drift correction")["data"]
        assert data["form"] == "stat"
        assert data["value"] == f"{math.hypot(1.0, 0.5):.2f}" and data["unit"] == "°"
        assert data["label"] == "applied"
        assert data["secondary"].startswith("total correction -40, +20 px · limit 3°")
        assert "status" not in data

    def test_refused_is_critical(self, session) -> None:
        s = session(drift_max_deg=0.5)
        s.tracker.offset_px = (40.0, 0.0)
        s.monitor.drift_correct()
        data = s.panel("Drift correction")["data"]
        assert data["label"] == "REFUSED" and data["status"] == "critical"
        assert data["note"] == "over the 0.5° drift limit — recalibrate (C)"
        assert data["secondary"].startswith("total correction +0, +0 px")

    def test_not_measured_is_critical(self, session) -> None:
        s = session()
        s.monitor.drift = DriftResult((0.0, 0.0), None, None, None, 3.0, False, 2.0, "aborted")
        data = s.panel("Drift correction")["data"]
        assert data["value"] == "—" and data["label"] == "not applied"
        assert data["note"] == "aborted" and data["status"] == "critical"


class IrisTracker(CameraTracker):
    """A camera tracker with the TRACKPixx3's expected iris size setting."""

    def __init__(self, clock: FakeClock) -> None:
        super().__init__(clock)
        self.iris = 90
        self.iris_error: Exception | None = None

    def iris_size(self) -> int:
        return self.iris

    def set_iris_size(self, px: int) -> int:
        if self.iris_error is not None:
            raise self.iris_error
        self.iris = px
        return px


class TestIrisSizeFromTheLiveMonitor:
    """The iris size is changed from the live monitor and every change is on the
    record; a change the tracker refuses is said, and recorded as nothing."""

    def test_a_change_is_applied_logged_and_recorded(self, session, caplog) -> None:
        s = session(IrisTracker)
        with caplog.at_level(logging.INFO, logger="alhazen.session.eyetracker"):
            message = s.monitor.set_iris_size(120)
        assert message == "Iris size set to 120 px (was 90 px)."
        assert s.tracker.iris == 120
        assert brief(s.events) == [
            ("TRACKER_SETTING", {"setting": "iris_size_px", "value": 120, "previous": 90})
        ]
        assert "expected iris size changed from 90 to 120 camera px" in caplog.text

    def test_a_refused_change_is_said_and_not_recorded(self, session, caplog) -> None:
        s = session(IrisTracker)
        s.tracker.iris_error = TrackerError("the TRACKPixx3 refused iris size 120 px: DPX_ERR")
        with caplog.at_level(logging.ERROR, logger="alhazen.session.eyetracker"):
            message = s.monitor.set_iris_size(120)
        assert message == "Iris size not changed: the TRACKPixx3 refused iris size 120 px: DPX_ERR"
        assert s.events == []
        assert "iris size not changed" in caplog.text

    def test_a_tracker_without_the_setting_says_so(self, session) -> None:
        s = session(CameraTracker)
        assert s.monitor.set_iris_size(120) == (
            "This eye tracker has no iris size setting; nothing changed."
        )
        assert s.events == []

    def test_a_setting_lands_during_a_procedure_and_is_published_at_once(self, session) -> None:
        """An eye dropping out mid-calibration is when the size is changed."""
        s = session(IrisTracker)
        queued = [[("iris_size_px", 110)]]
        s.monitor.settings_source = lambda: queued.pop(0) if queued else []
        s.monitor._on_progress("calibrating", "target 1 of 5 · eyes: left only")
        s.monitor._on_progress("calibrating", "target 1 of 5 · eyes: both tracked")
        assert s.tracker.iris == 110
        # The report carrying the change is published even inside the throttle
        # window; the report after it, with nothing new, is not.
        assert s.published == [
            (
                "calibrating",
                "calibrating: target 1 of 5 · eyes: left only"
                " · Iris size set to 110 px (was 90 px).",
            )
        ]

    def test_an_unknown_setting_is_refused_loudly(self, session, caplog) -> None:
        s = session(IrisTracker)
        s.monitor.settings_source = lambda: [("gain", 3)]
        with caplog.at_level(logging.ERROR, logger="alhazen.session.eyetracker"):
            messages = s.monitor.service_live_monitor()
        assert messages == ["No tracker setting called 'gain'; nothing changed."]
        assert "tracker setting 'gain'" in caplog.text
        assert s.tracker.iris == 90

    def test_the_camera_panel_offers_the_setting_and_shows_the_value(self, session) -> None:
        s = session(IrisTracker)
        data = s.panel("Camera", camera=True)["data"]
        assert data["controls"] == [
            {
                "setting": "iris_size_px",
                "label": "Iris size",
                "unit": "px",
                "value": 90,
                "min": 1,
                "max": 512,
                "step": 2,
                "coarse_step": 10,
            }
        ]
        assert {"label": "iris size", "value": "90 px"} in data["stats"]


class AllSettingsTracker(IrisTracker):
    """The TRACKPixx3's three camera-panel settings."""

    def __init__(self, clock: FakeClock) -> None:
        super().__init__(clock)
        self.led = 6
        self.threshold: int | None = None

    def led_intensity(self) -> int:
        return self.led

    def set_led_intensity(self, level: int) -> int:
        self.led = level
        return level

    def pupil_threshold(self) -> int | None:
        return self.threshold

    def set_pupil_threshold(self, value: int) -> int:
        self.threshold = value
        return value


class TestIrAndPupilThresholdFromTheLiveMonitor:
    """IR intensity and the pupil threshold change like the iris size: applied,
    logged, recorded, and offered on the camera panel."""

    def test_the_ir_intensity_is_applied_and_recorded(self, session, caplog) -> None:
        s = session(AllSettingsTracker)
        s.monitor.settings_source = lambda: [("led_intensity", 3)]
        with caplog.at_level(logging.INFO, logger="alhazen.session.eyetracker"):
            messages = s.monitor.service_live_monitor()
        assert messages == ["IR intensity set to 3 (was 6)."]
        assert s.tracker.led == 3
        assert brief(s.events) == [
            ("TRACKER_SETTING", {"setting": "led_intensity", "value": 3, "previous": 6})
        ]
        assert "eye tracker's IR intensity changed from 6 to 3" in caplog.text

    def test_a_pupil_threshold_and_a_return_to_automatic(self, session) -> None:
        s = session(AllSettingsTracker)
        s.monitor.settings_source = lambda: [("pupil_threshold", 60), ("pupil_threshold", 0)]
        assert s.monitor.service_live_monitor() == [
            "Black threshold set to 60 (was unknown).",
            "Black threshold set to auto (was 60).",
        ]
        assert s.tracker.threshold == 0
        assert brief(s.events) == [
            ("TRACKER_SETTING", {"setting": "pupil_threshold", "value": 60, "previous": None}),
            ("TRACKER_SETTING", {"setting": "pupil_threshold", "value": 0, "previous": 60}),
        ]

    def test_the_panel_offers_all_three_in_order(self, session) -> None:
        s = session(AllSettingsTracker)
        s.tracker.threshold = 0
        data = s.panel("Camera", camera=True)["data"]
        assert [c["setting"] for c in data["controls"]] == [
            "iris_size_px",
            "led_intensity",
            "pupil_threshold",
        ]
        threshold = data["controls"][2]
        assert (threshold["min"], threshold["max"], threshold["zero_label"]) == (0, 255, "auto")
        assert {"label": "IR intensity", "value": "6"} in data["stats"]
        assert {"label": "black threshold", "value": "auto"} in data["stats"]

    def test_a_tracker_with_only_the_iris_size_offers_only_that(self, session) -> None:
        s = session(IrisTracker)
        assert (
            s.monitor.change_setting(
                __import__("alhazen.session.eyetracker", fromlist=["x"]).SETTINGS_BY_NAME[
                    "led_intensity"
                ],
                3,
            )
            == "This eye tracker has no IR intensity setting; nothing changed."
        )


# ----------------------------------------------------------------------
# The live monitor's hold on a running procedure (session/procedure_control.py)
#
# 2026-10-17 (Sharif): during a calibration the page offered no buttons and
# its Trial view showed the last trial. Now Resume/Back/Pause reach the walk,
# the Trial view shows the procedure's targets with the one on screen
# highlighted, the camera as live and, during a validation or drift
# correction, the gaze.
# ----------------------------------------------------------------------


class PageEvery:
    """A page that clicks ``name`` once a second of walk time (every 60
    frames), accepted under "calibrating"; ``limit`` clicks in all."""

    def __init__(self, name: str, limit: int = 99) -> None:
        self.name = name
        self.limit = limit
        self.polls = 0
        self.sent = 0
        self.acks: list[list[dict]] = []

    def poll_commands(self) -> list[LiveMonitorCommand]:
        self.polls += 1
        if self.polls % round(1.0 / FRAME_S) == 0 and self.sent < self.limit:
            self.sent += 1
            return [LiveMonitorCommand(f"c{self.sent}", self.name, status="calibrating")]
        return []

    def publish_commands(self, records: list[dict]) -> None:
        self.acks.append(records)


def wire(s: Any, page: Any) -> dict[str, Any]:
    operator = OperatorCommands(page)
    events: list = []
    operator.bind(
        emit=lambda name, payload: events.append((name, payload)),
        capabilities=Capabilities(tracker=True),
        clock=s.clock,
    )
    views: list[dict] = []
    gaze: list[list] = []
    controls: list[dict] = []
    s.monitor.publisher = lambda status, message: controls.append(operator.controls(status))
    s.monitor.control = ProcedureControl(
        operator=operator,
        screen=SCREEN,
        clock=s.clock,
        publish_view=views.append,
        camera=lambda: {"live": True, "has_frames": True, "reason": "live"},
        trial_index=lambda: 7,
        gaze_sink=lambda batch: gaze.append(batch) or True,
    )
    return {
        "operator": operator,
        "events": events,
        "views": views,
        "gaze": gaze,
        "controls": controls,
    }


class CommandableTracker(HookedTracker):
    """A tracker whose own walk reads the page (set_command_source)."""

    def __init__(self, clock) -> None:
        super().__init__(clock)
        self.sources: list = []

    def set_command_source(self, source) -> None:
        self.sources.append(source)


class TestAValidationThePageDrives:
    def test_resume_accepts_each_target_and_the_trial_view_follows(self, session) -> None:
        s = session()
        page = PageEvery("resume")
        w = wire(s, page)
        assert s.monitor.accept_pays == "press"
        paid = []
        s.monitor.on_target_accepted = lambda *args: paid.append(args)
        result = s.monitor.validate(advance="manual")
        assert len(result.measured) == 5 and not result.aborted
        assert paid == [("validation", i, "manual") for i in range(1, 6)]
        applied = [p for name, p in w["events"] if name == "OPERATOR_COMMAND"]
        assert [p["result"] for p in applied] == ["applied"] * 5
        assert all(p["name"] == "resume" for p in applied)
        # While it ran the page could press Pause, Resume, Back and Skip
        # target (no New picture: the target is not a picture); after, nothing.
        assert w["controls"][0]["available"] == ["pause", "resume", "back", "skip_target"]
        assert w["controls"][0]["keys"]["resume"] == "SPACE"
        assert w["operator"].controls("calibrating")["available"] == []
        views = w["views"]
        first, last = views[0], views[-1]
        assert first["source"] == "procedure" and first["procedure"]["kind"] == "validation"
        assert first["trial_index"] == 7 and first["gaze"] is True
        assert len(first["shapes"]) == 5 and first["camera"]["live"] is True
        steps = [v["procedure"]["step"] for v in views if v["procedure"]["step"]]
        assert steps[:1] == [1] and max(steps) == 5
        on_screen = [s_["name"] for s_ in views[-2]["shapes"] if s_["role"] == "stimulus"]
        assert on_screen == ["Target on screen"]
        assert last["procedure"]["ended"] is True
        assert last["procedure"]["line"].startswith("validation")
        # The gaze the walk measured reached the Trial view, as trial 7's.
        samples = [sample for batch in w["gaze"] for sample in batch]
        assert samples and {sample[0] for sample in samples} == {7}

    def test_pause_on_the_page_stops_the_walk(self, session) -> None:
        s = session()
        w = wire(s, PageEvery("pause", limit=1))
        result = s.monitor.validate(advance="manual")
        assert result.aborted
        assert [p["name"] for n, p in w["events"] if n == "OPERATOR_COMMAND"] == ["pause"]


class TestACalibration:
    def test_a_walk_that_reads_the_page_gets_the_source_and_its_targets(self, session) -> None:
        s = session(tracker_cls=CommandableTracker, validate_after_calibration=False)
        w = wire(s, PageEvery("resume", limit=0))
        s.monitor.calibrate()
        assert len(s.tracker.sources) == 2
        assert s.tracker.sources[0] is not None and s.tracker.sources[-1] is None
        view = w["views"][0]
        assert view["procedure"]["reads_page"] is True and len(view["shapes"]) == 5
        assert view["gaze"] is False  # no model to read gaze through yet
        # The hook's "target 1 of 5" highlights the first target.
        stepped = [v for v in w["views"] if v["procedure"]["step"] == 1]
        assert stepped and stepped[0]["shapes"][0]["role"] == "stimulus"

    def test_a_calibration_that_runs_elsewhere_offers_nothing_and_says_why(self, session) -> None:
        s = session(tracker_cls=HookedTracker, validate_after_calibration=False)
        w = wire(s, PageEvery("resume", limit=0))
        s.monitor.calibrate()
        first = w["controls"][0]
        assert first["available"] == []
        assert "does not read the live monitor" in first["refused"]["resume"]
        assert w["views"][0]["shapes"] == [] and not w["views"][0]["procedure"]["targets_known"]


class TestACalibrationThatClearedTheDevice:
    """A TRACKPixx3 walk stopped after it began leaves the device with no
    calibration: what was validated against the old one no longer stands."""

    def test_the_validation_is_dropped_with_the_calibration(self, session) -> None:
        s = session(validate_after_calibration=False)
        s.monitor.validate()
        assert s.monitor.validation is not None
        s.tracker.calibration_state = lambda: False
        s.tracker.calibration = result(None, aborted=True, note="stopped at target 2 of 5")
        s.monitor.calibrate()
        assert s.monitor.validation is None

    def test_an_abort_that_kept_the_calibration_keeps_the_validation(self, session) -> None:
        s = session(validate_after_calibration=False)
        s.monitor.validate()
        s.tracker.calibration_state = lambda: True
        s.tracker.calibration = result(None, aborted=True, note="stopped at the guide")
        s.monitor.calibrate()
        assert s.monitor.validation is not None
