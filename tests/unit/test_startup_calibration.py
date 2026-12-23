"""The calibration request before trial 1.

The regression: a tracker that already held a calibration — a TRACKPixx3
keeps one across runs, an EyeLink's lives on its Host PC — started its trials
without anyone being asked. Now a real tracker always gets the request,
calibrating is the default, reuse is an explicit and recorded choice offered
only when this rig's own record fits, and an aborted or failed calibration
never falls through to trials on the old model.
"""

from __future__ import annotations

import json

import pytest

from alhazen.config.models import EyeTrackerConfig, MonitorConfig
from alhazen.devices.eyetracker.procedures import TargetError, ValidationResult
from alhazen.devices.eyetracker.protocol import CalibrationResult, CalibrationTarget
from alhazen.session.startup_calibration import (
    CalibrationLedger,
    StartupCalibration,
    asks_for_calibration,
    ledger_entry,
    previous_calibration,
)

MONITOR = MonitorConfig(
    width_px=1920, height_px=1080, width_cm=52.0, distance_cm=57.0, refresh_rate_hz=60.0
)
VIEWPIXX = EyeTrackerConfig(backend="viewpixx")
EYELINK = EyeTrackerConfig(backend="eyelink")


def result(ok=True, aborted=False, note="", targets=()):
    return CalibrationResult(
        ok=ok,
        layout="HV5",
        n_targets=5,
        eye="both",
        advance="manual",
        t=1.0,
        note=note,
        aborted=aborted,
        targets=tuple(targets),
    )


def validation(error_deg=0.2, *, missed=0, aborted=False, fault=""):
    """The validation after a calibration: two targets at ``error_deg``
    (limit 1 degree), ``missed`` more that were not measured."""
    targets = [TargetError((0.0, 0.0), (0.0, 0.0), error_deg, 6)] * (0 if fault else 2)
    targets += [TargetError((0.0, 0.0), None, None, 0)] * missed
    return ValidationResult(tuple(targets), 1.0, t=2.0, aborted=aborted or bool(fault), fault=fault)


class Device:
    """A tracker that can say whether it holds a calibration (TRACKPixx3)."""

    def __init__(self, holds=True):
        self.holds = holds

    def calibration_state(self):
        return self.holds


class HostTracker:
    """A tracker that cannot say (EyeLink: the Host PC owns it)."""


class Monitor:
    """EyeTrackerMonitor's calibrate(): answers from a script, and validates
    a calibration that was not aborted or failed as the real one does
    (``validate_after_calibration``) — from ``validations``, one per such
    calibration, or with a validation that passed when the script has none
    left. A None in the script is a validation that did not run."""

    def __init__(self, results, device=None, ledger=None, cfg=VIEWPIXX, validations=()):
        self.results = list(results)
        self.validations = list(validations)
        self.validation = None
        self.calls = 0
        self.validated = 0
        self.device = device
        self.ledger = ledger
        self.cfg = cfg

    def calibrate(self):
        self.calls += 1
        outcome = self.results.pop(0)
        self.validation = None  # a new calibration clears the one before it
        if cfg_validates(self.cfg) and not outcome.aborted and outcome.ok is not False:
            self.validation = self.validations.pop(0) if self.validations else validation()
        if self.device is not None and not outcome.aborted:
            self.device.holds = outcome.ok is True
        if outcome.ok is True and self.ledger is not None:
            self.ledger.append(
                ledger_entry(outcome, self.cfg, MONITOR, subject="s01", session=2, run_dir="run")
            )
        return outcome

    def validate(self):
        """EyeTrackerMonitor.validate(): of the model the tracker holds now."""
        self.validated += 1
        self.validation = self.validations.pop(0) if self.validations else validation()
        return self.validation


def cfg_validates(cfg):
    return cfg.validate_after_calibration and not cfg.validation_on_command


class Keys:
    """The keyboard: a list of batches, one per poll; the first poll (the
    drain before the request shows) returns `buffered`."""

    def __init__(self, presses, buffered=(), pad=35):
        # Each press comes after `pad` empty polls (10 ms each on the fake
        # clock), past the request's 0.3 s arming window, as a person's does.
        self.batches = [list(buffered)]
        for key in presses:
            self.batches += [[]] * pad + [[key] if key else []]
        self.idle = 0

    def __call__(self):
        if self.batches:
            return self.batches.pop(0)
        self.idle += 1
        if self.idle > 1000:
            raise AssertionError("the request is still waiting for a key nobody pressed")
        return []


class Clock:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def wait(self, s):
        self.t += s


def make(
    tmp_path,
    presses,
    *,
    results=(),
    tracker=None,
    cfg=VIEWPIXX,
    record=None,
    subject="s01",
    buffered=(),
    pad=35,
    validations=(),
):
    ledger = CalibrationLedger(tmp_path / "calibrations" / "rig-lab.jsonl")
    if record is not None:
        ledger.append(record)
    tracker = tracker if tracker is not None else Device()
    monitor = Monitor(
        results,
        device=tracker if isinstance(tracker, Device) else None,
        ledger=ledger,
        cfg=cfg,
        validations=validations,
    )
    shown, events, clock = [], [], Clock()
    request = StartupCalibration(
        monitor=monitor,
        tracker=tracker,
        cfg=cfg,
        screen_monitor=MONITOR,
        ledger=ledger,
        subject=subject,
        session=2,
        show=lambda title, body: shown.append((title, body)),
        poll_keys=Keys(presses, buffered, pad),
        emit=lambda name, payload: events.append((name, payload)),
        wait=clock.wait,
        now=clock.now,
    )
    return request, monitor, shown, events, ledger


def good_record(**changes):
    entry = ledger_entry(
        result(targets=[CalibrationTarget((0.0, 0.0), (1.0, 1.0), (2.0, 0.0), 0.2, 0.3)]),
        VIEWPIXX,
        MONITOR,
        subject="s01",
        session=1,
        run_dir="old-run",
    )
    return {**entry, **changes}


class TestTheRequestIsAlwaysMade:
    def test_a_held_calibration_still_gets_the_request_and_enter_calibrates(self, tmp_path):
        """The bug: the device held one, so nobody was asked."""
        request, monitor, shown, events, _ = make(
            tmp_path, ["return"], results=[result()], record=good_record()
        )
        assert request.request() is True
        assert monitor.calls == 1
        assert shown[0][0] == "CALIBRATE BEFORE TRIALS"
        assert events == [("CALIBRATION_CHOICE", events[0][1])]
        assert events[0][1]["choice"] == "calibrated"

    def test_reuse_is_explicit_recorded_and_runs_no_calibration(self, tmp_path):
        request, monitor, shown, events, _ = make(tmp_path, ["r"], record=good_record())
        assert request.request() is True
        assert monitor.calls == 0
        assert events[0][1]["choice"] == "reused previous"
        assert events[0][1]["previous"]["record"]["run_dir"] == "old-run"
        body = shown[0][1]
        assert "R           reuse the previous calibration" in body
        assert "mean error 0.25°, worst 0.30°" in body

    def test_escape_cancels_the_session(self, tmp_path):
        request, monitor, _shown, events, _ = make(tmp_path, ["escape"])
        assert request.request() is False
        assert monitor.calls == 0 and events[0][1]["choice"] == "cancelled"

    def test_a_key_already_buffered_or_pressed_at_once_cannot_answer(self, tmp_path):
        """The launch keypress, or an impatient R, must not reuse anything:
        the buffer is drained before the request shows, and a key inside the
        first 0.3 s is dropped. 40 empty polls of 10 ms pass the window."""
        presses = ["r"] + [None] * 40 + ["return"]
        request, monitor, _shown, events, _ = make(
            tmp_path, presses, results=[result()], record=good_record(), buffered=["r"], pad=0
        )
        assert request.request() is True
        assert monitor.calls == 1 and events[0][1]["choice"] == "calibrated"


class TestNothingFallsThroughToTheOldModel:
    def test_an_aborted_calibration_asks_again(self, tmp_path):
        request, monitor, shown, events, _ = make(
            tmp_path,
            ["c", "c"],
            results=[result(ok=None, aborted=True, note="ESC at target 2"), result()],
        )
        assert request.request() is True
        assert monitor.calls == 2
        assert "aborted (ESC at target 2)" in shown[1][1]
        assert [e[1]["choice"] for e in events] == ["calibrated"]

    def test_a_failed_calibration_withdraws_reuse_where_the_device_now_holds_none(self, tmp_path):
        request, monitor, shown, events, _ = make(
            tmp_path,
            ["c", "r", "escape"],
            results=[result(ok=False, note="no eye")],
            record=good_record(),
        )
        assert request.request() is False
        assert "NOT calibrated: no eye" in shown[1][1]
        assert "reuse the previous calibration" not in shown[1][1]
        assert [e[1]["choice"] for e in events] == ["cancelled"]

    def test_an_unknown_outcome_is_accepted_only_explicitly(self, tmp_path):
        request, monitor, shown, events, ledger = make(
            tmp_path,
            ["return", "a"],
            results=[result(ok=None, note="no reply")],
            tracker=HostTracker(),
            cfg=EYELINK,
        )
        assert request.request() is True
        assert events[0][1]["choice"] == "accepted with unknown outcome"
        assert "A           accept" in shown[1][1]
        assert ledger.last() is None  # an unknown outcome is never offered for reuse later


class TestAGoodCalibrationStillHasToValidate:
    """B1-05: the tracker saying the fit took is not the validation saying
    it measures well. Trials wait for one or for a recorded decision."""

    FAILED = validation(20.0)

    def test_a_failed_validation_brings_the_request_back(self, tmp_path):
        request, monitor, shown, events, _ = make(
            tmp_path, ["return", "escape"], results=[result()], validations=[self.FAILED]
        )
        assert request.request() is False
        assert monitor.calls == 1
        # No "calibrated" on the record: the only choice made was to cancel.
        assert [e[1]["choice"] for e in events] == ["cancelled"]
        asked_again = shown[1][1]
        assert "its validation did not pass" in asked_again
        assert "20.00" in asked_again
        assert "A           accept the calibration without a passed validation" in asked_again

    def test_calibrating_again_and_passing_starts_the_trials(self, tmp_path):
        request, monitor, _, events, _ = make(
            tmp_path,
            ["return", "return"],
            results=[result(), result()],
            validations=[self.FAILED, validation(0.3)],
        )
        assert request.request() is True
        assert monitor.calls == 2
        assert [e[1]["choice"] for e in events] == ["calibrated"]
        assert "on_failed_validation" not in events[0][1]

    def test_accepting_it_is_explicit_and_recorded_with_the_numbers(self, tmp_path, caplog):
        request, monitor, _, events, _ = make(
            tmp_path, ["return", "a"], results=[result()], validations=[self.FAILED]
        )
        assert request.request() is True
        assert monitor.calls == 1
        name, payload = events[0]
        assert name == "CALIBRATION_CHOICE" and len(events) == 1
        assert payload["choice"] == "accepted without a passed validation"
        assert "its validation did not pass" in payload["reason"]
        record = payload["on_failed_validation"]
        assert record["mean_error_deg"] == pytest.approx(20.0)
        assert record["max_error_deg"] == pytest.approx(20.0)
        assert record["threshold_deg"] == 1.0
        assert record["n_missed"] == 0 and record["n_targets"] == 2
        assert record["aborted"] is False and record["fault"] is None
        json.dumps(payload)
        assert "accepted by the operator" in caplog.text

    def test_reusing_it_instead_is_recorded_with_the_numbers_too(self, tmp_path):
        # The fit is on the ledger from the moment it took, so after its
        # validation fails R offers that same fit. R validates it again;
        # failing again, going on under it is the same override as A.
        request, monitor, _, events, _ = make(
            tmp_path,
            ["return", "r", "a"],
            results=[result()],
            validations=[self.FAILED, self.FAILED],
            record=good_record(),
        )
        assert request.request() is True
        assert monitor.validated == 1
        payload = events[0][1]
        assert payload["choice"] == "reused previous without a passed validation"
        assert len(events) == 1
        assert "whose validation did not pass" in payload["reason"]
        assert payload["on_failed_validation"]["mean_error_deg"] == pytest.approx(20.0)
        json.dumps(payload)

    def test_a_does_nothing_before_there_is_something_to_accept(self, tmp_path):
        request, monitor, _, events, _ = make(
            tmp_path, ["a", "return"], results=[result()], record=good_record()
        )
        assert request.request() is True
        assert events[0][1]["choice"] == "calibrated"

    @pytest.mark.parametrize(
        ("outcome", "said"),
        [
            (validation(0.2, aborted=True), "aborted"),
            (validation(0.2, missed=1), "missed"),
            (validation(fault="the tracker returned the same gaze sample"), "tracker fault"),
            (None, "no validation of it ran"),
        ],
    )
    def test_aborted_missed_faulted_or_absent_is_not_a_pass_either(self, tmp_path, outcome, said):
        request, monitor, shown, events, _ = make(
            tmp_path, ["return", "a"], results=[result()], validations=[outcome]
        )
        assert request.request() is True
        assert said in shown[1][1]
        payload = events[0][1]
        assert payload["choice"] == "accepted without a passed validation"
        assert said in payload["reason"]
        if outcome is None:
            assert "on_failed_validation" not in payload
        else:
            assert payload["on_failed_validation"]["aborted"] is outcome.aborted
            assert payload["on_failed_validation"]["fault"] == (outcome.fault or None)

    def test_a_calibration_after_the_failed_one_withdraws_the_accept(self, tmp_path):
        # Calibrate (validation fails), calibrate again (aborted): A must not
        # accept the first one now, whose validation is no longer the latest.
        request, monitor, shown, events, _ = make(
            tmp_path,
            ["return", "return", "a", "escape"],
            results=[result(), result(aborted=True, note="ESC")],
            validations=[self.FAILED],
        )
        assert request.request() is False
        assert [e[1]["choice"] for e in events] == ["cancelled"]

    def test_a_rig_that_asks_for_no_validation_is_not_held_to_one(self, tmp_path):
        cfg = EyeTrackerConfig(backend="viewpixx", validate_after_calibration=False)
        request, monitor, _, events, _ = make(tmp_path, ["return"], results=[result()], cfg=cfg)
        assert monitor.validation is None
        assert request.request() is True
        assert events[0][1]["choice"] == "calibrated"

    def test_an_unknown_outcome_accepted_says_so_when_its_validation_failed(self, tmp_path):
        request, monitor, _, events, _ = make(
            tmp_path,
            ["return", "a"],
            results=[result(ok=None, note="no reply")],
            tracker=HostTracker(),
            cfg=EYELINK.model_copy(update={"validation_on_command": False}),
            validations=[self.FAILED],
        )
        assert request.request() is True
        payload = events[0][1]
        assert payload["choice"] == "accepted with unknown outcome"
        assert payload["on_failed_validation"]["mean_error_deg"] == pytest.approx(20.0)


class TestWhatIsSaidAboutThePrevious:
    def test_no_record_says_so_and_offers_no_reuse(self, tmp_path):
        previous = previous_calibration(
            Device(), VIEWPIXX, MONITOR, CalibrationLedger(tmp_path / "x.jsonl"), "s01"
        )
        assert previous.held is True and previous.reusable is False
        text = "\n".join(previous.lines())
        assert "recorded on this rig: none" in text and "neither whose it is" in text

    def test_an_eyelink_cannot_say_and_that_is_said(self, tmp_path):
        ledger = CalibrationLedger(tmp_path / "x.jsonl")
        ledger.append(good_record(backend="eyelink", host_ip="100.1.1.1"))
        previous = previous_calibration(HostTracker(), EYELINK, MONITOR, ledger, "s01")
        assert previous.held is None and previous.reusable is True
        assert "cannot say" in previous.lines()[0]
        assert "cannot check" in previous.reason

    def test_a_record_without_errors_has_no_invented_quality(self, tmp_path):
        ledger = CalibrationLedger(tmp_path / "x.jsonl")
        ledger.append(good_record(mean_error_deg=None, max_error_deg=None))
        text = "\n".join(previous_calibration(Device(), VIEWPIXX, MONITOR, ledger, "s01").lines())
        assert "quality: not reported by this tracker" in text

    @pytest.mark.parametrize(
        ("changes", "subject", "why"),
        [
            ({"distance_cm": 60.0}, "s01", "distance_cm"),
            ({"layout": "HV9"}, "s01", "layout"),
            ({}, "s02", "another subject"),
            ({"ok": None}, "s01", "did not report success"),
        ],
    )
    def test_reuse_needs_the_same_setup_subject_and_a_success(
        self, tmp_path, changes, subject, why
    ):
        ledger = CalibrationLedger(tmp_path / "x.jsonl")
        ledger.append(good_record(**changes))
        previous = previous_calibration(Device(), VIEWPIXX, MONITOR, ledger, subject)
        assert previous.reusable is False and why in previous.reason

    def test_a_device_holding_none_is_never_offered(self, tmp_path):
        ledger = CalibrationLedger(tmp_path / "x.jsonl")
        ledger.append(good_record())
        previous = previous_calibration(Device(holds=False), VIEWPIXX, MONITOR, ledger, "s01")
        assert previous.reusable is False and "holds none" in previous.reason

    def test_an_unreadable_newest_line_withdraws_reuse(self, tmp_path):
        """The record before a cut-off line is not the latest calibration:
        offering it would offer the wrong one."""
        path = tmp_path / "x.jsonl"
        path.write_text(json.dumps(good_record()) + "\n{cut off", encoding="utf-8")
        previous = previous_calibration(Device(), VIEWPIXX, MONITOR, CalibrationLedger(path), "s01")
        assert previous.reusable is False and "cannot be read" in previous.reason


class TestWhoIsAsked:
    @pytest.mark.parametrize(
        ("backend", "from_rig", "attended", "asked"),
        [
            ("eyelink", True, True, True),
            ("viewpixx", True, True, True),
            ("mouse_sim", True, True, False),
            ("scripted", True, True, False),
            ("viewpixx", False, True, False),  # handed in: simulate's autopilot, a replay
            ("eyelink", True, False, False),  # nobody at the keyboard
        ],
    )
    def test_only_the_rigs_own_real_tracker_with_someone_there(
        self, backend, from_rig, attended, asked
    ):
        cfg = EyeTrackerConfig(backend=backend)
        assert asks_for_calibration(tracker_from_rig=from_rig, cfg=cfg, attended=attended) is asked
        assert asks_for_calibration(tracker_from_rig=True, cfg=None, attended=True) is False


class TestTheRealAdapters:
    """With the SDK fakes: what each real backend lets the request know."""

    def test_a_trackpixx3_holding_a_calibration_reports_it(self, monkeypatch, tmp_path):
        from alhazen.devices.eyetracker.viewpixx import ViewPixxTracker
        from alhazen.testing import FakeClock
        from fake_sdk import install_fake_pypixxlib
        from support import SCREEN

        device = install_fake_pypixxlib(monkeypatch)
        device.holds_calibration = True
        tracker = ViewPixxTracker(VIEWPIXX, None, SCREEN, FakeClock(), background_gaze=False)
        tracker.connect()
        tracker.configure(SCREEN, tracker._clock)
        try:
            ledger = CalibrationLedger(tmp_path / "x.jsonl")
            previous = previous_calibration(tracker, VIEWPIXX, MONITOR, ledger, "s01")
            # Held, but alhazen recorded nothing: asked, and reuse not offered.
            assert previous.held is True and previous.reusable is False
            ledger.append(good_record())
            assert previous_calibration(tracker, VIEWPIXX, MONITOR, ledger, "s01").reusable
            device.holds_calibration = False
            assert not previous_calibration(tracker, VIEWPIXX, MONITOR, ledger, "s01").reusable
        finally:
            tracker.shutdown(None)

    def test_an_eyelink_has_no_state_to_read(self, monkeypatch, tmp_path):
        from alhazen.devices.eyetracker.eyelink import EyeLinkTracker
        from alhazen.testing import FakeClock
        from fake_sdk import install_fake_pylink
        from support import SCREEN

        install_fake_pylink(monkeypatch, FakeClock(start=10.0))
        tracker = EyeLinkTracker(EYELINK, None, SCREEN, FakeClock())
        tracker.connect()
        assert getattr(tracker, "calibration_state", None) is None
        previous = previous_calibration(
            tracker, EYELINK, MONITOR, CalibrationLedger(tmp_path / "x.jsonl"), "s01"
        )
        assert previous.held is None and previous.reusable is False


class TestTheSessionWiring:
    """A built session (simulated rig) with the request wired into its
    runner: cancel starts no trial; a calibration is recorded and trials run."""

    def build(self, tmp_path, presses, results):
        from tests.unit.test_builder import build, read_table

        from alhazen.core.events import EventSchema

        runner = build(tmp_path, EventSchema(()))
        ledger = CalibrationLedger(tmp_path / "ledger.jsonl")
        clock = Clock()
        request = StartupCalibration(
            monitor=Monitor(results),
            tracker=Device(),
            cfg=VIEWPIXX,
            screen_monitor=MONITOR,
            ledger=ledger,
            subject="t01",
            session=1,
            show=lambda t, b: None,
            poll_keys=Keys(presses),
            wait=clock.wait,
            now=clock.now,
        )
        # The builder wires this for a rig's own real tracker with a keyboard;
        # a simulated rig has neither, so the test hands it over the same way.
        runner._startup_calibration = request
        request.emit = runner._emit_session_event
        return runner, read_table

    def test_cancel_runs_no_trial(self, tmp_path):
        runner, read_table = self.build(tmp_path, ["escape"], [])
        runner.run()
        assert read_table(tmp_path, "trials") == []
        events = [row["event"] for row in read_table(tmp_path, "events")]
        assert "CALIBRATION_CHOICE" in events and "TRIAL_START" not in events

    def test_a_calibration_then_the_trials(self, tmp_path):
        runner, read_table = self.build(tmp_path, ["return"], [result()])
        runner.run()
        assert len(read_table(tmp_path, "trials")) == 1


class TestEveryCalibrationIsRecorded:
    """Through the real EyeTrackerMonitor: the hook the builder uses to keep
    the ledger hears every calibration that took, and only those."""

    def monitor(self, outcome):
        from alhazen.display.simulated import SimulatedDisplay
        from alhazen.session.eyetracker import EyeTrackerMonitor
        from alhazen.testing import FakeClock
        from support import SCREEN

        class Tracker:
            def calibrate(self):
                return outcome

        cfg = EyeTrackerConfig(backend="viewpixx", validate_after_calibration=False)
        return EyeTrackerMonitor(
            Tracker(), SimulatedDisplay(60.0), SCREEN, FakeClock(), cfg, poll_keys=lambda: []
        )

    @pytest.mark.parametrize(
        ("outcome", "recorded"),
        [
            (result(), 1),
            (result(ok=False), 0),
            (result(ok=None, aborted=True), 0),
            (result(ok=None), 0),
        ],
    )
    def test_only_a_calibration_that_took(self, outcome, recorded):
        heard = []
        monitor = self.monitor(outcome)
        monitor.on_calibrated = heard.append
        monitor.calibrate()
        assert len(heard) == recorded

    def test_a_ledger_that_cannot_be_written_does_not_undo_the_calibration(self, caplog):
        monitor = self.monitor(result())

        def full_disk(_result):
            raise OSError("No space left on device")

        monitor.on_calibrated = full_disk
        events = []
        monitor.emit = lambda name, payload: events.append((name, payload))
        assert monitor.calibrate().ok is True
        assert "not recorded in the rig's calibration ledger" in events[0][1]["ledger"]
        assert "No space left" in caplog.text


class PageQueue:
    """The live monitor's queue for the request: each poll hands over the next
    batch of command names, accepted under "waiting"."""

    def __init__(self, batches):
        self.batches = [list(b) for b in batches]
        self.acks: list = []

    def poll_commands(self):
        from alhazen.live_monitor.runtime import LiveMonitorCommand

        names = self.batches.pop(0) if self.batches else []
        return [LiveMonitorCommand(f"p{i}", n, status="waiting") for i, n in enumerate(names)]

    def publish_commands(self, records):
        self.acks.append(records)


def with_page(request, batches):
    from alhazen.session.operator_commands import Capabilities, OperatorCommands

    queue = PageQueue(batches)
    operator = OperatorCommands(queue)
    events: list = []
    operator.bind(
        emit=lambda n, p: events.append((n, p)),
        capabilities=Capabilities(tracker=True),
        clock=Clock(),
    )
    published: list = []
    request.operator = operator
    request.publish = lambda status, message=None: published.append(
        (status, message, operator.controls(status))
    )
    return operator, events, published


class TestThePageAnswersTheRequest:
    """2026-10-17: the calibration request answers the live monitor's buttons
    as its keys, so the operator need not click into the subject's window."""

    def test_calibrate_from_the_page(self, tmp_path):
        request, monitor, _shown, events, _ = make(tmp_path, [], results=[result()])
        _op, acks, published = with_page(request, [[], ["calibrate"]])
        assert request.request() is True
        assert monitor.calls == 1
        assert events[0][1]["choice"] == "calibrated"
        status, _message, controls = published[0]
        assert status == "waiting"
        assert controls["available"] == ["calibrate", "quit"]
        assert [(p["name"], p["result"]) for _, p in acks] == [("calibrate", "applied")]

    def test_reuse_is_offered_on_the_page_only_when_r_is(self, tmp_path):
        request, monitor, _shown, events, _ = make(tmp_path, [], record=good_record())
        _op, _acks, published = with_page(request, [["reuse_calibration"]])
        assert request.request() is True
        assert monitor.calls == 0
        assert events[0][1]["choice"] == "reused previous"
        assert "reuse_calibration" in published[0][2]["available"]

    def test_the_pages_quit_cancels_without_the_second_escape(self, tmp_path):
        request, monitor, _shown, events, _ = make(tmp_path, [])
        asked: list = []
        request.confirm_quit = lambda: asked.append(1) or False
        operator, _acks, _published = with_page(request, [["quit"]])
        assert request.request() is False
        assert asked == [] and events[0][1]["choice"] == "cancelled"
        # The offer is gone once the request is answered.
        assert operator.controls("waiting")["available"] == []

    def test_escape_is_asked_and_a_no_keeps_the_request(self, tmp_path):
        request, monitor, shown, events, _ = make(tmp_path, ["escape", "r"], record=good_record())
        answers = iter([False])
        request.confirm_quit = lambda: next(answers)
        assert request.request() is True
        assert events[0][1]["choice"] == "reused previous"
        assert len(shown) == 2  # drawn again after the quit was taken back

    def test_escape_confirmed_cancels(self, tmp_path):
        request, _monitor, _shown, events, _ = make(tmp_path, ["escape"])
        request.confirm_quit = lambda: True
        assert request.request() is False
        assert events[0][1]["choice"] == "cancelled"


class TestValidateAgainAtTheRequest:
    """V is named and taken only after a validation there did not pass; it
    never starts the trials by itself."""

    def test_v_is_not_named_or_taken_before_a_calibration(self, tmp_path):
        request, monitor, shown, events, _ = make(tmp_path, ["v", "escape"])
        request.confirm_quit = lambda: True
        assert request.request() is False
        assert monitor.validated == 0
        assert not [body for _, body in shown if "\nV  " in body]

    def test_v_after_a_failed_validation_runs_one_more_and_a_starts(self, tmp_path):
        request, monitor, shown, events, _ = make(
            tmp_path,
            ["return", "v", "a"],
            results=[result(True)],
            validations=[validation(3.0), validation(0.2)],
        )
        assert request.request() is True
        assert monitor.calls == 1 and monitor.validated == 1
        assert any("V to validate it again" in body for _, body in shown)
        assert "now passes. A starts the trials" in shown[-1][1]
        assert events[0][1]["choice"] == "calibrated"

    def test_an_aborted_calibration_names_no_v_and_validates_nothing(self, tmp_path):
        request, monitor, shown, events, _ = make(
            tmp_path, ["return", "v", "escape"], results=[result(None, aborted=True)]
        )
        request.confirm_quit = lambda: True
        assert request.request() is False
        assert monitor.validated == 0 and monitor.validation is None
        assert "validate" not in shown[-1][1].lower()


class TestTheValidationWaitsForTheCommand:
    """The validation after an EyeLink calibration waits for
    Validate (validation_on_command), then runs; one that
    passes starts the trials, as the automatic one did."""

    ON = VIEWPIXX.model_copy(update={"validation_on_command": True})

    def test_nothing_is_validated_before_v(self, tmp_path):
        request, monitor, shown, events, _ = make(
            tmp_path, ["return", "escape"], results=[result()], cfg=self.ON
        )
        assert request.request() is False
        assert monitor.validated == 0
        assert "Press V to validate" in shown[1][1]
        assert "V   Validate" in shown[1][1]
        assert [e[1]["choice"] for e in events] == ["cancelled"]

    def test_v_validates_and_a_pass_starts_the_trials(self, tmp_path):
        request, monitor, _, events, _ = make(
            tmp_path,
            ["return", "a", "r", "v"],
            results=[result()],
            cfg=self.ON,
            validations=[validation(0.3)],
        )
        assert request.request() is True
        assert monitor.calls == 1 and monitor.validated == 1
        assert [e[1]["choice"] for e in events] == ["calibrated"]

    @pytest.mark.parametrize("from_page", [False, True])
    def test_validation_owns_v_when_the_quit_binding_collides(self, tmp_path, from_page):
        request, monitor, shown, _, _ = make(
            tmp_path,
            [] if from_page else ["return", "v"],
            results=[result()],
            cfg=self.ON,
            validations=[validation(0.3)],
        )
        request.quit_keys = ("v",)
        request.confirm_quit = lambda: pytest.fail("validate opened quit confirmation")
        if from_page:
            with_page(request, [["calibrate"], ["validate"]])
        assert request.request() is True
        assert monitor.validated == 1
        assert "ESC   Cancel" in shown[-1][1]

    def test_a_failed_validation_keeps_the_request_and_v_again_can_pass(self, tmp_path):
        request, monitor, shown, events, _ = make(
            tmp_path,
            ["return", "v", "v"],
            results=[result()],
            cfg=self.ON,
            validations=[validation(20.0), validation(0.3)],
        )
        assert request.request() is True
        assert monitor.validated == 2
        assert "did not pass" in shown[2][1]
        assert [e[1]["choice"] for e in events] == ["calibrated"]
