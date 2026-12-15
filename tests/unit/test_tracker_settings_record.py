"""Tracker settings on record (scientific review 2.4: B1-04, B2-09, B2-18).

What the rig asked of the eye tracker and what the device reports go into
session.json under ``eyetracker``: the sampling rate, the filters, the pupil
and corneal-reflection modes, the parser settings, the species, the IR
level, the firmware and library versions. A setting a device cannot report
is listed with the reason. The species mode is checked against the task's
subject kind, and the IR illuminator's range follows the species.

The devices are tests/fake_sdk.py's. Nothing here has run on hardware.
"""

from __future__ import annotations

import json
import logging

import numpy as np
import pytest
from pydantic import ValidationError
from test_builder import build
from test_trackpixx_recording import device, trial  # noqa: F401 - device is a fixture
from test_trackpixx_recording import rig as viewpixx_rig

from alhazen.config.models import (
    LED_INTENSITY_RANGE,
    LED_INTENSITY_RANGE_NHP,
    EyeTrackerConfig,
    Model,
    ir_refusal,
    led_intensity_range,
    led_intensity_rig_range,
)
from alhazen.core.events import EventSchema
from alhazen.devices.eyetracker import EyeLinkTracker, ViewPixxTracker, make_tracker
from alhazen.devices.eyetracker import eyelink as eyelink_module
from alhazen.devices.eyetracker.scripted import ScriptedTracker
from alhazen.devices.eyetracker.settings import (
    NO_READBACK,
    ReportedSettings,
    configured_settings,
    disagreements,
    end_record,
    settings_record,
    species_disagreement,
)
from alhazen.errors import ConfigError, TrackerError
from alhazen.session import builder as builder_module
from alhazen.session.eyetracker import (
    LED_INTENSITY_SETTING,
    SETTINGS_BY_NAME,
    EyeTrackerMonitor,
)
from alhazen.session.identity import record_tracker_settings
from alhazen.task.plan import TrialPlan
from alhazen.testing import FakeClock, FakeDisplay
from fake_sdk import install_fake_pylink
from support import COMPLETED, FRAME_S, SCREEN, RunForFrames, SessionHarness

UTC = "2026-01-01T00:00:00+00:00"


# ---------------------------------------------------------------------------
# What a TRACKPixx3 reports
# ---------------------------------------------------------------------------


class TestTheTrackpixxReportsItsSettings:
    def test_every_register_the_library_reads_is_reported(self, device):  # noqa: F811
        device.libdpx.led_level = 5
        device.libdpx.iris_size = 120
        tracker = viewpixx_rig(device, FakeClock())
        reported = tracker.reported_settings()
        assert reported.values["led_intensity"] == 5
        assert reported.values["iris_size_px"] == 120
        assert reported.values["median_filter"] is True
        assert reported.values["hdr"] is False
        # TPxGetDistance answers in mm; the cm value is that over 10.
        assert reported.values["distance_mm"] == 600
        assert reported.values["distance_cm"] == 60
        assert reported.read_by["distance_mm"] == "TPxGetDistance"
        assert (reported.values["lens"], reported.values["lens_mm"]) == (1, 50)
        assert reported.values["firmware_revision"] == device.libdpx.firmware_rev
        assert reported.values["part_number"] == 3410
        assert reported.read_by["led_intensity"] == "TPxGetLEDIntensity"
        assert reported.read_by["hdr"] == "TPxIsHDREnabledCall"

    def test_what_the_device_cannot_say_is_listed_with_the_reason(self, device):  # noqa: F811
        sent: list[tuple] = []
        device.libdpx.TPxSpecies = lambda *args: sent.append(args)
        tracker = viewpixx_rig(device, FakeClock(), species="nhp")
        assert sent == [(1, 1)]
        reported = tracker.reported_settings()
        # Asked for by the rig, and still not something the device reports.
        assert "species" not in reported.values
        assert "TPxSpecies" in reported.not_reported["species"]
        assert "TPxTrackingMode" in reported.not_reported["gaze_vector_mode"]
        assert "TPxSetSaccadeSpeed" in reported.not_reported["saccade_detection"]
        assert "TPxSetFixationSpeed" in reported.not_reported["fixation_detection"]
        assert "this session set none" in reported.not_reported["pupil_threshold"]
        # What the session wrote is said apart from what the device answered.
        assert reported.applied == {"species": "nhp"}

    def test_a_species_the_library_could_not_send_is_not_called_applied(
        self,
        device,  # noqa: F811
    ):
        # tests/fake_sdk.py's libdpx has no TPxSpecies, like an older pypixxlib.
        tracker = viewpixx_rig(device, FakeClock(), species="nhp")
        reported = tracker.reported_settings()
        assert reported.applied == {}
        assert "species" not in reported.values

    def test_a_pupil_threshold_this_session_set_is_applied_not_reported(
        self,
        device,  # noqa: F811
    ):
        tracker = viewpixx_rig(device, FakeClock(), pupil_threshold=40)
        reported = tracker.reported_settings()
        assert "pupil_threshold" not in reported.values
        assert "pupil_threshold" not in reported.read_by
        assert reported.applied == {"pupil_threshold": 40}
        assert "this session set one (applied)" in reported.not_reported["pupil_threshold"]
        record = settings_record(
            EyeTrackerConfig(backend="viewpixx", pupil_threshold=40),
            tracker,
            subject_kind=None,
            px_per_deg=40.0,
            utc=UTC,
        )
        assert "pupil_threshold" not in record["reported"]["values"]
        assert record["reported"]["applied"] == {"pupil_threshold": 40}
        assert record["configured"]["pupil_threshold"] == 40

    def test_an_applied_value_is_never_compared_as_a_readback(self):
        # The rig asks for 40 and the session "applied" 30: no readback
        # exists, so no disagreement can be claimed.
        reported = ReportedSettings(applied={"pupil_threshold": 30}, measured={"led_intensity": 2})
        configured = {"pupil_threshold": 40, "led_intensity": 5}
        assert disagreements(configured, reported) == []
        assert disagreements(configured, ReportedSettings(values={"led_intensity": 2})) != []

    def test_the_sampling_rate_is_measured_from_timestamps_and_never_a_readback(
        self,
        device,  # noqa: F811
    ):
        clock = FakeClock()
        tracker = viewpixx_rig(device, clock)
        trial(tracker, clock, 0)
        reported = tracker.reported_settings()
        assert "sampling_rate_hz" not in reported.values
        assert "libdpx has no call" in reported.not_reported["sampling_rate_hz"]
        estimate = reported.measured["sampling_rate_hz"]
        assert estimate["value"] == pytest.approx(2000.0)
        assert "device timestamps" in estimate["method"]
        assert estimate["intervals"] >= 50

    def test_the_estimate_follows_the_timestamps_not_a_nominal_rate(self):
        from alhazen.devices.eyetracker.trackpixx_recording import Continuity

        continuity = Continuity()
        assert continuity.rate_estimate() is None
        # A device stamping its samples 1 ms apart is reported as 1 kHz.
        continuity.accept(8000.0 + 0.001 * np.arange(200))
        estimate = continuity.rate_estimate()
        assert estimate["value"] == pytest.approx(1000.0)
        assert estimate["intervals"] == 199
        # Too few intervals to fix the period: still the median of those read.
        short = Continuity()
        short.accept(8000.0 + 0.004 * np.arange(6))
        assert short.rate_estimate()["value"] == pytest.approx(250.0)
        assert short.rate_estimate()["intervals"] == 5
        one = Continuity()
        one.accept(np.array([8000.0]))
        assert one.rate_estimate() is None

    def test_no_recording_no_estimate(self, device):  # noqa: F811
        tracker = viewpixx_rig(device, FakeClock(), recording_path="legacy_csv")
        reported = tracker.reported_settings()
        assert reported.measured == {}
        assert reported.not_reported["sampling_rate_hz"] == "libdpx has no call that reports it"

    def test_a_library_without_a_call_and_a_failed_read_do_not_stop_the_rest(
        self,
        device,  # noqa: F811
    ):
        tracker = viewpixx_rig(device, FakeClock())
        device.libdpx.TPxGetLens = None  # an older pypixxlib

        def failing() -> int:
            device.libdpx.error = "DPX_ERR_USB_REQ_FAILED"
            return 0

        device.libdpx.TPxGetDistance = failing
        reported = tracker.reported_settings()
        assert reported.not_reported["lens"] == "this VPixx library has no TPxGetLens"
        assert "DPX_ERR_USB_REQ_FAILED" in reported.not_reported["distance_mm"]
        assert "DPX_ERR_USB_REQ_FAILED" in reported.not_reported["distance_cm"]
        assert "lens_mm" not in reported.values
        assert reported.values["led_intensity"] == 6
        assert reported.values["firmware_revision"] == device.libdpx.firmware_rev


# ---------------------------------------------------------------------------
# What an EyeLink reports
# ---------------------------------------------------------------------------


@pytest.fixture
def host_pylink(monkeypatch):
    return install_fake_pylink(monkeypatch, FakeClock(start=10.0))


def eyelink_on(host_pylink) -> EyeLinkTracker:
    tracker = EyeLinkTracker(EyeTrackerConfig(backend="eyelink"), None, SCREEN, host_pylink.clock)
    tracker.connect()
    return tracker


class TestTheEyelinkReportsItsSettings:
    def test_the_host_pcs_answers_are_kept_as_it_gave_them(self, host_pylink):
        host_pylink.module.__version__ = "2.1.762.0"
        tracker = eyelink_on(host_pylink)
        reported = tracker.reported_settings()
        assert reported.values["sample_rate"] == "1000.00"
        assert reported.values["heuristic_filter"] == "1 2"
        assert reported.values["corneal_mode"] == "YES"
        assert reported.values["use_ellipse_fitter"] == "NO"
        assert reported.values["saccade_velocity_threshold"] == "30"
        assert reported.values["select_parser_configuration"] == "0"
        assert reported.values["elcl_tt_power"] == "2"
        assert reported.values["tracker_version"] == "EYELINK CL 5.15"
        assert reported.values["pylink_version"] == "2.1.762.0"
        assert reported.read_by["sample_rate"] == "readRequest('sample_rate')"
        (host,) = host_pylink.hosts
        assert tuple(host.read_requests) == eyelink_module.READ_VARIABLES
        assert reported.applied == {"edf_host_file": tracker.host_file}
        assert reported.measured == {}

    def test_the_first_unanswered_variable_ends_the_batch(self, host_pylink):
        tracker = eyelink_on(host_pylink)
        (host,) = host_pylink.hosts
        del host.variables["corneal_mode"]
        started = host_pylink.clock.now()
        reported = tracker.reported_settings()
        assert "corneal_mode" not in reported.values
        assert "no answer from the Host PC within 500 ms" in reported.not_reported["corneal_mode"]
        # Nothing after it is asked, so no late answer can be misread.
        assert host.read_requests[-1] == "corneal_mode"
        assert "not asked: corneal_mode was not answered" in reported.not_reported["active_eye"]
        assert "active_eye" not in reported.values
        # Everything before it stands, and one wait ran out, not sixteen.
        assert reported.values["sample_rate"] == "1000.00"
        assert reported.values["use_ellipse_fitter"] == "NO"
        assert host_pylink.clock.now() - started == pytest.approx(0.5, abs=0.01)
        assert "pylink_version" in reported.not_reported

    def test_a_late_answer_is_never_given_to_the_next_variable(self, host_pylink):
        tracker = eyelink_on(host_pylink)
        (host,) = host_pylink.hosts
        # The Host PC answers sample_rate 600 ms later: past the wait, and
        # into the slot the next variable's read would be looking at.
        host.read_delay_s["sample_rate"] = 0.6
        reported = tracker.reported_settings()
        assert host.read_requests == ["sample_rate"]
        assert "sample_rate" not in reported.values
        assert "1000.00" not in reported.values.values()
        assert set(reported.values) == {"tracker_version"}
        assert all(
            "not asked" in reported.not_reported[name] for name in eyelink_module.READ_VARIABLES[1:]
        )

    def test_the_fake_shows_what_the_stop_prevents(self, host_pylink):
        # The SDK-shaped slot, driven directly: ask A, give up, ask B, and
        # A's late answer is what a read of B returns.
        tracker = eyelink_on(host_pylink)
        (host,) = host_pylink.hosts
        host.read_delay_s["sample_rate"] = 0.6
        del host.variables["corneal_mode"]
        assert host.readRequest("sample_rate") == 0
        assert host.readReply() == ""
        host_pylink.clock.advance(0.5)
        assert host.readRequest("corneal_mode") == 0
        host_pylink.clock.advance(0.2)
        assert host.readReply() == "1000.00"
        assert tracker is not None

    def test_an_answer_inside_the_wait_is_taken(self, host_pylink):
        tracker = eyelink_on(host_pylink)
        (host,) = host_pylink.hosts
        host.read_delay_s["sample_rate"] = 0.3
        reported = tracker.reported_settings()
        assert reported.values["sample_rate"] == "1000.00"
        assert reported.values["elcl_tt_power"] == "2"
        assert len(host.read_requests) == len(eyelink_module.READ_VARIABLES)

    @pytest.mark.parametrize("blank", ["", "   ", None, 0])
    def test_an_empty_reply_is_no_reply(self, host_pylink, blank):
        tracker = eyelink_on(host_pylink)
        (host,) = host_pylink.hosts
        host.variables["heuristic_filter"] = blank
        reported = tracker.reported_settings()
        assert "heuristic_filter" not in reported.values
        assert "no answer" in reported.not_reported["heuristic_filter"]
        assert host.read_requests[-1] == "heuristic_filter"
        assert reported.values["elcl_tt_power"] == "2"

    def test_a_request_the_link_did_not_send_does_not_end_the_batch(self, host_pylink):
        tracker = eyelink_on(host_pylink)
        (host,) = host_pylink.hosts
        sent = host.readRequest

        def flaky(name: str) -> int:
            host.read_request_code = 27 if name == "elcl_tt_power" else 0
            return sent(name)

        host.readRequest = flaky
        reported = tracker.reported_settings()
        assert "link error code 27" in reported.not_reported["elcl_tt_power"]
        assert "elcl_tt_power" not in host.read_requests
        assert reported.values["heuristic_filter"] == "1 2"
        assert reported.values["screen_pixel_coords"] == "0 0 1919 1079"

    def test_a_dead_link_is_a_record_not_an_error(self, host_pylink):
        tracker = eyelink_on(host_pylink)
        (host,) = host_pylink.hosts
        host.link_down()
        reported = tracker.reported_settings()
        assert "readRequest() failed" in reported.not_reported["sample_rate"]
        assert "not asked" in reported.not_reported["screen_pixel_coords"]
        assert host.read_requests == []

    def test_a_reply_read_that_raises_ends_the_batch(self, host_pylink):
        tracker = eyelink_on(host_pylink)
        (host,) = host_pylink.hosts

        def broken() -> str:
            raise RuntimeError("link closed")

        host.readReply = broken
        reported = tracker.reported_settings()
        assert "readReply() failed" in reported.not_reported["sample_rate"]
        assert host.read_requests == ["sample_rate"]

    def test_a_pylink_without_reads_says_so(self, host_pylink):
        tracker = eyelink_on(host_pylink)
        (host,) = host_pylink.hosts
        host.readRequest = None
        reported = tracker.reported_settings()
        assert "no readRequest" in reported.not_reported["sample_rate"]

    def test_the_rig_can_name_the_variables_its_host_has(self, host_pylink):
        tracker = EyeLinkTracker(
            EyeTrackerConfig(
                backend="eyelink", eyelink_read_variables=("sample_rate", "active_eye")
            ),
            None,
            SCREEN,
            host_pylink.clock,
        )
        tracker.connect()
        (host,) = host_pylink.hosts
        reported = tracker.reported_settings()
        assert host.read_requests == ["sample_rate", "active_eye"]
        assert set(reported.values) == {"tracker_version", "sample_rate", "active_eye"}
        with pytest.raises(ValidationError, match="eyelink_read_variables"):
            EyeTrackerConfig(backend="viewpixx", eyelink_read_variables=("sample_rate",))

    def test_without_pylinks_clock_the_wait_is_on_the_wall(self, host_pylink, monkeypatch):
        monkeypatch.setattr(eyelink_module, "READ_REPLY_MS", 5)
        monkeypatch.delattr(host_pylink.module, "currentTime")
        tracker = eyelink_on(host_pylink)
        (host,) = host_pylink.hosts
        host.variables.clear()
        reported = tracker.reported_settings()
        assert host.read_requests == ["sample_rate"]
        assert "no answer" in reported.not_reported["sample_rate"]


# ---------------------------------------------------------------------------
# One record
# ---------------------------------------------------------------------------


class ReportingTracker(ScriptedTracker):
    """A stand-in device that reports settings, as a real backend does."""

    def __init__(self, clock: FakeClock, **values) -> None:
        super().__init__([], clock)
        self.values = {"sampling_rate_hz": 1000.0, "led_intensity": 6, **values}
        self.fails = False

    def reported_settings(self) -> ReportedSettings:
        if self.fails:
            raise RuntimeError("the cable is out")
        return ReportedSettings(
            values=dict(self.values),
            not_reported={"species": "the device cannot report it"},
            read_by={"led_intensity": "TPxGetLEDIntensity"},
        )


class TestTheRecord:
    def test_the_settings_2_1_to_2_3_recorded_sit_in_configured(self):
        cfg = EyeTrackerConfig(
            backend="viewpixx",
            accuracy_max_deg=0.8,
            validation_targets="held_out",
            sample_time="read",
            recording_path="legacy_csv",
            message_tags=True,
            species="nhp",
            led_intensity=12,
        )
        configured = configured_settings(cfg, 40.0)
        assert configured["mean_threshold_deg"] == 0.8
        assert configured["worst_threshold_deg"] == 1.6
        assert configured["limit_rule"] == cfg.accuracy_limit_rule
        assert (configured["drift_limit_deg"], configured["drift_limit_rule"]) == (
            0.8,
            "default accuracy_max_deg",
        )
        assert configured["validation_targets"] == "held_out"
        assert configured["sample_time"] == "read"
        assert configured["recording_path"] == "legacy_csv"
        assert configured["message_tags"] is True
        assert (configured["species"], configured["led_intensity"]) == ("nhp", 12)
        json.dumps(configured)

    def test_the_data_quality_summary_is_cut_from_the_same_record(self):
        clock = FakeClock()
        cfg = EyeTrackerConfig(backend="scripted", validate_after_calibration=False)
        monitor = EyeTrackerMonitor(
            ReportingTracker(clock),
            FakeDisplay(clock, FRAME_S),
            SCREEN,
            clock,
            cfg,
            poll_keys=lambda: [],
        )
        record = monitor.settings_record(None, UTC)
        assert monitor.data_quality_summary()["tracker"] == record["configured"]

    def test_a_setting_the_device_holds_differently_is_a_warning(self):
        cfg = EyeTrackerConfig(backend="viewpixx", led_intensity=4)
        record = settings_record(
            cfg, ReportingTracker(FakeClock()), subject_kind=None, px_per_deg=40.0, utc=UTC
        )
        (warning,) = record["warnings"]
        assert "led_intensity = 4" in warning and "reports 6" in warning
        assert "TPxGetLEDIntensity" in warning

    def test_a_tracker_that_reports_nothing_says_why(self):
        record = settings_record(
            EyeTrackerConfig(backend="scripted"),
            ScriptedTracker([], FakeClock()),
            subject_kind=None,
            px_per_deg=40.0,
            utc=UTC,
        )
        assert record["reported"]["values"] == {}
        assert record["reported"]["not_reported"] == {"all": NO_READBACK}
        assert record["reported"]["read_utc"] == UTC
        assert record["warnings"] == []

    def test_the_read_at_teardown_lists_what_changed(self):
        tracker = ReportingTracker(FakeClock())
        cfg = EyeTrackerConfig(backend="viewpixx")
        start = settings_record(cfg, tracker, subject_kind=None, px_per_deg=40.0, utc=UTC)
        tracker.values["led_intensity"] = 3
        end = end_record(start, tracker, "2026-01-01T01:00:00+00:00")
        assert end["changed"] == {"led_intensity": {"before_trial_1": 6, "teardown": 3}}
        assert end["when"] == "teardown"
        assert end["values"]["sampling_rate_hz"] == 1000.0


# ---------------------------------------------------------------------------
# Species and subject kind
# ---------------------------------------------------------------------------


class TestSpeciesAndSubjectKind:
    @pytest.mark.parametrize(
        ("species", "kind", "disagrees"),
        [
            ("nhp", "human", True),
            ("human", "monkey", True),
            ("nhp", "monkey", False),
            ("human", "human", False),
            (None, "human", False),
            ("nhp", None, False),
        ],
    )
    def test_a_mode_for_the_other_species_is_named(self, species, kind, disagrees):
        cfg = EyeTrackerConfig(backend="viewpixx", species=species)
        reason = species_disagreement(cfg, kind)
        assert (reason is not None) is disagrees
        record = settings_record(
            cfg, ScriptedTracker([], FakeClock()), subject_kind=kind, px_per_deg=40.0, utc=UTC
        )
        assert record["species"]["configured"] == species
        assert record["species"]["subject_kind"] == kind
        assert record["species"]["reported"] is None
        if species is None or kind is None:
            assert record["species"]["agrees"] is None
        else:
            assert record["species"]["agrees"] is (not disagrees)
        assert bool(record["warnings"]) is disagrees

    def test_nhp_with_a_human_says_what_the_mode_allows(self):
        reason = species_disagreement(EyeTrackerConfig(backend="viewpixx", species="nhp"), "human")
        assert reason is not None
        assert "should not be used with human participants" in reason
        assert "species: human" in reason

    def test_the_default_is_to_warn_and_refusing_is_a_choice(self):
        assert EyeTrackerConfig(backend="viewpixx").species_mismatch == "warn"
        assert (
            EyeTrackerConfig(backend="viewpixx", species_mismatch="refuse").species_mismatch
            == "refuse"
        )
        with pytest.raises(ValidationError, match="species_mismatch"):
            EyeTrackerConfig(backend="eyelink", species_mismatch="refuse")


class HumanParams(Model):
    n_trials: int = 1
    subject_kind: str = "human"


class UndeclaredParams(Model):
    n_trials: int = 1


class TestTheBuildRefusesOnlyWhenTheRigAsks:
    def handed(self, monkeypatch) -> list[ReportingTracker]:
        """The rig's tracker is a reporting stand-in, not a device."""
        made: list[ReportingTracker] = []

        def make(cfg, display, screen, clock, **kwargs):
            made.append(ReportingTracker(clock))
            return made[-1]

        monkeypatch.setattr(builder_module, "make_tracker", make)
        return made

    def test_refuse_stops_the_session_before_the_tracker_is_opened(self, tmp_path, monkeypatch):
        made = self.handed(monkeypatch)
        rig = EyeTrackerConfig(backend="viewpixx", species="nhp", species_mismatch="refuse")
        with pytest.raises(ConfigError, match="species_mismatch: refuse") as refused:
            build(tmp_path, EventSchema(()), rig_eyetracker=rig, task_params=HumanParams())
        assert "should not be used with human participants" in str(refused.value)
        assert made == []
        assert not list(tmp_path.rglob("session.json"))

    def test_refuse_lets_a_matching_species_through(self, tmp_path, monkeypatch):
        made = self.handed(monkeypatch)
        rig = EyeTrackerConfig(backend="viewpixx", species="human", species_mismatch="refuse")
        build(tmp_path, EventSchema(()), rig_eyetracker=rig, task_params=HumanParams()).run()
        assert len(made) == 1
        (card_path,) = tmp_path.rglob("session.json")
        record = json.loads(card_path.read_text(encoding="utf-8"))["eyetracker"]
        assert record["species"]["agrees"] is True
        assert record["configured"]["species_mismatch"] == "refuse"

    def test_warn_the_default_builds_and_runs(self, tmp_path, monkeypatch, caplog):
        made = self.handed(monkeypatch)
        rig = EyeTrackerConfig(backend="viewpixx", species="nhp")
        with caplog.at_level(logging.WARNING):
            build(tmp_path, EventSchema(()), rig_eyetracker=rig, task_params=HumanParams()).run()
        assert len(made) == 1
        (card_path,) = tmp_path.rglob("session.json")
        card = json.loads(card_path.read_text(encoding="utf-8"))
        assert card["status"] == "complete"
        assert card["eyetracker"]["species"]["agrees"] is False
        assert card["eyetracker"]["reported"]["values"]["led_intensity"] == 6
        assert "should not be used with human participants" in caplog.text


# ---------------------------------------------------------------------------
# The IR cap
# ---------------------------------------------------------------------------


ABOVE_HUMAN = (9, 12, 15)
# (rig species, the session's subject kind): everyone but a declared monkey
# on a rig that says species: nhp.
NOT_APPROVED = [
    ("nhp", "human"),
    ("nhp", None),
    ("human", "monkey"),
    ("human", "human"),
    (None, "monkey"),
    (None, None),
]


def led_calls(device) -> list[int]:  # noqa: F811
    """Every IR level the fake SDK was asked to write, by either route
    (pypixxlib's setLEDintensity, libdpx's TPxSetLEDIntensity)."""
    return list(device.libdpx.__dict__.get("led_calls", []))


def ir_tracker(device, clock, subject_kind, **cfg) -> ViewPixxTracker:  # noqa: F811
    """An unconnected TRACKPixx3 for a session whose subject is ``subject_kind``."""
    return ViewPixxTracker(
        EyeTrackerConfig(backend="viewpixx", **cfg),
        None,
        SCREEN,
        clock,
        background_gaze=False,
        subject_kind=subject_kind,
    )


def ir_monitor(tracker, clock, subject_kind, **cfg) -> tuple[EyeTrackerMonitor, list]:
    monitor = EyeTrackerMonitor(
        tracker,
        FakeDisplay(clock, FRAME_S),
        SCREEN,
        clock,
        EyeTrackerConfig(backend="viewpixx", **cfg),
        poll_keys=lambda: [],
        subject_kind=subject_kind,
    )
    emitted: list[tuple[str, dict]] = []
    monitor.emit = lambda name, payload: emitted.append((name, payload))
    return monitor, emitted


class TestTheIrCap:
    def test_the_range_needs_the_nhp_rig_and_a_declared_monkey(self):
        assert LED_INTENSITY_RANGE == (1, 8)
        assert LED_INTENSITY_RANGE_NHP == (1, 15)
        assert led_intensity_range("nhp", "monkey") == (1, 15)
        for species, kind in NOT_APPROVED:
            assert led_intensity_range(species, kind) == (1, 8)
        assert led_intensity_rig_range("nhp") == (1, 15)
        assert led_intensity_rig_range(None) == led_intensity_rig_range("human") == (1, 8)

    @pytest.mark.parametrize("level", ABOVE_HUMAN)
    def test_the_refusal_names_why_and_never_a_lower_level(self, level):
        assert ir_refusal("nhp", "monkey", level) is None
        assert ir_refusal("nhp", "monkey", 16) is not None
        assert ir_refusal("nhp", "human", 8) is None
        assert ir_refusal(None, None, None) is None
        human = ir_refusal("nhp", "human", level)
        assert "subject_kind is human" in human and "Nothing was sent" in human
        unknown = ir_refusal("nhp", None, level)
        assert "declares no subject_kind" in unknown

    @pytest.mark.parametrize("species", [None, "human"])
    def test_a_rig_file_above_eight_needs_the_nhp_mode(self, species):
        assert EyeTrackerConfig(backend="viewpixx", species=species, led_intensity=8)
        with pytest.raises(ValidationError, match="only with species: nhp"):
            EyeTrackerConfig(backend="viewpixx", species=species, led_intensity=9)

    def test_a_rig_file_in_the_nhp_mode_takes_up_to_fifteen(self):
        assert EyeTrackerConfig(backend="viewpixx", species="nhp", led_intensity=15)
        with pytest.raises(ValidationError, match="led_intensity must be in 1-15"):
            EyeTrackerConfig(backend="viewpixx", species="nhp", led_intensity=16)
        with pytest.raises(ValidationError, match="led_intensity must be in 1-15"):
            EyeTrackerConfig(backend="viewpixx", species="nhp", led_intensity=0)


class TestNoIrAboveTheHumanRangeAtStartup:
    @pytest.mark.parametrize("kind", ["human", None])
    @pytest.mark.parametrize("level", ABOVE_HUMAN)
    def test_connect_refuses_before_the_device_is_opened(self, device, kind, level):  # noqa: F811
        tracker = ir_tracker(device, FakeClock(), kind, species="nhp", led_intensity=level)
        with pytest.raises(TrackerError, match="above the human range"):
            tracker.connect()
        # Nothing opened, selected, woken or written.
        assert device.libdpx.selected is None
        assert device.libdpx.awake is False
        assert device.led_intensity is None
        assert led_calls(device) == []

    @pytest.mark.parametrize(("species", "kind"), NOT_APPROVED)
    def test_configure_sends_no_level_above_eight_to_anyone_not_approved(
        self,
        device,  # noqa: F811
        species,
        kind,
    ):
        # A config that reached the backend without the rig file's check
        # (built in code): the backend's own gate still holds.
        clock = FakeClock()
        tracker = ir_tracker(device, clock, kind, species=species)
        tracker.connect()
        object.__setattr__(tracker._cfg, "led_intensity", 12)
        with pytest.raises(TrackerError, match="above the human range"):
            tracker.configure(SCREEN, clock)
        assert device.led_intensity is None
        assert led_calls(device) == []

    def test_the_level_is_refused_not_lowered(self, device):  # noqa: F811
        tracker = ir_tracker(device, FakeClock(), "human", species="nhp", led_intensity=12)
        with pytest.raises(TrackerError):
            tracker.connect()
        assert tracker._cfg.led_intensity == 12
        assert led_calls(device) == []

    @pytest.mark.parametrize("level", ABOVE_HUMAN)
    def test_a_declared_monkey_on_an_nhp_rig_gets_the_level_asked_for(
        self,
        device,  # noqa: F811
        level,
    ):
        clock = FakeClock()
        tracker = ir_tracker(device, clock, "monkey", species="nhp", led_intensity=level)
        tracker.connect()
        tracker.configure(SCREEN, clock)
        assert device.led_intensity == level
        assert led_calls(device) == [level]

    @pytest.mark.parametrize("kind", ["human", None, "monkey"])
    def test_a_level_in_the_human_range_is_applied_for_anyone(self, device, kind):  # noqa: F811
        clock = FakeClock()
        tracker = ir_tracker(device, clock, kind, species="nhp", led_intensity=8)
        tracker.connect()
        tracker.configure(SCREEN, clock)
        assert led_calls(device) == [8]

    @pytest.mark.parametrize("params", ["human", "undeclared"])
    def test_the_build_refuses_before_a_tracker_is_made(
        self,
        tmp_path,
        monkeypatch,
        device,  # noqa: F811
        params,
    ):
        made: list[object] = []
        monkeypatch.setattr(
            builder_module,
            "make_tracker",
            lambda *a, **k: made.append(a) or ScriptedTracker([], a[3]),
        )
        rig = EyeTrackerConfig(backend="viewpixx", species="nhp", led_intensity=12)
        task_params = HumanParams() if params == "human" else UndeclaredParams()
        with pytest.raises(ConfigError, match="above the human range") as refused:
            build(tmp_path, EventSchema(()), rig_eyetracker=rig, task_params=task_params)
        assert "The session is not started" in str(refused.value)
        assert made == []
        assert device.libdpx.selected is None
        assert led_calls(device) == []
        assert not list(tmp_path.rglob("session.json"))

    def test_the_build_hands_the_tracker_the_subject_kind(self, tmp_path, monkeypatch):
        seen: list[dict] = []

        def make(cfg, display, screen, clock, **kwargs):
            seen.append(kwargs)
            return ReportingTracker(clock)

        monkeypatch.setattr(builder_module, "make_tracker", make)
        rig = EyeTrackerConfig(backend="viewpixx", species="human", led_intensity=8)
        build(tmp_path, EventSchema(()), rig_eyetracker=rig, task_params=HumanParams()).run()
        assert seen[0]["subject_kind"] == "human"
        (card_path,) = tmp_path.rglob("session.json")
        record = json.loads(card_path.read_text(encoding="utf-8"))["eyetracker"]
        assert record["led_intensity_range"] == [1, 8]

    def test_make_tracker_passes_it_to_the_trackpixx3(self):
        clock = FakeClock()
        tracker = make_tracker(
            EyeTrackerConfig(backend="viewpixx", species="nhp"),
            None,
            SCREEN,
            clock,
            subject_kind="monkey",
        )
        assert tracker._subject_kind == "monkey"
        default = make_tracker(EyeTrackerConfig(backend="viewpixx"), None, SCREEN, clock)
        assert default._subject_kind is None


class TestNoIrAboveTheHumanRangeFromTheLiveSetters:
    @pytest.mark.parametrize(("species", "kind"), NOT_APPROVED)
    @pytest.mark.parametrize("level", ABOVE_HUMAN)
    def test_the_backend_setter_makes_no_sdk_call(self, device, species, kind, level):  # noqa: F811
        device.libdpx.led_register_max = 15
        clock = FakeClock()
        tracker = ir_tracker(device, clock, kind, species=species)
        tracker.connect()
        tracker.configure(SCREEN, clock)
        with pytest.raises(ValueError, match="above the human range"):
            tracker.set_led_intensity(level)
        assert led_calls(device) == []
        assert device.libdpx.led_level == 6

    @pytest.mark.parametrize(("species", "kind"), NOT_APPROVED)
    def test_the_live_monitor_makes_no_sdk_call_and_records_nothing(
        self,
        device,  # noqa: F811
        species,
        kind,
    ):
        device.libdpx.led_register_max = 15
        clock = FakeClock()
        tracker = ir_tracker(device, clock, kind, species=species)
        tracker.connect()
        tracker.configure(SCREEN, clock)
        cfg = {} if species is None else {"species": species}
        monitor, emitted = ir_monitor(tracker, clock, kind, **cfg)
        setting = SETTINGS_BY_NAME[LED_INTENSITY_SETTING]
        assert monitor.setting_bounds(setting) == (1, 8)
        line = monitor.change_setting(setting, 12)
        assert "not changed" in line and "above the human range" in line
        assert led_calls(device) == []
        assert device.libdpx.led_level == 6
        assert emitted == []

    def test_the_monitor_holds_it_even_over_a_backend_that_would_not(self):
        # A tracker that takes any level (an experiment's own): the monitor
        # still does not ask it.
        clock = FakeClock()

        class TakesAnything(ScriptedTracker):
            asked: list[int] = []

            def led_intensity(self) -> int:
                return 6

            def set_led_intensity(self, level: int) -> int:
                self.asked.append(level)
                return level

        tracker = TakesAnything([], clock)
        monitor, emitted = ir_monitor(tracker, clock, "human", species="nhp")
        line = monitor.change_setting(SETTINGS_BY_NAME[LED_INTENSITY_SETTING], 12)
        assert "not changed" in line
        assert tracker.asked == [] and emitted == []

    @pytest.mark.parametrize("level", ABOVE_HUMAN)
    def test_a_declared_monkey_on_an_nhp_rig_can_be_given_it(self, device, level):  # noqa: F811
        device.libdpx.led_register_max = 15
        clock = FakeClock()
        tracker = ir_tracker(device, clock, "monkey", species="nhp")
        tracker.connect()
        tracker.configure(SCREEN, clock)
        monitor, emitted = ir_monitor(tracker, clock, "monkey", species="nhp")
        setting = SETTINGS_BY_NAME[LED_INTENSITY_SETTING]
        assert monitor.setting_bounds(setting) == (1, 15)
        line = monitor.change_setting(setting, level)
        assert "set to" in line
        assert led_calls(device) == [level]
        assert device.libdpx.led_level == level
        ((name, payload),) = emitted
        assert name == "TRACKER_SETTING"
        # The fields this event always had; the camera setup's are beside them.
        assert {key: payload[key] for key in ("setting", "value", "previous")} == {
            "setting": "led_intensity",
            "value": level,
            "previous": 6,
        }
        with pytest.raises(ValueError, match=r"\[1, 15\]"):
            tracker.set_led_intensity(16)
        assert led_calls(device) == [level]


# ---------------------------------------------------------------------------
# session.json
# ---------------------------------------------------------------------------


def card_of(harness: SessionHarness) -> dict:
    return json.loads(harness.paths.session_json_path.read_text(encoding="utf-8"))


class TestSessionJsonListsThem:
    def run(self, tmp_path, tracker, cfg=None, **kwargs) -> SessionHarness:
        harness = SessionHarness(
            tmp_path,
            tracker=tracker,
            clock=tracker._clock,
            eyetracker_config=cfg
            or EyeTrackerConfig(backend="scripted", validate_after_calibration=False),
            **kwargs,
        )
        harness.runner.run()
        return harness

    def test_the_card_lists_what_was_asked_and_what_the_device_reports(self, tmp_path):
        tracker = ReportingTracker(FakeClock(), pupil_mode="CENTROID", firmware="5.15")
        card = card_of(self.run(tmp_path, tracker))
        record = card["eyetracker"]
        assert record["schema_version"] == 1
        assert record["backend"] == "scripted"
        assert record["configured"]["mean_threshold_deg"] == 1.0
        assert record["configured"]["drift_limit_rule"] == "default accuracy_max_deg"
        assert record["configured"]["validation_targets"] == "calibration"
        reported = record["reported"]
        assert reported["when"] == "before trial 1"
        assert reported["values"] == {
            "sampling_rate_hz": 1000.0,
            "led_intensity": 6,
            "pupil_mode": "CENTROID",
            "firmware": "5.15",
        }
        assert reported["not_reported"] == {"species": "the device cannot report it"}
        assert reported["read_utc"].endswith("+00:00")
        end = record["reported_at_end"]
        assert end["when"] == "teardown"
        assert end["values"] == reported["values"]
        assert end["changed"] == {}
        assert card["status"] == "complete"

    def test_a_setting_changed_during_the_session_shows_at_teardown(self, tmp_path):
        tracker = ReportingTracker(FakeClock())
        harness = SessionHarness(
            tmp_path / "run",
            tracker=tracker,
            clock=tracker._clock,
            build_trial=lambda setup: self.change_then_run(tracker, setup),
        )
        harness.runner.run()
        end = card_of(harness)["eyetracker"]["reported_at_end"]
        assert end["changed"] == {"led_intensity": {"before_trial_1": 6, "teardown": 3}}

    @staticmethod
    def change_then_run(tracker, setup):
        tracker.values["led_intensity"] = 3
        return TrialPlan(phases=[RunForFrames(2, COMPLETED, emit_on_enter="FIX_ON")])

    def test_a_device_that_will_not_answer_is_recorded_and_the_session_runs(self, tmp_path, caplog):
        tracker = ReportingTracker(FakeClock())
        tracker.fails = True
        with caplog.at_level(logging.WARNING):
            harness = self.run(tmp_path, tracker)
        card = card_of(harness)
        assert card["status"] == "complete"
        assert len(harness.recorder.trials) == 2
        reported = card["eyetracker"]["reported"]
        assert reported["values"] == {}
        assert "the cable is out" in reported["not_reported"]["all"]
        assert "did not report its settings" in caplog.text

    def test_a_card_that_cannot_be_rewritten_does_not_stop_the_session(
        self, tmp_path, monkeypatch, caplog
    ):
        import alhazen.session.runner as runner_module

        def refuse(path, record):
            raise OSError("the disk is full")

        monkeypatch.setattr(runner_module, "record_tracker_settings", refuse)
        with caplog.at_level(logging.WARNING):
            harness = self.run(tmp_path, ReportingTracker(FakeClock()))
        card = card_of(harness)
        assert card["status"] == "complete"
        assert len(harness.recorder.trials) == 2
        assert "eyetracker" not in card
        assert "could not be recorded in session.json" in caplog.text

    def test_species_against_the_subject_is_warned_about_and_recorded(self, tmp_path, caplog):
        cfg = EyeTrackerConfig(backend="viewpixx", species="nhp")
        with caplog.at_level(logging.WARNING):
            harness = self.run(
                tmp_path,
                ReportingTracker(FakeClock()),
                cfg,
                task_params={"subject_kind": "human"},
            )
        card = card_of(harness)
        assert card["status"] == "complete"
        assert len(harness.recorder.trials) == 2
        record = card["eyetracker"]
        assert record["species"] == {
            "configured": "nhp",
            "reported": None,
            "subject_kind": "human",
            "agrees": False,
        }
        assert "should not be used with human participants" in record["warnings"][0]
        assert "eye tracker settings: the rig sets the TRACKPixx3 to species: nhp" in caplog.text

    def test_a_session_without_a_tracker_has_no_such_key(self, tmp_path):
        harness = SessionHarness(tmp_path)
        harness.runner.run()
        assert "eyetracker" not in card_of(harness)

    def test_the_writer_keeps_the_rest_of_the_card(self, tmp_path):
        path = tmp_path / "session.json"
        path.write_text(json.dumps({"schema_version": 1, "task": "t"}), encoding="utf-8")
        record_tracker_settings(path, {"backend": "eyelink"})
        assert json.loads(path.read_text(encoding="utf-8")) == {
            "schema_version": 1,
            "task": "t",
            "eyetracker": {"backend": "eyelink"},
        }
