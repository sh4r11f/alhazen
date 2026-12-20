"""The live monitor's declarative plots, isolated server, and IPC contract."""

from __future__ import annotations

import http.client
import json
import logging
import queue
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
import pytest

from alhazen import LiveMonitorPanel, LiveMonitorSpec, RewardPulses
from alhazen.config.models import LiveMonitorConfig
from alhazen.core.commands import Command
from alhazen.devices.eyetracker import GazeSample
from alhazen.devices.eyetracker.protocol import CameraEye, CameraFrame
from alhazen.devices.eyetracker.scripted import ScriptedTracker
from alhazen.devices.reward import SimulatedReward
from alhazen.errors import SessionError
from alhazen.live_monitor.panels import panel_payload
from alhazen.live_monitor.runtime import (
    LiveMonitorCommand,
    LiveMonitorController,
    live_monitor_state,
)
from alhazen.testing import FakeClock, ScriptedCommands
from support import SCREEN, FreshScriptedTracker, SessionHarness


def _state(revision: int, status: str) -> dict:
    return live_monitor_state(
        revision=revision,
        status=status,
        identity={"task_name": "test", "subject": "s1", "session": 1, "run": 1},
        trials=[{"trial_index": 1, "outcome": "CORRECT", "success": True}],
        events=[],
        spec=LiveMonitorSpec(),
    )


class TestExtraPanels:
    """Precomputed payloads appended to the state — a live analysis's panels
    or the eye tracker's — drawn like every other panel."""

    def make(self, extra):
        return live_monitor_state(
            revision=1,
            status="running",
            identity={"task_name": "t", "subject": "s1", "session": 1, "run": 1},
            trials=[],
            events=[],
            spec=LiveMonitorSpec(include_defaults=False),
            extra_panels=extra,
        )

    def test_extra_panels_land_after_the_spec_panels(self):
        payload = {"form": "heatmap", "maps": [], "x_edges": [], "y_edges": []}
        state = self.make([{"title": "Receptive fields", "data": payload}])
        assert state["panels"][-1]["title"] == "Receptive fields"
        assert state["panels"][-1]["data"] == payload
        # Unfiled panels take the default section, so the sidebar can group
        # them; a filed one keeps its own.
        assert state["panels"][-1]["section"] == "Live analysis"
        filed = self.make([{"title": "RF", "section": "RF map", "data": payload}])
        assert filed["panels"][-1]["section"] == "RF map"

    def test_a_malformed_extra_panel_is_refused_loudly(self):
        with pytest.raises(SessionError, match="missing"):
            self.make([{"title": "no data key"}])

    def test_the_state_stays_serialisable(self):
        state = self.make(
            [
                {
                    "title": "RF",
                    "data": {
                        "form": "heatmap",
                        "maps": [{"name": "population", "matrix": [[1.0, None]]}],
                        "x_edges": [0, 1, 2],
                        "y_edges": [0, 1],
                    },
                }
            ]
        )
        json.dumps(state, allow_nan=False)


class TestSpecification:
    def test_defaults_and_custom_panels_resolve_in_order(self):
        custom = LiveMonitorPanel(
            kind="grouped_mean", title="Bias", value="bias_dva", group="coherence"
        )
        spec = LiveMonitorSpec(panels=(custom,))
        resolved = spec.resolved_panels()
        assert resolved[-1] == custom
        assert {p.kind for p in resolved} >= {"outcomes", "rewards", "scatter"}

    @pytest.mark.parametrize(
        ("kind", "message"),
        [("histogram", "require value"), ("scatter", "require x and y")],
    )
    def test_required_fields_are_validated(self, kind, message):
        with pytest.raises(ValueError, match=message):
            LiveMonitorPanel(kind=kind, title="Broken")

    def test_port_validation(self):
        assert LiveMonitorConfig(port=0).port == 0
        with pytest.raises(ValueError, match="port"):
            LiveMonitorConfig(port=80)


class TestRuntime:
    def test_server_passes_each_command_only_in_its_status_and_deduplicates(self):
        """The server's allow-sets (live_monitor/controls.py): while a trial
        runs it passes what the engine acts on (pause, skip, a reward, quit),
        while paused what the pause menu offers (incl. the three eye-tracker
        procedures, which are paused-only on every rig), during a procedure
        nothing; each refusal is a 409 with its reason. Until 2.17 it passed
        nothing at all unless the session was paused, so nothing could pause
        it from the page."""
        controller = LiveMonitorController(auto_open=False)
        url = controller.start()
        token = url.partition("token=")[2]
        root = url.partition("/?")[0]
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                html = response.read().decode()
            assert "const STATIC_STATE = null;" in html
            controller.publish(_state(1, "running"))
            self._wait_for_revision(root, token, 1)
            assert self._post(root, token, "pause", "p1") == 202
            assert self._post(root, token, "skip_trial", "s1") == 202
            assert self._post(root, token, "manual_reward", "r1") == 202
            for name in ("calibrate", "validate", "drift_correct"):
                with pytest.raises(urllib.error.HTTPError) as refused:
                    self._post(root, token, name, name + "0")
                assert refused.value.code == 409
                assert "works only while the task is paused" in refused.value.read().decode()

            controller.publish(_state(2, "paused"))
            self._wait_for_revision(root, token, 2)
            assert self._post(root, token, "manual_reward", "same") == 202
            assert self._post(root, token, "manual_reward", "same") == 202
            # The eye-tracker procedures are buttons too, so their names must
            # pass the server's allow-list; a name it does not know is refused
            # before it can reach the session.
            assert self._post(root, token, "validate", "v1") == 202
            assert self._post(root, token, "drift_correct", "d1") == 202
            with pytest.raises(urllib.error.HTTPError) as unknown:
                self._post(root, token, "recalibrate", "x1")
            assert unknown.value.code == 400
            with pytest.raises(urllib.error.HTTPError) as already:
                self._post(root, token, "pause", "p2")
            assert already.value.code == 409
            assert already.value.read().decode() == "the session is already paused"

            controller.publish(_state(3, "calibrating"))
            self._wait_for_revision(root, token, 3)
            with pytest.raises(urllib.error.HTTPError) as busy:
                self._post(root, token, "calibrate", "c1")
            assert busy.value.code == 409

            deadline = time.monotonic() + 2
            commands: list[LiveMonitorCommand] = []
            while time.monotonic() < deadline and len(commands) < 6:
                commands += controller.poll_commands()
                time.sleep(0.01)
            # Each command carries the status and revision it was accepted in:
            # the session acts on it only in that status.
            assert [(c.name, c.status, c.revision) for c in commands] == [
                ("pause", "running", 1),
                ("skip_trial", "running", 1),
                ("manual_reward", "running", 1),
                ("manual_reward", "paused", 2),
                ("validate", "paused", 2),
                ("drift_correct", "paused", 2),
            ]
        finally:
            controller.stop()
        assert not controller.alive()

    def test_the_server_holds_a_command_to_what_the_session_published(self):
        """On top of the status, the session says which commands it will act
        on (state["controls"]); the server refuses the rest with the
        session's own reason."""
        controller = LiveMonitorController(auto_open=False)
        url = controller.start()
        token = url.partition("token=")[2]
        root = url.partition("/?")[0]
        try:
            controller.publish(
                {
                    **_state(1, "paused"),
                    "controls": {
                        "available": ["resume", "quit"],
                        "refused": {"manual_reward": "this session has no reward line"},
                    },
                }
            )
            self._wait_for_revision(root, token, 1)
            assert self._post(root, token, "resume", "r1") == 202
            with pytest.raises(urllib.error.HTTPError) as refused:
                self._post(root, token, "manual_reward", "m1")
            assert refused.value.code == 409
            assert refused.value.read().decode() == "this session has no reward line"
        finally:
            controller.stop()

    def test_acknowledgements_reach_the_page_on_their_own_channel(self):
        controller = LiveMonitorController(auto_open=False)
        url = controller.start()
        token = url.partition("token=")[2]
        root = url.partition("/?")[0]
        try:
            record = [{"request_id": "a", "name": "pause", "result": "applied", "note": "n"}]
            controller.publish_commands(record)
            with urllib.request.urlopen(
                f"{root}/api/commands?token={token}&after=0&wait_ms=2000", timeout=5
            ) as response:
                body = json.loads(response.read().decode())
            assert body == {"seq": 1, "commands": record}
            # Nothing newer: 204 once the wait is over.
            with urllib.request.urlopen(
                f"{root}/api/commands?token={token}&after=1&wait_ms=0", timeout=5
            ) as response:
                assert response.status == 204
            with pytest.raises(urllib.error.HTTPError) as forbidden:
                urllib.request.urlopen(f"{root}/api/commands?token=wrong", timeout=5)
            assert forbidden.value.code == 403
        finally:
            controller.stop()

    def test_the_page_may_be_framed_by_local_pages_only(self):
        """The experiment workspace (``alhazen dashboard``) embeds this page
        from another loopback port, so the policy must let a local page
        frame it — and, now that it says anything about framing at all, keep
        every other origin out. Read from the page itself and from an API
        answer: _send_bytes writes the header for every response."""
        controller = LiveMonitorController(auto_open=False)
        url = controller.start()
        token = url.partition("token=")[2]
        root = url.partition("/?")[0]
        try:
            # /api/state long-polls for a revision newer than `after`, so a
            # state has to exist before the request can answer at all.
            controller.publish(_state(1, "running"))
            self._wait_for_revision(root, token, 1)
            policies = []
            for target in (url, f"{root}/api/state?token={token}&after=0"):
                with urllib.request.urlopen(target, timeout=2) as response:
                    policies.append(response.headers["Content-Security-Policy"])
        finally:
            controller.stop()
        for policy in policies:
            directives = {
                part.split()[0]: part.split()[1:] for part in policy.split(";") if part.strip()
            }
            assert directives["frame-ancestors"] == [
                "'self'",
                "http://127.0.0.1:*",
                "http://localhost:*",
            ], policy
            # The rest of the policy is as it was: the page is still allowed
            # only its own inline script and style.
            assert directives["default-src"] == ["'self'"], policy
            assert directives["script-src"] == ["'unsafe-inline'"], policy

    def test_camera_frames_stream_on_their_own_channel(self):
        controller = LiveMonitorController(auto_open=False)
        url = controller.start()
        token = url.partition("token=")[2]
        root = url.partition("/?")[0]
        try:
            first = np.arange(12, dtype=np.uint8).reshape(3, 4)
            controller.publish_camera(first, 1.5)
            status, headers, body = self._camera(root, token, after=0, wait_ms=3000)
            assert status == 200
            assert (headers["X-Frame-Width"], headers["X-Frame-Height"]) == ("4", "3")
            assert headers["X-Frame-Time"] == "1.500"
            assert body == first.tobytes()
            seq = int(headers["X-Frame-Seq"])

            # Nothing newer than the frame already received: an empty answer
            # once the wait is over, never the same frame again.
            status, _headers, body = self._camera(root, token, after=seq, wait_ms=50)
            assert (status, body) == (204, b"")

            # A burst, then the stream goes quiet. The page is never handed a
            # frame older than one it already has, and the frame a quiet stream
            # ended on always arrives. Inside a burst, a frame published while
            # the slot is being refilled can be replaced unseen: in a real
            # stream the next one follows within a fifteenth of a second.
            for value in range(10, 30):
                controller.publish_camera(np.full((3, 4), value, dtype=np.uint8), float(value))
            time.sleep(0.3)
            controller.publish_camera(np.full((3, 4), 99, dtype=np.uint8), 99.0)
            received: list[int] = []
            deadline = time.monotonic() + 5
            while not received or received[-1] != 99:
                assert time.monotonic() < deadline, f"the newest frame never arrived: {received}"
                status, headers, body = self._camera(root, token, after=seq, wait_ms=1000)
                if status == 200:
                    assert int(headers["X-Frame-Seq"]) > seq
                    seq = int(headers["X-Frame-Seq"])
                    received.append(body[0])
            assert received == sorted(received), received

            # Guarded like the state, and a malformed request is refused
            # rather than guessed at.
            with pytest.raises(urllib.error.HTTPError) as forbidden:
                urllib.request.urlopen(f"{root}/api/camera?after=0", timeout=2)
            assert forbidden.value.code == 403
            with pytest.raises(urllib.error.HTTPError) as malformed:
                urllib.request.urlopen(f"{root}/api/camera?token={token}&after=x", timeout=2)
            assert malformed.value.code == 400
        finally:
            controller.stop()

    def test_tracker_settings_pass_while_paused_or_calibrating(self):
        controller = LiveMonitorController(auto_open=False)
        url = controller.start()
        token = url.partition("token=")[2]
        root = url.partition("/?")[0]
        try:
            controller.publish(_state(1, "running"))
            self._wait_for_revision(root, token, 1)
            with pytest.raises(urllib.error.HTTPError) as running:
                self._setting(root, token, "iris_size_px", 120, "s1")
            assert running.value.code == 409

            # Mid-calibration is when an eye drops out, so a setting passes
            # then, as it does while paused.
            controller.publish(_state(2, "calibrating"))
            self._wait_for_revision(root, token, 2)
            assert self._setting(root, token, "iris_size_px", 120, "s2") == 202
            controller.publish(_state(3, "paused"))
            self._wait_for_revision(root, token, 3)
            assert self._setting(root, token, "iris_size_px", 130, "s3") == 202
            assert self._setting(root, token, "iris_size_px", 130, "s3") == 202  # deduplicated

            for index, (setting, value) in enumerate(
                [
                    ("iris_size_px", 0),
                    ("iris_size_px", 513),
                    ("iris_size_px", True),
                    ("iris_size_px", 12.5),
                    ("gain", 3),
                ]
            ):
                with pytest.raises(urllib.error.HTTPError) as refused:
                    self._setting(root, token, setting, value, f"bad{index}")
                assert refused.value.code == 400, (setting, value)

            settings: list[tuple[str, object]] = []
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline and len(settings) < 2:
                settings += controller.poll_settings()
                time.sleep(0.01)
            assert settings == [("iris_size_px", 120), ("iris_size_px", 130)]
        finally:
            controller.stop()

    @staticmethod
    def _setting(root: str, token: str, setting: str, value: object, request_id: str) -> int:
        request = urllib.request.Request(
            f"{root}/api/tracker",
            data=json.dumps(
                {"setting": setting, "value": value, "request_id": request_id}
            ).encode(),
            headers={"Content-Type": "application/json", "X-Alhazen-Token": token},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=2) as response:
            return response.status

    def test_a_frames_eye_markers_travel_with_it(self):
        """In a header of the same answer as the pixels, so the page draws a
        circle on the picture it was read with."""
        controller = LiveMonitorController(auto_open=False)
        url = controller.start()
        token = url.partition("token=")[2]
        root = url.partition("/?")[0]
        pixels = np.zeros((3, 4), dtype=np.uint8)
        left = {"eye": "left", "x": 1.5, "y": 2.0, "iris_px": 1.25}
        try:
            controller.publish_camera(pixels, 1.0, eyes=[left])
            _status, headers, _body = self._camera(root, token, after=0, wait_ms=3000)
            assert json.loads(headers["X-Frame-Eyes"]) == [left]
            seq = int(headers["X-Frame-Seq"])

            # Found none: an empty list, which is not the same as no header.
            controller.publish_camera(pixels, 2.0, eyes=[])
            _status, headers, _body = self._camera(root, token, after=seq, wait_ms=3000)
            assert headers["X-Frame-Eyes"] == "[]"
            seq = int(headers["X-Frame-Seq"])

            # A tracker that cannot place the eyes: no header at all.
            controller.publish_camera(pixels, 3.0)
            _status, headers, _body = self._camera(root, token, after=seq, wait_ms=3000)
            assert "X-Frame-Eyes" not in headers
        finally:
            controller.stop()

    def test_eye_markers_that_cannot_be_sent_are_refused(self):
        controller = LiveMonitorController(auto_open=False)
        pixels = np.zeros((3, 4), dtype=np.uint8)
        with pytest.raises(ValueError, match="finite JSON"):
            controller.publish_camera(pixels, 0.0, eyes=[{"eye": "left", "x": float("nan")}])
        with pytest.raises(ValueError, match="finite JSON"):
            controller.publish_camera(pixels, 0.0, eyes=[{"eye": object()}])

    def test_a_camera_frame_must_be_8_bit_grey(self):
        controller = LiveMonitorController(auto_open=False)
        with pytest.raises(ValueError, match="8-bit grey"):
            controller.publish_camera(np.zeros((3, 4, 3), dtype=np.uint8), 0.0)
        with pytest.raises(ValueError, match="8-bit grey"):
            controller.publish_camera(np.zeros((3, 4), dtype=np.float32), 0.0)

    @staticmethod
    def _camera(root: str, token: str, *, after: int, wait_ms: int) -> tuple[int, dict, bytes]:
        request = f"{root}/api/camera?token={token}&after={after}&wait_ms={wait_ms}"
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, dict(response.headers), response.read()

    def test_save_is_self_contained(self, tmp_path: Path):
        controller = LiveMonitorController(auto_open=False)
        state = _state(3, "complete")
        controller.save(tmp_path, state)
        saved = json.loads((tmp_path / "live_monitor_state.json").read_text(encoding="utf-8"))
        assert saved["status"] == "complete"
        html = (tmp_path / "live_monitor.html").read_text(encoding="utf-8")
        assert "__STATIC_STATE__" not in html
        assert '"status": "complete"' in html
        # The two files, under the names 2.0 gave them and nothing else: the
        # pre-2.0 names are not written beside them.
        assert sorted(path.name for path in tmp_path.iterdir()) == [
            "live_monitor.html",
            "live_monitor_state.json",
        ]

    @staticmethod
    def _wait_for_revision(root: str, token: str, revision: int) -> None:
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            with urllib.request.urlopen(f"{root}/api/state?token={token}", timeout=2) as response:
                state = json.load(response)
            if state.get("revision") == revision:
                return
            time.sleep(0.02)
        raise AssertionError(f"live monitor never reached revision {revision}")

    @staticmethod
    def _post(root: str, token: str, name: str, request_id: str) -> int:
        request = urllib.request.Request(
            f"{root}/api/command",
            data=json.dumps({"name": name, "request_id": request_id}).encode(),
            headers={"Content-Type": "application/json", "X-Alhazen-Token": token},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=2) as response:
            return response.status

    def test_the_saved_page_cannot_be_broken_out_of_by_its_own_data(self, tmp_path: Path):
        # The saved state sits inside a <script> element, where the HTML
        # parser decides where the script ends. A "</script>" in a string
        # value would end it; a "<!--" changes how the rest is parsed, and
        # escaping only "</" left that one through. Every "<" is escaped, and
        # the data reads back unchanged.
        controller = LiveMonitorController(auto_open=False)
        state = _state(3, "complete")
        state["message"] = "odd name: <!-- </script><script>alert(1)</script>"
        controller.save(tmp_path, state)
        html = (tmp_path / "live_monitor.html").read_text(encoding="utf-8")
        embedded = html.split("const STATIC_STATE = ", 1)[1].split(";</script>", 1)[0]
        assert "<" not in embedded
        assert json.loads(embedded) == json.loads(json.dumps(state, default=str))


@pytest.fixture(scope="class")
def server():
    """One paused live monitor server for a whole test class, as (controller,
    root URL, token). Paused, so that commands and settings pass the status
    check and reach whatever validation a test is about."""
    controller = LiveMonitorController(auto_open=False)
    url = controller.start()
    token = url.partition("token=")[2]
    root = url.partition("/?")[0]
    try:
        controller.publish(_state(1, "paused"))
        TestRuntime._wait_for_revision(root, token, 1)
        yield controller, root, token
    finally:
        controller.stop()


class TestPublishReplacesTheUnreadSnapshot:
    def test_two_publishes_back_to_back_leave_the_newer(self) -> None:
        """The second of two publishes a moment apart (a procedure's end
        right after its last report, the pause right after that) used to be
        the one dropped: the first was still in the queue's feeder thread,
        where the replace could not take it out. The page must get the newer
        state, every time."""
        for _ in range(20):
            controller = LiveMonitorController(auto_open=False)
            controller.publish(_state(1, "calibrating"))
            controller.publish(_state(2, "paused"))
            revision, status, *_rest = controller._updates.get(timeout=1)
            assert (revision, status) == (2, "paused")


class TestRequestValidation:
    """What the server refuses, and that refusing it leaves the server serving."""

    @staticmethod
    def _raw(root: str, method: str, path: str, headers: dict[str, str], body: bytes = b""):
        """Send a request exactly as given, headers included, and return
        (status, body). urllib would fix a wrong Content-Length for us, and a
        wrong one is what some of these tests send. The timeout turns a server
        that never answers into a failure instead of a hung test."""
        host, _, port = root.removeprefix("http://").partition(":")
        connection = http.client.HTTPConnection(host, int(port), timeout=5)
        try:
            connection.putrequest(method, path, skip_accept_encoding=True)
            for name, value in headers.items():
                connection.putheader(name, value)
            connection.endheaders(body or None)
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def _post(self, root: str, token: str, path: str, body: object) -> int:
        data = json.dumps(body).encode()
        status, _ = self._raw(
            root,
            "POST",
            path,
            {"X-Alhazen-Token": token, "Content-Length": str(len(data))},
            data,
        )
        return status

    def _still_serving(self, root: str, token: str) -> None:
        with urllib.request.urlopen(f"{root}/api/state?token={token}", timeout=2) as response:
            assert json.load(response)["revision"] == 1

    @pytest.mark.parametrize("request_id", [["a"], {"a": 1}, 7, None, "", "x" * 65], ids=repr)
    def test_a_request_id_that_is_not_a_short_string_is_refused(self, server, request_id):
        # A JSON list or object used to reach `request_id not in seen` and
        # raise TypeError there, killing the handler thread with no answer.
        _controller, root, token = server
        command = {"name": "manual_reward", "request_id": request_id}
        setting = {"setting": "iris_size_px", "value": 100, "request_id": request_id}
        assert self._post(root, token, "/api/command", command) == 400
        assert self._post(root, token, "/api/tracker", setting) == 400
        self._still_serving(root, token)

    @pytest.mark.parametrize(
        ("setting", "value", "expected"),
        [
            ("led_intensity", 3, 202),
            ("led_intensity", 0, 400),
            # Past the human range: the server passes what the device's
            # non-human-primate mode takes, and the session holds the value
            # to its rig's species (test_tracker_settings_record.py).
            ("led_intensity", 9, 202),
            ("led_intensity", 15, 202),
            ("led_intensity", 16, 400),
            ("pupil_threshold", 0, 202),
            ("pupil_threshold", 255, 202),
            ("pupil_threshold", 256, 400),
        ],
    )
    def test_ir_intensity_and_pupil_threshold_are_held_to_their_ranges(
        self, server, setting, value, expected
    ):
        controller, root, token = server
        controller.poll_settings()
        body = {"setting": setting, "value": value, "request_id": f"{setting}-{value}"}
        assert self._post(root, token, "/api/tracker", body) == expected

    def test_a_command_name_that_is_not_a_string_is_refused(self, server):
        # Unhashable, like the request id above: the allow-list lookup raised.
        _controller, root, token = server
        assert self._post(root, token, "/api/command", {"name": ["quit"], "request_id": "n"}) == 400
        self._still_serving(root, token)

    @pytest.mark.parametrize(
        ("length", "expected"),
        [("-1", 400), ("1000000", 413), ("4097", 413), ("many", 400)],
    )
    def test_the_body_length_is_checked_before_anything_is_read(self, server, length, expected):
        # A negative length made the server read until the client hung up; a
        # huge one made it wait for (and buffer) that many bytes. Both are
        # answered at once now, with no body sent at all.
        _controller, root, token = server
        for path in ("/api/command", "/api/tracker"):
            status, _ = self._raw(
                root, "POST", path, {"X-Alhazen-Token": token, "Content-Length": length}
            )
            assert status == expected, (path, length)
        self._still_serving(root, token)

    def test_a_command_and_a_setting_with_one_id_both_arrive(self, server):
        # The two queues used to share one memory of seen ids, so a setting
        # whose id a command had already used was dropped as a duplicate.
        controller, root, token = server
        controller.poll_commands()
        controller.poll_settings()
        assert (
            self._post(root, token, "/api/command", {"name": "resume", "request_id": "one"}) == 202
        )
        setting = {"setting": "iris_size_px", "value": 100, "request_id": "one"}
        assert self._post(root, token, "/api/tracker", setting) == 202
        commands: list[LiveMonitorCommand] = []
        settings: list[tuple[str, object]] = []
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and not (commands and settings):
            commands += controller.poll_commands()
            settings += controller.poll_settings()
            time.sleep(0.01)
        assert [command.name for command in commands] == ["resume"]
        assert settings == [("iris_size_px", 100)]

    @pytest.mark.parametrize(
        "query",
        ["revision=x", "revision=", "revision=1&revision=2"],
    )
    def test_a_malformed_revision_is_refused_like_every_other_integer(self, server, query):
        # It used to be ignored (taken as 0) while a malformed camera `after`
        # got a 400; every integer parameter now follows the camera's rule.
        _controller, root, token = server
        with pytest.raises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(f"{root}/api/state?token={token}&{query}", timeout=2)
        assert refused.value.code == 400

    def test_a_repeated_camera_parameter_is_refused(self, server):
        _controller, root, token = server
        with pytest.raises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(f"{root}/api/camera?token={token}&after=1&after=2", timeout=2)
        assert refused.value.code == 400

    @pytest.mark.parametrize("presented", ["wrong", "%C3%A9", ""], ids=repr)
    def test_a_wrong_token_in_the_query_is_forbidden(self, server, presented):
        # "%C3%A9" decodes to a non-ASCII character, which the constant-time
        # comparison refuses as a str; it must be a 403, not a crashed thread.
        _controller, root, token = server
        with pytest.raises(urllib.error.HTTPError) as forbidden:
            urllib.request.urlopen(f"{root}/api/state?token={presented}", timeout=2)
        assert forbidden.value.code == 403
        self._still_serving(root, token)

    def test_a_wrong_or_non_ascii_token_header_is_forbidden(self, server):
        _controller, root, token = server
        body = json.dumps({"name": "resume", "request_id": "t"}).encode()
        for presented in ("wrong", "é" * 10):
            status, _ = self._raw(
                root,
                "POST",
                "/api/command",
                {"X-Alhazen-Token": presented, "Content-Length": str(len(body))},
                body,
            )
            assert status == 403, presented
        self._still_serving(root, token)


class TestRecentRequestIds:
    """The server's memory of accepted request ids, one per queue."""

    def test_an_id_is_forwarded_once(self):
        from alhazen.live_monitor.runtime import _RecentRequestIds

        forwarded: list[str] = []
        seen = _RecentRequestIds()
        seen.forward_once("a", lambda: forwarded.append("a"))
        seen.forward_once("a", lambda: forwarded.append("a again"))
        assert forwarded == ["a"]

    def test_a_full_queue_does_not_mark_the_id_seen(self):
        # The page retries; the retry must get through once there is room.
        from alhazen.live_monitor.runtime import _RecentRequestIds

        def full() -> None:
            raise queue.Full

        forwarded: list[str] = []
        seen = _RecentRequestIds()
        with pytest.raises(queue.Full):
            seen.forward_once("a", full)
        seen.forward_once("a", lambda: forwarded.append("a"))
        assert forwarded == ["a"]

    def test_memory_is_bounded_and_forgets_the_oldest_first(self):
        # The settings path used to remember every id for the whole session,
        # and the commands path forgot all of them at once when full.
        from alhazen.live_monitor.runtime import _RecentRequestIds

        forwarded: list[str] = []
        seen = _RecentRequestIds(limit=3)
        for request_id in ("a", "b", "c", "d"):
            seen.forward_once(request_id, lambda r=request_id: forwarded.append(r))
        # "a" was forgotten to make room for "d"; "b", "c" and "d" are still
        # remembered and are not forwarded twice.
        for request_id in ("b", "c", "d", "a"):
            seen.forward_once(request_id, lambda r=request_id: forwarded.append(r))
        assert forwarded == ["a", "b", "c", "d", "a"]


# Marks a FakeLiveMonitor batch that arrives while a procedure runs.
DURING = "<during a procedure>"


class FakeLiveMonitor:
    def __init__(self, batches: list[list[str]]) -> None:
        self.batches = list(batches)
        self.states: list[dict] = []
        self.frames: list[tuple] = []
        # Each frame's eye markers, as the runner handed them over.
        self.frame_eyes: list = []
        self.setting_batches: list[list[tuple[str, object]]] = []
        self.ack_records: list[list[dict]] = []
        self.stopped = False
        self.url = "http://127.0.0.1:0/"

    def publish(self, state: dict) -> None:
        self.states.append(state)

    def publish_camera(self, pixels, t: float, eyes=None) -> None:
        self.frames.append((pixels.copy(), t))
        self.frame_eyes.append(eyes)

    def poll_settings(self) -> list[tuple[str, object]]:
        return self.setting_batches.pop(0) if self.setting_batches else []

    def poll_commands(self) -> list[LiveMonitorCommand]:
        # Each batch is a click on the pause menu's buttons, which the page
        # offers only once the session says "paused" again: while a procedure
        # runs (and reads the queue itself, every frame, for its own Resume/
        # Back/Pause) the page sends none of them — except a batch marked
        # DURING, a click the server accepted under "paused" a moment before
        # it saw the procedure start, which arrives while the procedure runs.
        running = bool(self.states) and self.states[-1]["status"] == "calibrating"
        if self.batches and (self.batches[0][:1] == [DURING]) != running:
            return []
        names = self.batches.pop(0) if self.batches else []
        return [LiveMonitorCommand(str(i), name) for i, name in enumerate(names) if name != DURING]

    def publish_commands(self, records: list[dict]) -> None:
        # The acknowledgement channel: what the page would read at once.
        self.ack_records.append(records)

    def save(self, figures_dir: Path, state: dict) -> None:
        (figures_dir / "live_monitor.html").write_text(state["status"])
        (figures_dir / "live_monitor_state.json").write_text(json.dumps(state))

    def stop(self) -> None:
        self.stopped = True


def wired(live_monitor) -> dict:
    """SessionHarness arguments that give the runner a live monitor AND a
    keyboard, which is what a rig that opens a browser has.

    The builder wires a pause strategy for every rendering display and none
    for a simulated one (session/builder.py), so "a live monitor and no
    keyboard" is not an attended rig — it is an unattended run of a rig whose
    config happens to enable the live monitor, and the runner resumes those
    rather than waiting at a pause for a browser nobody has open. The browser
    is the second control surface at a rig, never the only one.
    """
    return {"live_monitor": live_monitor, "on_pause": lambda menu: "resume"}


class TestRunnerIntegration:
    def test_keyboard_pause_enables_browser_reward_then_resume(self, tmp_path: Path):
        reward = SimulatedReward()
        commands = ScriptedCommands([[Command.PAUSE]])
        # The first batch is drained and discarded on entering the pause, so
        # the commands that matter start in the second.
        live_monitor = FakeLiveMonitor([[], ["manual_reward"], ["resume"]])
        pulses = RewardPulses(n_pulses=1, pulse_ms=25, inter_pulse_ms=0)
        harness = SessionHarness(
            tmp_path,
            n_trials=1,
            commands=commands,
            reward=reward,
            manual_reward=lambda: reward.deliver(pulses),
            manual_reward_payload={"pulses": pulses.model_dump(mode="json")},
            **wired(live_monitor),
        )

        harness.runner.run()

        assert reward.deliveries == [pulses]
        assert [event.name for event in harness.collector.events].count("REWARD") == 1
        assert any(state["status"] == "paused" for state in live_monitor.states)
        assert live_monitor.states[-1]["status"] == "complete"
        assert live_monitor.stopped
        assert (harness.paths.figures_dir / "live_monitor.html").exists()

    def test_the_browser_runs_the_eye_tracker_procedures(self, tmp_path: Path):
        """Validate and Drift correct are buttons: each runs its procedure,
        publishes its progress while it runs, and reports its result in the
        notice and in the Eye tracker panels once it is done."""
        clock = FakeClock()
        gaze = GazeSample(gx=SCREEN.width_px / 2 + 20.0, gy=SCREEN.height_px / 2, t=0.0)
        tracker = FreshScriptedTracker([(0.0, gaze)], clock)
        commands = ScriptedCommands([[Command.PAUSE]])
        # The empty batch after each procedure is what the runner's drain
        # finds: nothing was clicked while the walk ran. The next click comes
        # once the buttons are back.
        live_monitor = FakeLiveMonitor([[], ["validate"], [], ["drift_correct"], [], ["resume"]])
        harness = SessionHarness(
            tmp_path,
            n_trials=1,
            commands=commands,
            tracker=tracker,
            clock=clock,
            **wired(live_monitor),
        )

        harness.runner.run()

        statuses = [state["status"] for state in live_monitor.states]
        # The walk published its progress under its own status, so the page
        # showed "validating: target 2 of 5" rather than a frozen "paused".
        assert "calibrating" in statuses
        progress = [s["message"] for s in live_monitor.states if s["status"] == "calibrating"]
        assert any(m.startswith("validating: target") for m in progress)
        assert any(m.startswith("drift correcting: target") for m in progress)
        # Each result went out as the notice of a "paused" state.
        paused = [s["message"] for s in live_monitor.states if s["status"] == "paused"]
        assert any(m.startswith("validation FAILED") for m in paused), paused
        assert any(m.startswith("drift correction applied: offset 0.50°") for m in paused), paused
        # ...and as the Eye tracker section's panels, drawn like any other.
        final = live_monitor.states[-1]
        titles = {p["title"] for p in final["panels"] if p["section"] == "Eye tracker"}
        assert titles == {"Calibration", "Validation", "Drift correction"}
        by_title = {p["title"]: p["data"] for p in final["panels"]}
        assert by_title["Validation"]["form"] == "scatter"
        assert by_title["Drift correction"]["value"] == "0.50"
        assert live_monitor.states[-1]["status"] == "complete"
        # And the rig's own screen led with the failure when the menu came
        # back, not only the browser's notice line.
        headings = [title for title, _body, _color in harness.display.menus]
        assert any(h.startswith("VALIDATION ABOVE THE") for h in headings), headings

    def test_a_calibrate_click_reports_the_verdict_in_the_notice(self, tmp_path: Path):
        clock = FakeClock()
        gaze = GazeSample(gx=SCREEN.width_px / 2, gy=SCREEN.height_px / 2, t=0.0)
        tracker = FreshScriptedTracker([(0.0, gaze)], clock)
        commands = ScriptedCommands([[Command.PAUSE]])
        live_monitor = FakeLiveMonitor([[], ["calibrate"], [], ["resume"]])
        harness = SessionHarness(
            tmp_path,
            n_trials=1,
            commands=commands,
            tracker=tracker,
            clock=clock,
            **wired(live_monitor),
        )

        harness.runner.run()

        paused = [s["message"] for s in live_monitor.states if s["status"] == "paused"]
        # The scripted tracker reports no calibration result, and the notice
        # says exactly that rather than "Paused".
        assert any("result unknown" in m for m in paused), paused

    def test_the_in_trial_calibrate_key_is_refused_and_recorded(self, tmp_path: Path, caplog):
        """The rig's C key during a trial follows the same rule as the page's
        Calibrate button: calibration runs only while the task is paused. The
        trial goes on (no pause, no calibration), and the refusal is in the
        log and in events.csv as OPERATOR_COMMAND from the keyboard. Until
        2.17 the key paused and calibrated in one press."""
        clock = FakeClock()
        gaze = GazeSample(gx=SCREEN.width_px / 2, gy=SCREEN.height_px / 2, t=0.0)
        tracker = FreshScriptedTracker([(0.0, gaze)], clock)
        commands = ScriptedCommands([[Command.CALIBRATE]])
        live_monitor = FakeLiveMonitor([[], ["resume"]])
        harness = SessionHarness(
            tmp_path,
            n_trials=1,
            commands=commands,
            tracker=tracker,
            clock=clock,
            **wired(live_monitor),
        )

        with caplog.at_level(logging.WARNING, logger="alhazen.session.runner"):
            harness.runner.run()

        names = [e.name for e in harness.collector.events]
        assert "PAUSED" not in names
        assert "CALIBRATION" not in names
        assert not any(s["status"] == "paused" for s in live_monitor.states)
        (refused,) = [e for e in harness.collector.events if e.name == "OPERATOR_COMMAND"]
        assert refused.payload == {
            "name": "calibrate",
            "request_id": "keyboard-1",
            "source": "keyboard",
            "result": "refused",
            "note": "Calibrate works only while the task is paused; pause it first",
            "timing": "software_record",
        }
        assert "calibrate key during a trial refused" in caplog.text
        assert names.count("TRIAL_END") == 1  # one trial, run to its end
        assert live_monitor.states[-1]["status"] == "complete"
        # Listed on the page, under the buttons, as the key at the rig.
        (record,) = [c for c in live_monitor.states[-1]["commands"] if c["source"] == "keyboard"]
        assert (record["name"], record["result"]) == ("calibrate", "refused")

    def test_a_click_on_a_rig_without_a_tracker_says_so(self, tmp_path: Path, caplog):
        """The server accepts Validate whether or not a tracker is wired, so
        the runner has to answer the click rather than crash or stay mute."""
        commands = ScriptedCommands([[Command.PAUSE]])
        live_monitor = FakeLiveMonitor([[], ["validate"], [], ["resume"]])
        harness = SessionHarness(tmp_path, n_trials=1, commands=commands, **wired(live_monitor))

        with caplog.at_level(logging.WARNING, logger="alhazen.session.runner"):
            harness.runner.run()

        paused = [s["message"] for s in live_monitor.states if s["status"] == "paused"]
        assert "No eye tracker is wired." in paused, paused
        assert "validate requested while paused, but no eye tracker is wired" in caplog.text
        assert live_monitor.states[-1]["status"] == "complete"


def validating_blocks():
    """Two blocks of one trial each; the break between them ends with a
    validation of the eye tracker (BlockConfig.validate_after_break)."""
    from alhazen.paradigms.base import Condition, SimpleSequence
    from alhazen.paradigms.blocks import BlockPlan

    def block():
        return SimpleSequence([Condition({"condition": "a"})], rng=np.random.default_rng(0))

    return BlockPlan([block(), block()], trials_per_block=1, validate_after_break=True)


class TestTheBreaksValidationFromTheBrowser:
    """Resume in the browser ends a validating break the way SPACE does: the
    validation runs first, under the "calibrating" status, and goes out as the
    notice and the panel. A double-clicked Resume must not resume on a failed
    validation nobody has read."""

    def session(self, tmp_path, batches, offset_px):
        from alhazen.config.models import EyeTrackerConfig

        clock = FakeClock()
        gaze = GazeSample(gx=SCREEN.width_px / 2 + offset_px, gy=SCREEN.height_px / 2, t=0.0)
        live_monitor = FakeLiveMonitor(batches)
        harness = SessionHarness(
            tmp_path,
            source=validating_blocks(),
            tracker=FreshScriptedTracker([(0.0, gaze)], clock),
            clock=clock,
            # Targets within half a degree of the centre: a subject staring
            # at it passes a 1° limit, one staring 2° off does not.
            eyetracker_config=EyeTrackerConfig(
                backend="scripted", calibration_area=0.02, validate_after_calibration=False
            ),
            **wired(live_monitor),
        )
        harness.runner.run()
        return harness, live_monitor

    def test_resume_validates_first_and_a_pass_goes_straight_on(self, tmp_path):
        harness, live_monitor = self.session(tmp_path, [[], ["resume"]], offset_px=0.0)

        names = [event.name for event in harness.collector.events]
        assert names.count("VALIDATION") == 1 and names.count("RESUMED") == 1
        paused = [s["message"] for s in live_monitor.states if s["status"] == "paused"]
        # The break's notice said what Resume would do.
        assert any("Resuming validates the eye tracker's calibration first." in m for m in paused)
        progress = [s["message"] for s in live_monitor.states if s["status"] == "calibrating"]
        assert any(m.startswith("validating: target") for m in progress), progress
        running = [s["message"] for s in live_monitor.states if s["status"] == "running"]
        assert any(m and m.startswith("validation passed") for m in running), running
        assert len(harness.recorder.trials) == 2

    def test_a_double_clicked_resume_does_not_resume_on_a_failure(self, tmp_path, caplog):
        # Batch 2 is the double-click; batch 3 is what arrived while the walk
        # ran (nothing); batch 4, a Resume clicked once the failure was shown.
        with caplog.at_level(logging.INFO, logger="alhazen.session.runner"):
            harness, live_monitor = self.session(
                tmp_path, [[], ["resume", "resume"], [], ["resume"]], offset_px=80.0
            )

        names = [event.name for event in harness.collector.events]
        assert names.count("VALIDATION") == 1, names
        (resumed,) = [e for e in harness.collector.events if e.name == "RESUMED"]
        assert "on_failed_validation" in resumed.payload
        assert "discarding 1 command(s) queued while validate ran: resume" in caplog.text
        # The session resumed on the later, single click: had the second
        # click of the pair resumed it, that last batch would be unread.
        assert live_monitor.batches == [], "the double-click's second Resume resumed the session"
        paused = [s["message"] for s in live_monitor.states if s["status"] == "paused"]
        assert any(m.startswith("validation FAILED") for m in paused), paused
        headings = [title for title, _body, _color in harness.display.menus]
        assert any(h.startswith("VALIDATION ABOVE THE 2° LIMIT") for h in headings), headings


class FinalPublishFails(FakeLiveMonitor):
    """A live monitor whose last publish — the complete, end-of-session state —
    raises, the way building that state does when a panel's source (the eye
    tracker, the live analysis) died during the session."""

    def publish(self, state: dict) -> None:
        if state["status"] in {"complete", "failed", "cancelled"}:
            raise RuntimeError("a panel could not be built")
        super().publish(state)


class TestTeardownGoesOnWhenTheLiveMonitorFails:
    """The final publish was the one bare call in the runner's teardown: when
    it raised, every step after it was skipped — no tracker recording
    retrieved, no manifest, the reward device and the window left open."""

    def test_every_later_step_still_runs_and_the_error_is_raised(self, tmp_path: Path):
        from alhazen.testing import ScriptedReward

        clock = FakeClock()
        gaze = GazeSample(gx=SCREEN.width_px / 2, gy=SCREEN.height_px / 2, t=0.0)
        tracker = FreshScriptedTracker([(0.0, gaze)], clock)
        reward = ScriptedReward()
        live_monitor = FinalPublishFails([])
        harness = SessionHarness(
            tmp_path, n_trials=1, tracker=tracker, reward=reward, clock=clock, **wired(live_monitor)
        )

        # Loud: the failure is the session's error once teardown is done.
        with pytest.raises(RuntimeError, match="a panel could not be built"):
            harness.runner.run()

        assert tracker.shutdowns, "the tracker's recording was never retrieved"
        assert harness.paths.manifest_path.exists()
        assert reward.closed
        assert harness.display.closed
        assert live_monitor.stopped
        # Nothing saved in place of the state that could not be built.
        assert not (harness.paths.figures_dir / "live_monitor.html").exists()

    def test_a_failing_end_of_session_log_line_does_not_stop_teardown(self, tmp_path: Path, caplog):
        harness = SessionHarness(tmp_path, n_trials=1)

        def broken() -> None:
            raise RuntimeError("could not count the rows")

        harness.runner._log_session_end = broken  # type: ignore[method-assign]
        with (
            caplog.at_level(logging.ERROR, logger="alhazen.session.runner"),
            pytest.raises(RuntimeError, match="could not count the rows"),
        ):
            harness.runner.run()

        assert "teardown step 'log.session_end' failed" in caplog.text
        assert harness.paths.trials_path.exists()
        assert harness.paths.manifest_path.exists()
        assert harness.display.closed


class CameraScriptedTracker(ScriptedTracker):
    """A scripted tracker with a camera, like the viewpixx: every read is a
    fresh frame stamped with the time it was taken."""

    def __init__(self, samples, clock: FakeClock) -> None:
        super().__init__(samples, clock)
        self.reads = 0

    def camera_frame(self) -> CameraFrame:
        self.reads += 1
        return CameraFrame(np.full((3, 4), self.reads, dtype=np.uint8), t=self._clock.now())


class IrisScriptedTracker(CameraScriptedTracker):
    """A scripted camera tracker with the TRACKPixx3's iris size setting."""

    def __init__(self, samples, clock: FakeClock) -> None:
        super().__init__(samples, clock)
        self.iris = 96

    def iris_size(self) -> int:
        return self.iris

    def set_iris_size(self, px: int) -> int:
        self.iris = px
        return px


class FlatteningSlice:
    """A live analysis whose heatmap is well formed for its first trial, then
    goes flat — as a posterior does before the search has learned anything —
    so its colour range, set from its own min and max, has no width. The data
    made the payload malformed, not the code: it happens mid-recording."""

    TITLE = "Posterior slice"

    def __init__(self) -> None:
        self.trials = 0
        self.finished = False

    def on_trial(self, record: dict) -> None:
        self.trials += 1

    def panels(self) -> list[dict]:
        matrix = [[0.31, 0.38], [0.36, 0.45]] if self.trials <= 1 else [[0.4, 0.4], [0.4, 0.4]]
        values = [v for row in matrix for v in row]
        return [
            {
                "title": self.TITLE,
                "section": "Search",
                "data": {
                    "form": "heatmap",
                    "maps": [{"name": "posterior mean", "matrix": matrix}],
                    "x_edges": [4.0, 11.3, 32.0],
                    "y_edges": [0.2, 0.77, 3.0],
                    "x_scale": "log",
                    "y_scale": "log",
                    "vmin": min(values),
                    "vmax": max(values),
                },
            }
        ]

    def finish(self, run_dir: Path) -> None:
        self.finished = True


class SavingLiveMonitor(FakeLiveMonitor):
    """Saves through the real controller's save, so figures/ holds the real
    page and state a session leaves behind."""

    def save(self, figures_dir: Path, state: dict) -> None:
        LiveMonitorController(auto_open=False).save(figures_dir, state)


class TestAMalformedPanelDoesNotEndTheSession:
    """The live monitor is a view of the data, not the data. A panel whose
    payload turns malformed mid-run is loud — one ERROR in session.log, and an
    error card in its place on the page and in the saved page — and the
    recording goes on."""

    PROBLEM = "heatmap colour range is empty: vmin and vmax are both 0.4; vmin must be below vmax"

    def run(self, tmp_path: Path, caplog):
        live_monitor = SavingLiveMonitor([])
        analysis = FlatteningSlice()
        harness = SessionHarness(tmp_path, n_trials=4, live=analysis, **wired(live_monitor))
        with caplog.at_level(logging.ERROR, logger="alhazen.session.runner"):
            harness.runner.run()
        return harness, live_monitor, analysis

    @staticmethod
    def slice_of(state: dict) -> dict:
        (panel,) = [p for p in state["panels"] if p["title"] == FlatteningSlice.TITLE]
        return panel["data"]

    def test_every_trial_is_recorded_and_the_session_completes(self, tmp_path: Path, caplog):
        harness, live_monitor, analysis = self.run(tmp_path, caplog)
        assert analysis.trials == 4
        assert len(harness.recorder.trials) == 4
        rows = harness.paths.trials_path.read_text(encoding="utf-8").strip().splitlines()
        assert len(rows) == 1 + 4  # header and four trials
        assert live_monitor.states[-1]["status"] == "complete"
        assert analysis.finished
        assert harness.paths.manifest_path.exists()

    def test_one_error_names_the_panel_and_the_field(self, tmp_path: Path, caplog):
        self.run(tmp_path, caplog)
        errors = [r for r in caplog.records if r.levelno == logging.ERROR]
        # Malformed for three trials' publishes and teardown's: logged once.
        assert len(errors) == 1, [r.getMessage() for r in errors]
        message = errors[0].getMessage()
        assert f"live monitor panel {FlatteningSlice.TITLE!r} is not drawn" in message
        assert self.PROBLEM in message
        assert "The session goes on" in message

    def test_the_page_shows_the_problem_in_the_panels_place(self, tmp_path: Path, caplog):
        _harness, live_monitor, _analysis = self.run(tmp_path, caplog)
        forms = [self.slice_of(state)["form"] for state in live_monitor.states]
        # Drawn while well formed (before trial 1, after it), then the card.
        assert forms[:2] == ["heatmap", "heatmap"]
        assert set(forms[2:]) == {"error"}
        card = self.slice_of(live_monitor.states[-1])
        assert card == {"form": "error", "message": f"Malformed map: {self.PROBLEM}"}

    def test_the_saved_page_shows_the_same_card(self, tmp_path: Path, caplog):
        harness, _live_monitor, _analysis = self.run(tmp_path, caplog)
        figures = harness.paths.figures_dir
        saved = json.loads((figures / "live_monitor_state.json").read_text(encoding="utf-8"))
        assert self.slice_of(saved) == {
            "form": "error",
            "message": f"Malformed map: {self.PROBLEM}",
        }
        # The page embeds that state; its renderer draws an "error" form as
        # the red card (tests/js/page.test.mjs).
        page = (figures / "live_monitor.html").read_text(encoding="utf-8")
        assert f"Malformed map: {self.PROBLEM}" in page
        assert '"form": "error"' in page


class TestTrackerSettingsThroughThePause:
    def test_a_setting_from_the_page_is_applied_reported_and_recorded(self, tmp_path: Path):
        clock = FakeClock()
        gaze = GazeSample(gx=SCREEN.width_px / 2, gy=SCREEN.height_px / 2, t=0.0)
        tracker = IrisScriptedTracker([(0.0, gaze)], clock)
        commands = ScriptedCommands([[Command.PAUSE]])
        # The iris size is a tracking setting: the fit made before the change
        # is stale, so Resume is refused until a calibration is made after it.
        live_monitor = FakeLiveMonitor([[], [], ["resume"], ["calibrate"], ["resume"]])
        live_monitor.setting_batches = [[], [("iris_size_px", 124)]]
        harness = SessionHarness(
            tmp_path,
            n_trials=1,
            commands=commands,
            tracker=tracker,
            clock=clock,
            **wired(live_monitor),
        )
        harness.runner.run()

        assert tracker.iris == 124
        paused = [s["message"] for s in live_monitor.states if s["status"] == "paused"]
        assert "Iris size set to 124 px (was 96 px)." in paused, paused
        settings = [e.payload for e in harness.collector.events if e.name == "TRACKER_SETTING"]
        assert len(settings) == 1
        assert (
            settings[0].items()
            >= {
                "setting": "iris_size_px",
                "value": 124,
                "previous": 96,
                "fit_invalidated": True,
            }.items()
        )
        assert any("fit is stale" in message for message in paused), paused
        assert harness.runner._eyetracker.fit_stale is None


class TestCameraThroughThePause:
    """A tracker with a camera streams its image while the session is paused,
    about fifteen frames a second, beside a state that republishes the panel's
    words about once a second — and the saved copy never carries the
    picture."""

    def _run(self, tmp_path: Path, batches: list[list[str]]):
        clock = FakeClock()
        gaze = GazeSample(gx=SCREEN.width_px / 2, gy=SCREEN.height_px / 2, t=0.0)
        tracker = CameraScriptedTracker([(0.0, gaze)], clock)
        commands = ScriptedCommands([[Command.PAUSE]])
        live_monitor = FakeLiveMonitor(batches)
        harness = SessionHarness(
            tmp_path,
            n_trials=1,
            commands=commands,
            tracker=tracker,
            clock=clock,
            **wired(live_monitor),
        )
        harness.runner.run()
        return harness, tracker, live_monitor

    @staticmethod
    def _camera(state: dict) -> dict:
        return next(p["data"] for p in state["panels"] if p["title"] == "Camera")

    def test_the_image_streams_while_the_words_refresh_about_once_a_second(self, tmp_path: Path):
        from alhazen.session.eyetracker import CAMERA_STREAM_S

        # The pause loop waits 10 ms of simulated time per poll: 250 empty
        # polls are 2.5 s of pause.
        harness, tracker, live_monitor = self._run(tmp_path, [[]] * 250 + [["resume"]])

        # Frames stream on their own channel, about fifteen a second, each a
        # fresh read: the loop's 10 ms steps put them 70 ms apart.
        times = [t for _pixels, t in live_monitor.frames]
        assert 30 <= len(times) <= 45, len(times)
        gaps = [later - earlier for earlier, later in zip(times, times[1:], strict=False)]
        assert min(gaps) >= CAMERA_STREAM_S - 1e-9
        assert max(gaps) <= CAMERA_STREAM_S + 0.011
        assert len({int(pixels[0, 0]) for pixels, _t in live_monitor.frames}) == len(times)

        # The state still republishes the panel's words about once a second,
        # and says the image streams instead of carrying it.
        paused = [s for s in live_monitor.states if s["status"] == "paused"]
        assert len(paused) == 3, [s["message"] for s in paused]
        cameras = [self._camera(s) for s in paused]
        assert all(c["stream"] is True and c["pixels"] == "" for c in cameras)
        assert {s["message"] for s in paused} == {"Paused — browser controls are enabled."}
        assert live_monitor.states[-1]["status"] == "complete"

    def test_each_streamed_frame_goes_out_with_its_own_eye_markers(self, tmp_path: Path):
        harness, tracker, live_monitor = self._run(tmp_path, [[]] * 30 + [["resume"]])
        # This tracker cannot place the eyes, and the runner says exactly that.
        assert live_monitor.frame_eyes and set(map(repr, live_monitor.frame_eyes)) == {"None"}

        class Marking(CameraScriptedTracker):
            def camera_frame(self) -> CameraFrame:
                frame = super().camera_frame()
                # A different place in every frame, so a marker sent with the
                # wrong frame would show.
                eye = CameraEye(eye="left", x=float(self.reads), y=1.0, iris_px=2.0)
                return CameraFrame(frame.pixels, t=frame.t, eyes=(eye,))

        clock = FakeClock()
        gaze = GazeSample(gx=SCREEN.width_px / 2, gy=SCREEN.height_px / 2, t=0.0)
        marking = FakeLiveMonitor([[]] * 30 + [["resume"]])
        SessionHarness(
            tmp_path / "marking",
            n_trials=1,
            commands=ScriptedCommands([[Command.PAUSE]]),
            tracker=Marking([(0.0, gaze)], clock),
            clock=clock,
            **wired(marking),
        ).runner.run()
        assert len(marking.frames) >= 2
        for (pixels, _t), eyes in zip(marking.frames, marking.frame_eyes, strict=True):
            # The fake's pixels are its read count, and so is the marker's x.
            assert eyes == [{"eye": "left", "x": float(pixels[0, 0]), "y": 1.0, "iris_px": 2.0}]

    def test_a_rig_without_a_camera_is_not_republished(self, tmp_path: Path):
        clock = FakeClock()
        gaze = GazeSample(gx=SCREEN.width_px / 2, gy=SCREEN.height_px / 2, t=0.0)
        tracker = FreshScriptedTracker([(0.0, gaze)], clock)
        commands = ScriptedCommands([[Command.PAUSE]])
        live_monitor = FakeLiveMonitor([[]] * 250 + [["resume"]])
        harness = SessionHarness(
            tmp_path,
            n_trials=1,
            commands=commands,
            tracker=tracker,
            clock=clock,
            **wired(live_monitor),
        )
        harness.runner.run()
        assert [s["status"] for s in live_monitor.states].count("paused") == 1

    def test_the_saved_copy_leaves_the_pixels_out(self, tmp_path: Path):
        harness, tracker, live_monitor = self._run(tmp_path, [[], ["resume"]])

        saved = json.loads(
            (harness.paths.figures_dir / "live_monitor_state.json").read_text(encoding="utf-8")
        )
        camera = self._camera(saved)
        assert camera["form"] == "image" and camera["pixels"] == ""
        assert camera["note"] == "Image left out of the saved copy"
        # The live pause page did show the picture, streamed beside the state.
        live = next(s for s in live_monitor.states if s["status"] == "paused")
        assert self._camera(live)["stream"] is True
        assert live_monitor.frames


class TestStaleCommandsAreDiscarded:
    """A command accepted in the milliseconds between the browser seeing
    "paused" and the runner resuming used to sit in the queue and fire at the
    NEXT pause — a reward delivered, or a session quit, minutes after the
    click that asked for it."""

    def test_a_command_queued_before_the_pause_never_fires(self, tmp_path: Path):
        reward = SimulatedReward()
        commands = ScriptedCommands([[Command.PAUSE]])
        # A manual reward left over from before this pause, then a resume.
        live_monitor = FakeLiveMonitor([["manual_reward"], ["resume"]])
        harness = SessionHarness(
            tmp_path,
            n_trials=1,
            commands=commands,
            reward=reward,
            manual_reward=lambda: reward.deliver(RewardPulses(n_pulses=1)),
            **wired(live_monitor),
        )

        harness.runner.run()

        assert reward.deliveries == []
        assert live_monitor.states[-1]["status"] == "complete"

    def test_a_click_queued_while_a_procedure_ran_never_fires(self, tmp_path: Path):
        """The browser keeps accepting clicks for ~0.2 s after a procedure
        starts, until it learns of the "calibrating" status. A double-click
        on Calibrate is the common case: without the drain, the second click
        ran a whole second calibration after the first, with nobody at the
        rig expecting it."""
        clock = FakeClock()
        gaze = GazeSample(gx=SCREEN.width_px / 2, gy=SCREEN.height_px / 2, t=0.0)
        tracker = FreshScriptedTracker([(0.0, gaze)], clock)
        commands = ScriptedCommands([[Command.PAUSE]])
        # Second batch: a double-click, two Calibrates in one poll. Third: a
        # Validate the server accepted before it saw "calibrating". Then a
        # Resume clicked after the buttons came back, which must still work.
        live_monitor = FakeLiveMonitor(
            [[], ["calibrate", "calibrate"], [DURING, "validate"], ["resume"]]
        )
        harness = SessionHarness(
            tmp_path,
            n_trials=1,
            commands=commands,
            tracker=tracker,
            clock=clock,
            **wired(live_monitor),
        )

        harness.runner.run()

        names = [event.name for event in harness.collector.events]
        assert names.count("CALIBRATION") == 1, names
        assert "VALIDATION" not in names, names
        assert "RESUMED" in names, names
        assert live_monitor.states[-1]["status"] == "complete"

    def test_a_stale_quit_does_not_end_the_next_pause(self, tmp_path: Path):
        commands = ScriptedCommands([[Command.PAUSE]])
        live_monitor = FakeLiveMonitor([["quit"], ["resume"]])
        harness = SessionHarness(tmp_path, n_trials=2, commands=commands, **wired(live_monitor))

        harness.runner.run()

        # The session resumed and ran its remaining trials rather than being
        # quit by a click nobody made during this pause.
        assert [row["trial_index"] for row in harness.recorder.trials] == [2, 3]


class TestSections:
    """Panels are read in groups, and the sidebar shows one group at a time —
    a live monitor that shows everything at once is a page to scroll rather than
    a thing to watch."""

    def test_each_kind_files_itself(self):
        by_kind = {
            panel.kind: panel.resolved_section for panel in LiveMonitorSpec().resolved_panels()
        }
        assert by_kind == {
            "performance": "Session",
            "rewards": "Session",
            "outcomes": "Session",
            "histogram": "Behavior",
            "responses": "Behavior",
            "scatter": "Gaze",
            "traces": "Gaze",
            "vectors": "Gaze",
        }

    def test_a_spec_that_spells_it_behaviour_files_into_the_same_group(self):
        panel = LiveMonitorPanel(kind="stat", title="RT", value="rt_ms", section="Behaviour")
        assert panel.resolved_section == "Behavior"

    def test_a_series_panel_says_its_axis_order(self):
        # The first series has met only the highest level so far.
        rows = [
            {"completed": True, "contrast": 0.8, "sign": -1, "bias": 1.0},
            {"completed": True, "contrast": 0.1, "sign": 1, "bias": 0.2},
            {"completed": True, "contrast": 0.8, "sign": 1, "bias": 0.9},
        ]
        panel = LiveMonitorPanel(
            kind="grouped_mean", title="Bias", value="bias", group="contrast", series="sign"
        )
        assert panel_payload(panel, rows, [])["levels"] == ["0.1", "0.8"]

    def test_a_grouped_mean_can_draw_95_percent_intervals_and_name_its_axis(self):
        rows = [{"completed": True, "contrast": 0.1, "bias": b} for b in (1.0, 2.0, 3.0)]
        rows.append({"completed": True, "contrast": 0.8, "bias": 5.0})
        panel = LiveMonitorPanel(
            kind="grouped_mean",
            title="Bias",
            value="bias",
            group="contrast",
            error="ci95",
            y_label="Motion-induced bias (°)",
        )
        data = panel_payload(panel, rows, [])
        three, one = data["groups"]
        # mean 2, sd 1, n 3: 2 ± 4.303 / sqrt(3).
        assert three["low"] == pytest.approx(2 - 4.303 / 3**0.5, abs=1e-3)
        assert three["high"] == pytest.approx(2 + 4.303 / 3**0.5, abs=1e-3)
        assert "sem" not in three
        # One trial has no interval: a bare dot.
        assert one["sem"] is None and "low" not in one
        assert data["error_label"] == "Mean, 95% CI"
        assert data["y_label"] == "Motion-induced bias (°)"
        plain = panel_payload(panel.model_copy(update={"error": None, "y_label": None}), rows, [])
        assert "sem" in plain["groups"][0] and plain["error_label"] == "Mean ± s.e.m."

    def test_students_t_beyond_the_table(self):
        from alhazen.live_monitor.panels import _t975

        assert _t975(1) == 12.706
        assert _t975(30) == 2.042
        assert _t975(40) == pytest.approx(2.0211, abs=1e-3)
        assert _t975(120) == pytest.approx(1.9799, abs=1e-3)
        assert _t975(10**6) == pytest.approx(1.96, abs=1e-3)

    def test_a_grouped_panels_baseline_reaches_the_page(self):
        rows = [{"completed": True, "contrast": c, "bias": -0.8} for c in (0.1, 0.8)]
        panel = LiveMonitorPanel(
            kind="grouped_mean", title="Bias", value="bias", group="contrast", baseline=0.0
        )
        assert panel_payload(panel, rows, [])["baseline"] == 0.0
        rate = LiveMonitorPanel(
            kind="grouped_rate", title="Accuracy", group="contrast", baseline=0.5
        )
        scored = [{**row, "correct": True} for row in rows]
        assert panel_payload(rate, scored, [])["baseline"] == 0.5
        plain = panel.model_copy(update={"baseline": None})
        assert "baseline" not in panel_payload(plain, rows, [])

    def test_a_task_with_its_own_conditions_plots_gets_no_generic_ones(self):
        own = LiveMonitorPanel(
            kind="grouped_mean", title="Bias by contrast", value="mib_signed_dva", group="contrast"
        )
        generic = LiveMonitorSpec().resolved_panels(("contrast",))
        assert "Accuracy by contrast" in [p.title for p in generic]

        mine = LiveMonitorSpec(panels=(own,)).resolved_panels(("contrast",))
        conditions = [p.title for p in mine if p.resolved_section == "Conditions"]
        assert conditions == ["Bias by contrast"]
        # The spatial panels are still coloured by the first condition.
        assert {p.color_by for p in mine if p.kind == "scatter"} == {"contrast"}

        # A panel filed elsewhere is not a statement about the conditions.
        other = LiveMonitorPanel(kind="stat", title="RT", value="rt_ms")
        kept = LiveMonitorSpec(panels=(other,)).resolved_panels(("contrast",))
        assert "Accuracy by contrast" in [p.title for p in kept]

    def test_a_task_can_file_its_own_panels_together(self):
        panel = LiveMonitorPanel(
            kind="histogram", title="Pupil", value="pupil_mm", section="Pupillometry"
        )
        assert panel.resolved_section == "Pupillometry"

    def test_condition_panels_are_filed_under_conditions(self):
        resolved = LiveMonitorSpec().resolved_panels(["coherence"])
        automatic = [p for p in resolved if "by coherence" in p.title]
        assert automatic and all(p.resolved_section == "Conditions" for p in automatic)

    def test_the_section_travels_with_every_panel(self):
        # The page groups by this, so it has to be on the wire even though the
        # panel model stores it as None until it is resolved.
        state = live_monitor_state(
            revision=1,
            status="running",
            identity={},
            trials=[],
            events=[],
            spec=LiveMonitorSpec(),
        )
        assert all(panel["section"] for panel in state["panels"])


class TestPage:
    """The page is assembled from three source files at import time and must
    end up self-contained: the server answers no request for an asset, and the
    copy saved to figures/ opens from a filesystem with no server at all."""

    def page(self) -> str:
        from alhazen.live_monitor.runtime import page_html

        return page_html("null")

    def test_the_stylesheet_and_renderer_are_inlined(self):
        html = self.page()
        assert "__STYLE__" not in html and "__SCRIPT__" not in html
        assert "--series-1:" in html  # the stylesheet
        assert "function drawLineChart(" in html  # the renderer

    def test_every_allowed_command_has_a_button(self):
        # A command the server would accept but the page has no button for is
        # a control nobody can reach; a button for a command the server
        # refuses is a control that silently does nothing. The page draws one
        # button per name the session lists (OperatorCommands.controls, in
        # ORDER), so ORDER and the server's names are kept equal.
        from alhazen.live_monitor.controls import KNOWN_COMMANDS
        from alhazen.session.operator_commands import ORDER

        assert set(ORDER) == KNOWN_COMMANDS and len(ORDER) == len(KNOWN_COMMANDS)
        assert "data-controls-host" in self.page()

    def test_the_calibrating_status_has_its_own_colour(self):
        # The status a procedure publishes under has its own colour. What the
        # renderer does with the eye-tracker panels and that status (the
        # camera picture, a verdict tile's status, the progress notice) is
        # run in tests/js/page.test.mjs; the stylesheet is not, so this stays.
        html = self.page()
        assert '#status[data-state="calibrating"]' in html

    def test_nothing_is_fetched_from_the_network(self):
        # A rig has no internet and a saved figure outlives any CDN.
        html = self.page()
        assert "https://" not in html
        assert "<script src" not in html and "<link" not in html

    def test_the_grid_rebuild_preserves_the_readers_scroll_position(self):
        """Every completed trial rebuilds the panel grid, and a browser laying
        out the momentarily-empty document clamps scroll to zero. At one trial
        every few seconds that makes any panel below the fold unreadable.

        Asserted against the asset rather than run in tests/js, because the
        fake page there has no layout and so cannot clamp a scroll position.
        It checks the ORDER too: restoring before the panels are painted
        would clamp against a height that is about to grow.
        """
        from alhazen.live_monitor import runtime

        script = (runtime._ASSETS / "live_monitor.js").read_text(encoding="utf-8")
        render = script[script.index("function render()") :]
        render = render[: render.index("\n}")]

        assert "scrollingElement" in render, "render() does not preserve scroll position"
        assert render.index("scrollTop") < render.index("replaceChildren"), (
            "scroll position must be captured before the grid is rebuilt"
        )
        assert render.rindex("scrollTop") > render.rindex("paintPanel"), (
            "scroll position must be restored after the panels are painted"
        )

    def test_missing_assets_fail_loudly_rather_than_serving_a_blank_page(self, monkeypatch):
        from alhazen.live_monitor import runtime

        runtime._page_template.cache_clear()
        monkeypatch.setattr(runtime, "_ASSETS", Path("/nonexistent/assets"))
        try:
            with pytest.raises(SessionError, match="live monitor assets are missing"):
                runtime.page_html("null")
        finally:
            runtime._page_template.cache_clear()


class TestPanelData:
    """Every panel travels with the data it draws, computed over the whole
    session — the page renders, it does not analyse."""

    def state(self, *, max_rows=None, panels=None):
        trials = [
            {
                "trial_index": i,
                "outcome": "CORRECT" if i % 5 else "FIX_BREAK",
                "completed": i % 5 != 0,
                "success": i % 5 != 0,
                "rt_ms": 300 + i,
            }
            for i in range(1, 51)
        ]
        events = [
            {
                "trial_index": i,
                "event": "REWARD",
                "t": float(i),
                "payload_json": json.dumps(
                    {"manual": False, "pulses": {"n_pulses": 2, "pulse_ms": 100}}
                ),
            }
            for i in range(1, 51)
            if i % 5
        ]
        spec = LiveMonitorSpec(panels=tuple(panels or ()), include_defaults=panels is None)
        return live_monitor_state(
            revision=1,
            status="running",
            identity={},
            trials=trials,
            events=events,
            spec=spec,
            max_rows=max_rows,
        )

    def panel(self, state, kind):
        return next(panel for panel in state["panels"] if panel["kind"] == kind)

    def test_each_panel_carries_its_drawn_data(self):
        state = self.state()
        assert self.panel(state, "performance")["data"]["form"] == "line"
        assert self.panel(state, "outcomes")["data"]["form"] == "bars"

    def test_the_truncated_echo_never_truncates_the_plots(self):
        # max_rows bounds what a between-trial update costs to serialise. If
        # the panels were computed from that window instead of the session, a
        # long run's cumulative reward curve would start partway up.
        state = self.state(max_rows=5)

        assert len(state["trials"]) == 5 and state["n_trials"] == 50
        assert len(state["events"]) == 5 and state["n_events"] == 40
        assert self.panel(state, "outcomes")["data"]["total"] == 50
        reward = self.panel(state, "rewards")["data"]
        assert reward["series"][0]["points"][0] == [0.0, 0.0]
        assert reward["series"][0]["points"][-1][1] == pytest.approx(40 * 0.2)

    def test_condition_fields_colour_and_group_the_defaults(self):
        # The runner learns the factors from the conditions it served, so a
        # task gets condition-aware monitoring without declaring anything.
        state = live_monitor_state(
            revision=1,
            status="running",
            identity={},
            trials=[
                {
                    "trial_index": i,
                    "side": "left" if i % 2 else "right",
                    "completed": True,
                    "success": i % 3 != 0,
                    "endpoint_x_dva": 8.0,
                    "endpoint_y_dva": 0.0,
                }
                for i in range(1, 11)
            ],
            events=[],
            spec=LiveMonitorSpec(),
            condition_fields=["side"],
        )
        titles = [panel["title"] for panel in state["panels"]]

        assert "Accuracy by side" in titles and "Landing error by side" in titles
        landings = next(p for p in state["panels"] if p["kind"] == "scatter")
        assert landings["color_by"] == "side"
        assert [s["name"] for s in landings["data"]["series"]] == ["left", "right"]

    def test_without_conditions_nothing_is_added_or_coloured(self):
        state = self.state()
        assert all("by " not in panel["title"] for panel in state["panels"])
        assert next(p for p in state["panels"] if p["kind"] == "scatter")["color_by"] is None

    def test_a_task_panel_is_resolved_and_computed_like_any_other(self):
        panel = LiveMonitorPanel(kind="stat", title="Median RT", value="rt_ms", agg="median")
        state = self.state(panels=[panel])
        assert self.panel(state, "stat")["data"]["value"] == "326"  # median of 301..350


class TestTheChildDoesNotLeak:
    """The live monitor is a child PROCESS. Only `display.open()` was guarded, so
    anything that failed after `controller.start()` — a tracker that will not
    connect, a measured refresh rate that disagrees with the config, an event
    name the rig maps but the task never declares — left a server running with
    nothing driving it, and the next session's port already taken."""

    def rig(self, tmp_path, **devices):
        from alhazen.config.models import DevicesConfig, DisplayConfig, LiveMonitorConfig, RigConfig
        from support import MONITOR

        return RigConfig(
            monitor=MONITOR,
            display=DisplayConfig(backend="simulated"),
            live_monitor=LiveMonitorConfig(enabled=True, auto_open=False),
            devices=DevicesConfig(**devices),
            data_root=tmp_path,
        )

    def build(self, tmp_path, monkeypatch, rig, **kwargs):
        from alhazen.config.models import Duration
        from alhazen.core.events import EventSchema
        from alhazen.paradigms.base import Condition, SimpleSequence
        from alhazen.session import builder as builder_module
        from alhazen.task.plan import TrialPlan
        from support import COMPLETED, RunForFrames

        started: list[object] = []
        stopped: list[object] = []

        class SpyController:
            def __init__(self, port=0, auto_open=True):
                self.url = "http://127.0.0.1:0/"

            def start(self):
                started.append(self)

            def stop(self):
                stopped.append(self)

            def publish(self, state):
                pass

        monkeypatch.setattr(builder_module, "LiveMonitorController", SpyController)

        def go():
            return builder_module.build_session(
                rig=rig,
                subject="t01",
                session=1,
                run=1,
                task_name="test-task",
                task_params=Duration(ms=1),  # any model; nothing reads it here
                event_schema=EventSchema(("FIX_ON",)),
                build_trial=lambda setup: TrialPlan(phases=[RunForFrames(0, COMPLETED)]),
                make_source=lambda params, rng: SimpleSequence(
                    [Condition({})], n_repeats=1, rng=rng
                ),
                simulated_frame_period_s=0.0,
                date_yyyymmdd="20260826",
                # Wired from parts, so no task class to read a version from.
                experiment_version="0.1.0",
                **kwargs,
            )

        return go, started, stopped

    def test_a_successful_build_leaves_the_child_running(self, tmp_path, monkeypatch):
        go, started, stopped = self.build(tmp_path, monkeypatch, self.rig(tmp_path))

        runner = go()

        assert runner is not None
        assert len(started) == 1 and stopped == []

    def test_a_failure_after_start_stops_the_child(self, tmp_path, monkeypatch):
        from alhazen.config.models import SyncHwConfig
        from alhazen.errors import ConfigError

        # A sync line naming an event the task never declares: a validation
        # failure that happens well after the live monitor has been started.
        rig = self.rig(
            tmp_path, sync=SyncHwConfig(backend="simulated", event_lines={"NOPE": "Dev1/line0"})
        )
        go, started, stopped = self.build(tmp_path, monkeypatch, rig)

        with pytest.raises(ConfigError, match="NOPE"):
            go()

        assert len(started) == 1 and len(stopped) == 1

    def test_a_tracker_that_will_not_connect_stops_the_child(self, tmp_path, monkeypatch):
        from alhazen.errors import TrackerError

        class DeadTracker:
            def connect(self):
                raise TrackerError("no link to the Host PC")

        go, started, stopped = self.build(
            tmp_path, monkeypatch, self.rig(tmp_path), tracker=DeadTracker()
        )

        with pytest.raises(TrackerError):
            go()

        assert len(started) == 1 and len(stopped) == 1


def _declarations(body: str) -> dict[str, str]:
    """A CSS rule's declarations as {property: value}."""
    pairs = (part.split(":", 1) for part in body.split(";") if ":" in part)
    return {name.strip(): value.strip() for name, value in pairs}


class TestOffButtonsAndThePanelBand:
    """The stylesheet's part of two phone and pointer fixes, checked against
    the file (tests/js does not run CSS; the screenshots are in the round-3
    report). An off command button (aria-disabled) once looked hovered under
    the pointer after a click on it; the panel row on a phone scrolled
    sideways and hid its last name under the theme button."""

    @staticmethod
    def _rules():
        """(selector, declarations) for every rule, a selector list split at
        its top-level commas (not the ones inside :is(…) or :not(…))."""
        from alhazen.live_monitor import runtime

        css = (runtime._ASSETS / "live_monitor.css").read_text(encoding="utf-8")
        css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
        for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
            depth, start = 0, 0
            for i, char in enumerate(selectors + ","):
                depth += {"(": 1, ")": -1}.get(char, 0)
                if char == "," and depth == 0:
                    yield " ".join(selectors[start:i].split()), _declarations(body)
                    start = i + 1

    def test_no_hover_or_press_rule_restyles_an_off_button(self):
        """Every `button.control` :hover/:active rule either leaves an off
        button out or is the one guard that keeps the off look."""
        guards = []
        for selector, body in self._rules():
            if "button.control" not in selector or not re.search(r":hover|:active", selector):
                continue
            if ':not([aria-disabled="true"])' in selector:
                continue
            assert '[aria-disabled="true"]' in selector, selector
            guards.append((selector, body))
        assert len(guards) == 1, guards
        selector, body = guards[0]
        for state in (":hover", ":active", ":focus"):
            assert state in selector, selector
        assert ':not([data-pending="true"])' in selector, "a waiting command keeps its own look"
        off = [
            b
            for s, b in self._rules()
            if s == 'button.control[aria-disabled="true"]' and "background" in b
        ][-1]
        assert body and all(off.get(prop) == value for prop, value in body.items()), (body, off)

    def test_labels_on_the_trial_picture_are_filled_text(self):
        """A label is an annotation by default, and the annotation rule's
        fill: none and stroke once drew it as hollow outlined letters."""
        rules = dict(self._rules())
        label = rules[".trial-stage-box text.trial-shape"]
        assert label["fill"] == "var(--ink-2)" and label["stroke"] == "none", label
        # Scoped to the stage, (0,2,1), so it outranks the role rules' (0,2,0).
        assert "fill" in rules[".trial-shape.role-annotation"]

    def test_the_narrow_band_wraps_its_panel_row(self):
        """Under 860 px the panel row wraps rather than scrolling sideways."""
        sections = [body for selector, body in self._rules() if selector == ".sections"]
        assert sections, "no .sections rule"
        assert not any("overflow-x" in body for body in sections)
        assert all(body.get("flex-wrap", "wrap") == "wrap" for body in sections)


class TestFigureConventionsInTheRenderer:
    """Checked against the stylesheet, which tests/js does not execute. The
    renderer's own figure conventions (colour slots, error-bar legends,
    spines, export sizes) are run in tests/js/charts.test.mjs."""

    @staticmethod
    def _asset(name):
        from alhazen.live_monitor import runtime

        return (runtime._ASSETS / name).read_text(encoding="utf-8")

    def test_the_hover_crosshair_is_hidden_by_its_attribute_alone(self):
        """A stylesheet `opacity` outranks the SVG attribute the script hides
        the crosshair with, and left a stray vertical line at x = 0 on every
        line chart."""

        css = self._asset("live_monitor.css")
        rule = re.search(r"\.hairline\s*\{([^}]*)\}", css)
        assert rule is not None, "no .hairline rule"
        assert not re.search(r"(^|[;\s])opacity\s*:", rule.group(1)), rule.group(1)


class ScriptedQuitQuestion:
    """The second-ESC question with scripted answers; records where it was
    asked and what the runner wired into it."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.asked: list[str] = []
        self.emit = None
        self.on_ask = None

    def ask(self, where, redraw=None):
        self.asked.append(where)
        if self.on_ask is not None:
            self.on_ask(where)
        answer = self.answers.pop(0)
        if self.emit is not None:
            self.emit("QUIT_CONFIRMATION", {"where": where, "quit": answer, "key": "x"})
        return answer


class TestTheQuitKeyAsksFirst:
    """2026-10-17: ESC at the pause menu asks before the session ends; the
    page's Quit was confirmed on the page and is not asked again."""

    def test_a_quit_key_at_the_rig_is_asked_and_a_no_keeps_the_pause(self, tmp_path: Path):
        commands = ScriptedCommands([[Command.PAUSE]], raw_keys=[["q"], [], ["escape"]])
        question = ScriptedQuitQuestion([False, True])
        live_monitor = FakeLiveMonitor([])
        harness = SessionHarness(
            tmp_path,
            n_trials=2,
            commands=commands,
            quit_confirmation=question,
            **wired(live_monitor),
        )

        harness.runner.run()

        assert question.asked == ["the pause menu", "the pause menu"]
        names = [event.name for event in harness.collector.events]
        assert names.count("QUIT_CONFIRMATION") == 2
        assert "RESUMED" not in names
        messages = [s["message"] or "" for s in live_monitor.states]
        assert any("a second ESC quits" in m for m in messages)
        assert any("Quit not confirmed" in m for m in messages)
        # The second ESC quit: the pause ended the session, and no trial ran after it.
        assert [s["status"] for s in live_monitor.states][-2:] == ["stopping", "stopped"]
        assert harness.recorder.trials == []

    def test_the_pages_quit_is_not_asked_again(self, tmp_path: Path):
        commands = ScriptedCommands([[Command.PAUSE]])
        question = ScriptedQuitQuestion([])
        live_monitor = FakeLiveMonitor([[], ["quit"]])
        harness = SessionHarness(
            tmp_path,
            n_trials=2,
            commands=commands,
            quit_confirmation=question,
            **wired(live_monitor),
        )

        harness.runner.run()

        assert question.asked == []
        assert any(s["status"] == "stopping" for s in live_monitor.states)


class TestTheInstructionsAnswerThePage:
    """2026-10-17: at the instructions screen Resume was greyed out, so the
    session could not start without clicking into the subject's window."""

    def test_resume_on_the_page_starts_the_session(self, tmp_path: Path):
        from alhazen.live_monitor.runtime import LiveMonitorCommand

        class Queue(FakeLiveMonitor):
            def poll_commands(self):
                if self.states and self.states[-1]["status"] == "waiting" and self.batches:
                    names = self.batches.pop(0)
                    return [LiveMonitorCommand(n, n, status="waiting") for n in names]
                return []

        live_monitor = Queue([["pause"], ["resume"]])
        holder: dict = {}

        def await_start():
            # What the attended gate does with the page (builder's
            # _psychopy_await_start): read the offered answers until one comes.
            for _ in range(10):
                for name in holder["runner"]._operator.take_offered():
                    return name == "resume"
            raise AssertionError("no answer from the page")

        harness = SessionHarness(
            tmp_path,
            n_trials=1,
            instructions="Look at the dot.",
            await_start=await_start,
            **wired(live_monitor),
        )
        holder["runner"] = harness.runner

        harness.runner.run()

        waiting = [s for s in live_monitor.states if s["status"] == "waiting"]
        assert waiting and waiting[0]["controls"]["available"] == ["resume", "quit"]
        assert "Resume starts" in waiting[0]["message"]
        results = [(r["name"], r["result"]) for r in live_monitor.ack_records[-1]]
        assert results == [("pause", "refused"), ("resume", "applied")]
        assert live_monitor.states[-1]["status"] == "complete"
        assert len(harness.recorder.trials) == 1
