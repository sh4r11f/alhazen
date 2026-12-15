"""An EyeLink session from the request before trial 1 to "the trials may
start", with the camera worked from the live monitor's Camera setup panel on
the way: request -> Calibrate -> Show camera -> a threshold -> Resume -> the
fit -> the session's validation -> eligible to record.

The pieces are the real ones: the request (session/startup_calibration.py),
the session's eye-tracker monitor and its camera-setup bookkeeping, the
EyeLink backend, its calibration drive and its camera adapter. Stood in for:
pylink and the tracker behind it (test_devices_eyelink.py), psychopy, and the
session's validation walk, whose result is scripted here (its own walk is
tested in test_eyetracker_procedures.py). Nothing here is evidence about a
real EyeLink.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_devices_eyelink import ENTER, ESC
from test_eyelink_camera_wiring import Rig
from test_startup_calibration import MONITOR, Keys, validation

from alhazen.session.startup_calibration import CalibrationLedger, StartupCalibration


class Session:
    """The request before trial 1 over the wiring test's rig. ``answers``
    are the keys pressed at the request, ``validations`` what the session's
    validation measures each time it runs."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Any,
        answers: list[str],
        validations: list[Any] = (),
        **cfg: Any,
    ) -> None:
        self.rig = rig = Rig(
            monkeypatch,
            **{"validate_after_calibration": True, "calibration_advance": "auto", **cfg},
        )
        self.validations = list(validations)
        self.validated = 0

        def validate(**kwargs: Any) -> Any:
            self.validated += 1
            rig.monitor.validation = self.validations.pop(0) if self.validations else validation()
            return rig.monitor.validation

        rig.monitor.validate = validate  # type: ignore[method-assign]
        self.shown: list[tuple[str, str]] = []
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.request = StartupCalibration(
            monitor=rig.monitor,
            tracker=rig.tracker,
            cfg=rig.cfg,
            screen_monitor=MONITOR,
            ledger=CalibrationLedger(tmp_path / "calibrations" / "rig.jsonl"),
            subject="s01",
            session=1,
            show=lambda title, body: self.shown.append((title, body)),
            poll_keys=Keys(answers),
            emit=lambda name, payload: self.events.append((name, payload)),
            wait=rig.clock.advance,
            now=rig.clock.now,
        )

    def hold_first_target(self) -> None:
        """The tracker waits at its first target (as with nobody fixating)
        until a test lets its automatic acceptance go on."""
        self.rig.link.auto = False

    def tune_then(self, after: Any) -> None:
        """Show camera at the first target, Auto threshold in the section,
        then ``after`` once the tracker has the key."""
        rig = self.rig
        rig.show_camera()
        rig.then(rig.in_section, lambda: rig.click("pupil_threshold_auto"))
        rig.then(lambda: ord("a") in rig.host_keys(), after)

    def resume(self) -> None:
        self.rig.link.auto = True
        self.rig.pressed.append("space")

    def choices(self) -> list[str]:
        return [payload["choice"] for name, payload in self.events if name == "CALIBRATION_CHOICE"]

    def said(self, words: str) -> bool:
        return any(words in body for _title, body in self.shown)


class TestSetupCameraCalibrateValidateRecord:
    def test_the_whole_way_to_trials(self, monkeypatch, tmp_path) -> None:
        session = Session(monkeypatch, tmp_path, ["return"])
        rig = session.rig
        session.hold_first_target()
        session.tune_then(session.resume)
        assert session.request.request() is True
        # The calibration started, was put aside for the camera, the image
        # opened, the threshold key, the calibration again from its first
        # target, its fit accepted, the setup left. Nothing else was sent.
        assert rig.host_keys() == [ord("c"), ESC, ENTER, ord("a"), ord("c"), ENTER, ESC]
        assert rig.settings() == [
            ("image_request", "unverified"),
            ("pupil_threshold_auto", "unverified"),
        ]
        # The fit was made after the tracking change, and then validated.
        assert rig.monitor.fit_stale is None
        assert session.validated == 1
        assert session.choices() == ["calibrated"]
        # The image went to the live monitor; the subject saw targets only.
        assert rig.sent
        assert {draw[0] for draw in rig.state.recorder.draws} == {"circle"}
        assert rig.display.texts == []

    def test_the_change_is_on_the_record_with_its_generation(self, monkeypatch, tmp_path) -> None:
        session = Session(monkeypatch, tmp_path, ["return"])
        session.hold_first_target()
        session.tune_then(session.resume)
        session.request.request()
        changed = [
            payload
            for name, payload in session.rig.events
            if name == "TRACKER_SETTING" and payload.get("action") == "pupil_threshold_auto"
        ]
        (record,) = changed
        assert record["status"] == "unverified" and record["source"] == "live monitor"
        assert record["phase"] == "setup" and record["fit_invalidated"] is True
        assert isinstance(record["generation"], int)


class TestNothingStartsTrialsByItself:
    def test_closing_the_camera_is_a_cancelled_calibration(self, monkeypatch, tmp_path) -> None:
        # Tuned, then Pause: no fit was made, nothing is validated, and the
        # request is back. ESC there cancels the session.
        session = Session(monkeypatch, tmp_path, ["return", "escape"])
        session.hold_first_target()
        session.tune_then(lambda: session.rig.pressed.append("escape"))
        assert session.request.request() is False
        assert session.validated == 0
        assert session.said("The calibration was aborted")
        assert session.choices() == ["cancelled"]
        assert session.rig.monitor.fit_stale is not None

    def test_after_a_cancelled_one_a_fresh_calibration_starts_them(
        self, monkeypatch, tmp_path
    ) -> None:
        session = Session(monkeypatch, tmp_path, ["return", "return"])
        rig = session.rig
        session.hold_first_target()

        def close() -> None:
            rig.pressed.append("escape")
            rig.link.auto = True  # the next calibration runs by itself

        session.tune_then(close)
        assert session.request.request() is True
        assert rig.monitor.fit_stale is None
        assert session.validated == 1 and session.choices() == ["calibrated"]

    def test_a_failed_calibration_is_not_validated_and_blocks(self, monkeypatch, tmp_path) -> None:
        session = Session(monkeypatch, tmp_path, ["return", "escape"])
        session.rig.link.result_code = -1
        session.rig.link.result_message = "calibration_result: -1"
        session.hold_first_target()
        session.tune_then(session.resume)
        assert session.request.request() is False
        assert session.validated == 0
        assert session.said("NOT calibrated")
        assert session.choices() == ["cancelled"]

    def test_a_failed_validation_blocks_until_it_is_decided(self, monkeypatch, tmp_path) -> None:
        session = Session(monkeypatch, tmp_path, ["return", "escape"], [validation(error_deg=3.0)])
        session.hold_first_target()
        session.tune_then(session.resume)
        assert session.request.request() is False
        assert session.validated == 1
        assert session.said("its validation did not pass")
        assert session.choices() == ["cancelled"]

    def test_accepting_a_failed_validation_is_explicit(self, monkeypatch, tmp_path) -> None:
        session = Session(monkeypatch, tmp_path, ["return", "a"], [validation(error_deg=3.0)])
        session.hold_first_target()
        session.tune_then(session.resume)
        assert session.request.request() is True
        (choice,) = session.choices()
        assert choice != "calibrated"

    def test_an_aborted_validation_blocks_too(self, monkeypatch, tmp_path) -> None:
        session = Session(monkeypatch, tmp_path, ["return", "escape"], [validation(aborted=True)])
        assert session.request.request() is False
        assert session.said("its validation did not pass")

    def test_a_camera_action_at_the_request_is_refused(self, monkeypatch, tmp_path) -> None:
        # No calibration runs: nothing owns the tracker's keys, so nothing
        # is sent and nothing waits for the calibration that comes next.
        session = Session(monkeypatch, tmp_path, ["return"])
        rig = session.rig
        rig.click("pupil_threshold_auto")
        rig.click("image_request")
        assert all("not sent" in line for line in rig.monitor.service_live_monitor())
        assert session.request.request() is True
        assert rig.host_keys() == [ord("c"), ENTER, ESC]
        assert rig.settings() == []
