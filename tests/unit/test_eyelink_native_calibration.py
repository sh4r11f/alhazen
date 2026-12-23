"""An EyeLink calibration run by the session, from the live monitor.

The whole chain: the page's click, the session's command queue, the
calibration's offer, the tracker's command source, the drive
(eyelink_drive.py) and the keys ``doTrackerSetup()`` is handed. The tracker
is the stand-in of test_devices_eyelink.py; what a real one does with the
keys is for the rig (docs/eye-tracker.md).

No key is waited for in the subject's window (``fake_psychopy.keys`` stays
empty: a wait there fails the test), and nothing is typed anywhere.
"""

# ruff: noqa: F811 - the imported fixtures are named again as test arguments
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from test_devices_eyelink import (  # noqa: F401 - the two fixtures are used by name
    BACKSPACE,
    ENTER,
    ESC,
    SPACE,
    FakeDisplay,
    fake_psychopy,
    fake_pylink,
)

from alhazen.config.models import EyeTrackerConfig
from alhazen.core.commands import chord_name
from alhazen.devices.eyetracker.camera_setup import CameraRequest
from alhazen.devices.eyetracker.eyelink import EyeLinkTracker
from alhazen.devices.eyetracker.eyelink_result import NO_REPLY
from alhazen.live_monitor.controls import KNOWN_COMMANDS, LABELS
from alhazen.live_monitor.runtime import LiveMonitorCommand
from alhazen.session.eyetracker import EyeTrackerMonitor
from alhazen.session.operator_commands import ORDER, Capabilities, OperatorCommands
from alhazen.session.procedure_control import ProcedureControl
from alhazen.testing import FakeClock
from support import SCREEN

FIXTURE = Path(__file__).parents[1] / "fixtures" / "live_monitor_controls.json"


class Page:
    """The live monitor's page: clicks ``clicks`` in order, each once the one
    before it has been answered and its button is on, as somebody reading
    the page does. ``when`` holds a click back until it is true."""

    def __init__(self, clicks: list[str], when: Any = None) -> None:
        self.clicks = list(clicks)
        self.when = when or (lambda name: True)
        self.sent = 0
        self.waiting: str | None = None
        self.ready = False
        self.operator: OperatorCommands | None = None
        self.answers: dict[str, tuple[str, str]] = {}

    def poll_commands(self) -> list[LiveMonitorCommand]:
        if self.waiting is not None or not self.clicks:
            return []
        name = self.clicks[0]
        assert self.operator is not None
        if not self.ready:
            # Somebody sees the page, then clicks: the click arrives at a
            # later read than the one that showed what it answers.
            self.ready = name in self.operator.controls("calibrating")["available"] and self.when(
                name
            )
            return []
        self.ready = False
        self.clicks.pop(0)
        self.sent += 1
        self.waiting = f"c{self.sent}"
        return [LiveMonitorCommand(self.waiting, name, status="calibrating")]

    def publish_commands(self, records: list[dict]) -> None:
        for record in records:
            self.answers[record["request_id"]] = (record["name"], record["result"])
            if record["request_id"] == self.waiting:
                self.waiting = None

    def results(self) -> list[tuple[str, str]]:
        return list(self.answers.values())


class Rig:
    def __init__(self, fake_pylink, clicks: list[str] = (), when: Any = None, **cfg: Any) -> None:
        self.cfg = EyeTrackerConfig(
            backend="eyelink",
            **{
                "calibration_opens_camera": False,
                "validation_on_command": False,
                "calibration_type": "HV3",
                "validate_after_calibration": True,
                **cfg,
            },
        )
        self.clock = FakeClock()
        self.display = FakeDisplay()
        self.tracker = EyeLinkTracker(self.cfg, self.display, SCREEN, self.clock)
        self.tracker.connect()
        self.tracker.configure(SCREEN, self.clock)
        self.connection = fake_pylink.connections[-1]
        self.connection.clock = self.clock
        self.page = Page(list(clicks), when)
        self.operator = OperatorCommands(self.page)
        self.page.operator = self.operator
        self.events: list[tuple[str, dict]] = []
        self.operator.bind(
            emit=lambda name, payload: self.events.append((name, payload)),
            capabilities=Capabilities(tracker=True),
            clock=self.clock,
        )
        self.monitor = EyeTrackerMonitor(
            self.tracker, self.display, SCREEN, self.clock, self.cfg, poll_keys=lambda: []
        )
        self.views: list[dict] = []
        self.published: list[tuple[str, str]] = []
        self.controls: list[dict] = []

        def publish(status: str, message: str) -> None:
            self.published.append((status, message))
            self.controls.append(self.operator.controls(status))

        self.monitor.publisher = publish
        self.monitor.emit = lambda name, payload: self.events.append((name, payload))
        self.monitor.control = ProcedureControl(
            operator=self.operator,
            screen=SCREEN,
            clock=self.clock,
            publish_view=self.views.append,
            camera=lambda: {"live": False, "has_frames": False, "reason": "off"},
            trial_index=lambda: 1,
            gaze_sink=lambda batch: True,
        )
        # The session's own validation, counted and not run: it is the
        # procedures' test that walks it (test_eyetracker_procedures.py).
        self.validations = 0

        def validate(**kwargs: Any) -> None:
            self.validations += 1

        self.monitor.validate = validate  # type: ignore[method-assign]

    def keys(self) -> list[int]:
        return [key for _, key in self.connection.keys_received]

    def words(self) -> str:
        """Everything the page was told during the calibration."""
        said = [message for _, message in self.published]
        said += [json.dumps(view) for view in self.views]
        said += [json.dumps(block) for block in self.controls]
        return "\n".join(said)


class TestOneClick:
    def test_auto_advance_goes_from_the_click_to_a_validated_fit(
        self, fake_pylink, fake_psychopy
    ) -> None:
        # The rig's tracker: no result code, 'calibration_result: 0' as text.
        rig = Rig(fake_pylink, calibration_advance="auto", calibration_type="HV9")
        rig.connection.text_only = True
        result = rig.monitor.calibrate()
        # Nothing was clicked or pressed after Calibrate.
        assert rig.page.sent == 0
        assert rig.keys() == [ord("c"), ENTER, ESC]
        assert result.ok is True and result.verdict == "calibrated"
        assert result.host_calibration.code == NO_REPLY
        assert result.host_calibration.message == "calibration_result: 0"
        # The session's own validation follows: once.
        assert rig.validations == 1
        assert rig.display.texts == []

    def test_the_record_keeps_the_code_and_the_text_as_evidence(
        self, fake_pylink, fake_psychopy
    ) -> None:
        rig = Rig(fake_pylink, calibration_advance="auto")
        rig.connection.text_only = True
        rig.monitor.calibrate()
        (payload,) = [payload for name, payload in rig.events if name == "CALIBRATION"]
        assert payload["ok"] is True and payload["aborted"] is False
        fit = payload["host_calibration"]
        assert (fit["ok"], fit["code"], fit["no_reply"]) == (None, NO_REPLY, True)
        assert fit["message"] == "calibration_result: 0"
        assert "3 of 3 targets taken, fit accepted" in payload["note"]

    def test_manual_advance_is_resume_per_target_from_the_page(
        self, fake_pylink, fake_psychopy
    ) -> None:
        rig = Rig(fake_pylink, ["resume"] * 3)
        target = {"clicked": None}

        def a_new_target(name: str) -> bool:
            up = (rig.connection.up, rig.connection.taken)
            if rig.connection.up is None or up == target["clicked"]:
                return False
            target["clicked"] = up
            return True

        rig.page.when = a_new_target
        result = rig.monitor.calibrate()
        assert rig.keys() == [ord("c"), SPACE, SPACE, SPACE, ENTER, ESC]
        assert rig.page.results() == [("resume", "applied")] * 3
        assert result.ok is True
        assert rig.validations == 1

    def test_back_from_the_page_goes_back_one_target(self, fake_pylink, fake_psychopy) -> None:
        rig = Rig(fake_pylink, ["resume", "back", "resume", "resume", "resume"])
        target = {"clicked": None}

        def a_new_target(name: str) -> bool:
            up = (rig.connection.up, rig.connection.taken, len(rig.connection.keys_received))
            if rig.connection.up is None or up == target["clicked"]:
                return False
            target["clicked"] = up
            return True

        rig.page.when = a_new_target
        result = rig.monitor.calibrate()
        assert rig.keys() == [ord("c"), SPACE, BACKSPACE, SPACE, SPACE, SPACE, ENTER, ESC]
        assert result.ok is True


class TestNothingFollowsWhatIsNotAFit:
    def test_rebinding_pause_to_space_does_not_take_manual_advance(
        self, fake_pylink, fake_psychopy
    ) -> None:
        rig = Rig(fake_pylink, [])
        rig.tracker.set_keyboard_pause_keys(("space",), lambda: [])
        assert rig.tracker._keyboard_commands["space"] == "resume"
        assert rig.tracker._keyboard_commands["escape"] == "pause"

    def test_a_chord_bound_elsewhere_is_not_a_calibration_key(
        self, fake_pylink, fake_psychopy
    ) -> None:
        rig = Rig(fake_pylink, [])
        rig.tracker.set_keyboard_pause_keys(("p",), lambda: [], ("p", "ctrl+space"))
        rig.tracker._in_setup = True
        bindings = rig.tracker._calibration_key_bindings()
        assert chord_name("space", {"ctrl": True}, bindings) == "ctrl+space"
        assert chord_name("space", {"shift": True}, bindings) == "space"

    def test_pause_mid_walk_abandons_it_and_nothing_is_validated(
        self, fake_pylink, fake_psychopy
    ) -> None:
        rig = Rig(fake_pylink, ["resume", "pause"], calibration_type="HV9")
        rig.page.when = lambda name: rig.connection.up is not None
        result = rig.monitor.calibrate()
        assert result.aborted and result.ok is None
        assert ENTER not in list(rig.keys())
        assert rig.validations == 0

    def test_a_tracker_that_leaves_early_is_not_validated(self, fake_pylink, fake_psychopy) -> None:
        rig = Rig(fake_pylink, calibration_advance="auto")
        rig.connection.leaves_after = 2
        result = rig.monitor.calibrate()
        assert result.ok is False
        assert "left its calibration after 2 of 3 targets" in result.note
        assert rig.validations == 0

    def test_a_tracker_that_does_not_enter_is_not_validated(
        self, fake_pylink, fake_psychopy
    ) -> None:
        rig = Rig(fake_pylink)
        rig.connection.refuses_calibration = True
        result = rig.monitor.calibrate()
        assert result.ok is False and rig.validations == 0

    def test_a_lost_link_is_not_validated(self, fake_pylink, fake_psychopy) -> None:
        rig = Rig(fake_pylink, calibration_advance="auto")
        rig.connection.link_dies_after = 1
        result = rig.monitor.calibrate()
        assert result.ok is False and "link to the tracker was lost" in result.note
        assert rig.validations == 0

    def test_a_reported_failure_is_not_validated(self, fake_pylink, fake_psychopy) -> None:
        rig = Rig(fake_pylink, calibration_advance="auto")
        rig.connection.text_only = True
        rig.connection.result_message = "calibration_result: -1"
        result = rig.monitor.calibrate()
        assert result.ok is False and rig.validations == 0

    def test_a_second_calibration_starts_clean(self, fake_pylink, fake_psychopy) -> None:
        # A fit, then an abandoned one: the first one's result is not the second's.
        rig = Rig(fake_pylink, calibration_advance="auto")
        assert rig.monitor.calibrate().ok is True
        rig.connection.sendCommand("enable_automatic_calibration = NO")
        rig.tracker.set_calibration_advance("manual")
        rig.page.clicks = ["pause"]
        rig.page.when = lambda name: rig.connection.up is not None
        second = rig.monitor.calibrate()
        assert second.aborted and rig.validations == 1


class TestThePageShowsOneProcedure:
    def test_the_walks_controls_are_the_native_ones(self, fake_pylink, fake_psychopy) -> None:
        rig = Rig(fake_pylink, calibration_advance="auto")
        rig.monitor.calibrate()
        during = [block for block in rig.controls if "back" in block["shown"]]
        assert during
        for block in during:
            walk = block["available"]
            assert set(walk) <= {"resume", "back", "pause", "manual_reward"}
            assert {"resume", "back", "pause"} <= set(walk)
            # The camera has no buttons among the procedure's: one panel.
            assert not [name for name in block["shown"] if "camera" in name]

    def test_no_host_command_and_no_host_wording_reaches_the_page(
        self, fake_pylink, fake_psychopy
    ) -> None:
        rig = Rig(fake_pylink, calibration_advance="auto")
        rig.monitor.calibrate()
        assert not [name for name in (*ORDER, *KNOWN_COMMANDS, *LABELS) if "host" in name]
        assert not [label for label in LABELS.values() if "Host" in label]
        words = rig.words()
        for phrase in ("Host", "host_", "setup screen", "finish setup", "accept result"):
            assert phrase not in words, phrase

    def test_the_picture_gets_the_targets_as_the_tracker_shows_them(
        self, fake_pylink, fake_psychopy
    ) -> None:
        rig = Rig(fake_pylink, calibration_advance="auto")
        rig.monitor.calibrate()
        counts = [len(view["shapes"]) for view in rig.views]
        assert counts and max(counts) == 3

    def test_the_camera_section_is_used_from_the_page(self, fake_pylink, fake_psychopy) -> None:
        # The Camera setup panel's named actions, then the procedure's own
        # Resume: the image, a threshold, and the calibration from target 1.
        rig = Rig(fake_pylink, ["resume"], calibration_advance="auto")
        # The stand-in takes targets by itself only once the image was opened.
        rig.connection.on_turn = lambda host, turn: setattr(host, "auto", host.camera)
        actions = [("image_request", "calibration"), ("pupil_threshold_auto", "setup")]

        def requests() -> list[CameraRequest]:
            if not actions or rig.monitor.camera_phase != actions[0][1]:
                return []
            name, phase = actions.pop(0)
            generation = rig.monitor.setup.generation
            return [CameraRequest(name, f"a-{name}", generation=generation, phase=phase)]

        rig.monitor.requests_source = requests
        rig.page.when = lambda name: not actions and rig.keys().count(ord("a")) > 0
        result = rig.monitor.calibrate()
        assert rig.keys()[:5] == [ord("c"), ESC, ENTER, ord("a"), ord("c")]
        assert rig.page.results() == [("resume", "applied")]
        settings = [payload for name, payload in rig.events if name == "TRACKER_SETTING"]
        assert [(s["action"], s["status"]) for s in settings] == [
            ("image_request", "unverified"),
            ("pupil_threshold_auto", "unverified"),
        ]
        assert result.ok is True and rig.validations == 1

    def test_the_page_tests_draw_from_what_this_session_publishes(
        self, fake_pylink, fake_psychopy
    ) -> None:
        """tests/js/live_monitor_controls.test.mjs draws an EyeLink
        calibration's buttons from the fixture's ``eyelink_calibration``."""
        rig = Rig(fake_pylink, calibration_advance="auto")
        rig.monitor.calibrate()
        during = [block for block in rig.controls if "back" in block["shown"]]
        fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        assert fixture["eyelink_calibration"] == during[0]


class TestAStepThatKeepsFailing:
    def test_the_calibration_is_ended_as_a_failure_not_left_spinning(
        self, fake_pylink, fake_psychopy
    ):
        from test_devices_eyelink import configured

        tracker, connection, _ = configured(fake_pylink)

        def broken(accepted):
            raise ValueError("the page's command source broke")

        tracker.set_command_source(broken)
        result = tracker.calibrate()
        assert result.ok is False and not result.aborted
        assert "the page's command source broke" in result.note
        assert connection.exits >= 1


class TestWhatThePageIsTold:
    def test_pause_is_acknowledged_as_abandoning_with_no_other_trackers_warning(
        self, fake_pylink, fake_psychopy
    ):
        rig = Rig(fake_pylink, ["pause"])
        rig.monitor.calibrate()
        (applied,) = [p for name, p in rig.events if p.get("name") == "pause"]
        assert "the calibration is abandoned: no fit is made" in str(applied)
        assert "TRACKPixx3" not in str(applied)

    def test_the_validation_after_it_does_not_show_the_calibrations_targets(
        self, fake_pylink, fake_psychopy
    ):
        rig = Rig(fake_pylink, calibration_advance="auto")
        rig.monitor.calibrate()
        rig.monitor.control.begin("validation", rig.tracker, rig.cfg)
        assert rig.views[-1]["procedure"]["targets_as_shown"] is False


class TestATargetTheTrackerDoesNotTake:
    """The rig's run: Resume applied three times, still target 1 of 9. The
    tracker takes a target only while it sees a steady eye and says nothing
    when it does not, so a SPACE sent is never counted as a target taken."""

    def test_resume_with_no_eye_stays_at_target_1_and_says_it_was_not_taken(
        self, fake_pylink, fake_psychopy, caplog
    ) -> None:
        rig = Rig(fake_pylink, ["resume", "resume", "resume", "pause"], calibration_type="HV9")
        rig.connection.no_eye = True
        asked = {"at": None}

        def spaced(name: str) -> bool:
            # Pause comes once the tracker has had the time it is given.
            if name != "pause":
                if asked["at"] is None:
                    asked["at"] = rig.clock.now()
                return True
            return rig.clock.now() - asked["at"] > 2.0

        rig.page.when = spaced
        with caplog.at_level("INFO"):
            result = rig.monitor.calibrate()
        # Every SPACE reached the tracker; none took the target.
        assert rig.keys()[:4] == [ord("c"), SPACE, SPACE, SPACE]
        assert rig.connection.taken == 0
        assert rig.page.results()[:3] == [("resume", "applied")] * 3
        said = rig.words()
        assert "target 1 of 9 · not taken" in said
        assert "target 2 of 9" not in said
        assert "sees a steady eye" in said
        assert "has not taken it" in caplog.text
        assert "asked ['resume'], sent ['space']" in caplog.text
        # Abandoned at target 1: no fit, nothing validated.
        assert result.aborted and result.ok is not True
        assert "abandoned at target 1 of 9" in result.note
        assert rig.validations == 0

    def test_the_acknowledgement_says_sent_not_taken(self, fake_pylink, fake_psychopy) -> None:
        rig = Rig(fake_pylink, ["resume", "pause"])
        rig.connection.no_eye = True
        rig.monitor.calibrate()
        (resume,) = [p for _, p in rig.events if p.get("name") == "resume"]
        assert "SPACE sent to the tracker" in str(resume)
        assert "accepts the target" not in str(resume)

    def test_a_target_taken_in_time_is_never_called_not_taken(
        self, fake_pylink, fake_psychopy
    ) -> None:
        rig = Rig(fake_pylink, ["resume"] * 3)
        clicked = {"up": None}

        def a_new_target(name: str) -> bool:
            up = (rig.connection.up, rig.connection.taken)
            if rig.connection.up is None or up == clicked["up"]:
                return False
            clicked["up"] = up
            return True

        rig.page.when = a_new_target
        assert rig.monitor.calibrate().ok is True
        assert "· not taken" not in rig.words()

    def test_the_calibration_after_an_abandoned_one_runs_to_a_fit(
        self, fake_pylink, fake_psychopy
    ) -> None:
        rig = Rig(fake_pylink, ["resume", "pause"], calibration_type="HV9")
        rig.connection.no_eye = True
        assert rig.monitor.calibrate().aborted
        # The eye is there now, and the same session calibrates again.
        rig.connection.no_eye = False
        rig.tracker.set_calibration_advance("auto")
        result = rig.monitor.calibrate()
        assert result.ok is True and "9 of 9 targets taken" in result.note
        assert rig.validations == 1

    def test_a_resume_clicked_before_a_target_is_up_waits_for_the_target(
        self, fake_pylink, fake_psychopy
    ) -> None:
        # Clicked at once, as the calibration opens: no target yet.
        rig = Rig(fake_pylink, ["resume"])
        answered_with: list[int] = []
        rig.connection.on_turn = lambda host, turn: (
            answered_with.append(len(rig.keys()))
            if rig.page.answers and not answered_with
            else None
        )
        rig.connection.no_eye = True
        rig.page.clicks.append("pause")
        rig.monitor.calibrate()
        # It was answered only once its SPACE had gone to the tracker.
        assert rig.keys()[:2] == [ord("c"), SPACE]
        assert answered_with == [2]


class TestResumesClickedBeforeATargetIsUp:
    """Clicks that wait for a target must not be released one a turn into
    the targets after it: with an eye there, the second would take target 2
    before the subject had looked at it."""

    def test_three_early_clicks_take_the_first_target_only(
        self, fake_pylink, fake_psychopy
    ) -> None:
        # All three sent at once as the calibration opens, before any target.
        rig = Rig(fake_pylink, ["pause"])
        rig.page.clicks = []
        early = [LiveMonitorCommand(f"e{i}", "resume", status="calibrating") for i in range(3)]
        sent = {"done": False}

        def poll() -> list[LiveMonitorCommand]:
            if not sent["done"]:
                sent["done"] = True
                return early
            if rig.connection.up == 1 and "p" not in rig.page.answers and not sent.get("p"):
                sent["p"] = True
                return [LiveMonitorCommand("p", "pause", status="calibrating")]
            return []

        rig.page.poll_commands = poll  # type: ignore[method-assign]
        result = rig.monitor.calibrate()
        # One SPACE: target 1 taken, target 2 left for a click of its own.
        assert rig.keys()[:3] == [ord("c"), SPACE, ESC]
        assert rig.connection.taken == 1
        assert rig.page.answers["e0"] == ("resume", "applied")
        assert rig.page.answers["e1"] == ("resume", "discarded")
        assert rig.page.answers["e2"] == ("resume", "discarded")
        notes = [p["note"] for _, p in rig.events if p.get("result") == "discarded"]
        assert (
            notes == ["dropped: clicked before this target was up; one Resume was kept for it"] * 2
        )
        assert "abandoned at target 2 of 3" in result.note

    def test_a_double_click_does_not_take_the_next_target(self, fake_pylink, fake_psychopy) -> None:
        rig = Rig(fake_pylink)
        state = {"sent": False, "paused": False}

        def poll() -> list[LiveMonitorCommand]:
            # Both clicks arrive with target 1 already up and read once.
            state["polls"] = state.get("polls", 0) + (rig.connection.up == 0)
            if state["polls"] == 3 and not state["sent"]:
                state["sent"] = True
                return [
                    LiveMonitorCommand("a", "resume", status="calibrating"),
                    LiveMonitorCommand("b", "resume", status="calibrating"),
                ]
            if "b" in rig.page.answers and not state["paused"]:
                state["paused"] = True
                return [LiveMonitorCommand("p", "pause", status="calibrating")]
            return []

        rig.page.poll_commands = poll  # type: ignore[method-assign]
        rig.monitor.calibrate()
        assert rig.connection.taken == 1
        assert rig.page.answers["a"] == ("resume", "applied")
        assert rig.page.answers["b"] == ("resume", "discarded")
        notes = [p["note"] for _, p in rig.events if p.get("result") == "discarded"]
        assert notes == ["dropped: clicked before this target was up"]
        assert rig.keys()[:3] == [ord("c"), SPACE, ESC]

    def test_a_resume_for_each_target_as_it_comes_up_is_still_applied(
        self, fake_pylink, fake_psychopy
    ) -> None:
        rig = Rig(fake_pylink, ["resume"] * 3)
        clicked = {"up": None}

        def a_new_target(name: str) -> bool:
            up = (rig.connection.up, rig.connection.taken)
            if rig.connection.up is None or up == clicked["up"]:
                return False
            clicked["up"] = up
            return True

        rig.page.when = a_new_target
        assert rig.monitor.calibrate().ok is True
        assert rig.page.results() == [("resume", "applied")] * 3
