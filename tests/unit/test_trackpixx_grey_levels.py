"""The camera image's grey levels: the pure measurement, its way from the
TRACKPixx3's frame to the Camera panel, the illuminator note, and what the
Calibration panel shows of each calibrated eye."""

from __future__ import annotations

import ast
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
import test_devices_viewpixx as backend_tests
import test_session_eyetracker as monitor_tests
from test_devices_viewpixx import connected
from test_trackpixx_honest_session import SetupTracker, trackpixx_session, walked

from alhazen.devices.eyetracker import trackpixx_setup as setup
from alhazen.devices.eyetracker.protocol import (
    CalibrationEye,
    CameraFrame,
    CameraGrey,
    EyeGrey,
)
from alhazen.devices.eyetracker.trackpixx_setup import grey_levels, illuminator_note
from alhazen.session.eyetracker import better_eye_line, calibration_eyes, grey_record
from fake_sdk import per_eye

fake_pypixxlib = backend_tests.fake_pypixxlib
fake_psychopy = backend_tests.fake_psychopy
session = monitor_tests.session

SKIN, IRIS, PUPIL = 120, 60, 10


def eye_image(height=200, width=300, centres=((100.0, 100.0),), pupil=10.0, iris=60.0):
    """A skin-grey image with, at each centre, an iris disc and a pupil disc."""
    image = np.full((height, width), SKIN, dtype=np.uint8)
    rows, columns = np.ogrid[:height, :width]
    for x, y in centres:
        distance2 = (rows - y) ** 2 + (columns - x) ** 2
        image[distance2 <= (iris / 2.0) ** 2] = IRIS
        image[distance2 <= pupil**2] = PUPIL
    return image


class TestGreyLevels:
    def test_the_known_levels_of_a_synthetic_eye(self):
        image = eye_image()
        grey = grey_levels(image, [("left", 100.0, 100.0, 10.0, 10.0, 60.0)])
        assert grey.mean == pytest.approx(float(image.mean()))
        assert grey.eyes == (EyeGrey("left", pupil=float(PUPIL), iris=float(IRIS)),)

    def test_each_eye_has_its_own_levels_under_the_name_given(self):
        image = eye_image(centres=((80.0, 100.0), (220.0, 100.0)))
        image[90:111, 210:231][image[90:111, 210:231] == PUPIL] = 30
        grey = grey_levels(
            image,
            [("right", 80.0, 100.0, 10.0, 10.0, 60.0), ("left", 220.0, 100.0, 10.0, 10.0, 60.0)],
        )
        assert [(e.eye, e.pupil, e.iris) for e in grey.eyes] == [
            ("right", 10.0, 60.0),
            ("left", 30.0, 60.0),
        ]

    def test_the_scale_is_the_cameras_own(self):
        image = np.full((50, 50), 255, dtype=np.uint8)
        grey = grey_levels(image, [("left", 25.0, 25.0, 5.0, 5.0, 30.0)])
        assert (grey.mean, grey.eyes[0].pupil, grey.eyes[0].iris) == (255.0, 255.0, 255.0)

    def test_an_elliptical_pupil_is_inside_its_minor_axis_and_the_ring_outside_its_major(self):
        # Wider than tall: the pupil's levels come from the disc of the minor
        # semi-axis, the ring's from outside the major one.
        image = np.full((200, 300), IRIS, dtype=np.uint8)
        rows, columns = np.ogrid[:200, :300]
        image[((columns - 100.0) / 20.0) ** 2 + ((rows - 100.0) / 8.0) ** 2 <= 1.0] = PUPIL
        grey = grey_levels(image, [("left", 100.0, 100.0, 20.0, 8.0, 80.0)])
        assert (grey.eyes[0].pupil, grey.eyes[0].iris) == (float(PUPIL), float(IRIS))

    def test_an_eye_at_the_edge_is_measured_on_what_the_image_has(self):
        image = eye_image(centres=((2.0, 3.0),))
        grey = grey_levels(image, [("left", 2.0, 3.0, 10.0, 10.0, 60.0)])
        assert grey.eyes == (EyeGrey("left", pupil=float(PUPIL), iris=float(IRIS)),)

    def test_an_eye_outside_the_image_has_no_level(self):
        grey = grey_levels(eye_image(), [("left", -500.0, -500.0, 10.0, 10.0, 60.0)])
        assert grey.eyes == (EyeGrey("left", pupil=None, iris=None),)

    def test_a_pupil_as_large_as_the_iris_circle_has_no_ring(self):
        grey = grey_levels(eye_image(), [("left", 100.0, 100.0, 40.0, 40.0, 60.0)])
        assert grey.eyes[0].pupil is not None and grey.eyes[0].iris is None

    def test_sizes_that_are_not_numbers_have_no_level(self):
        grey = grey_levels(eye_image(), [("left", 100.0, 100.0, float("nan"), 10.0, 60.0)])
        assert grey.eyes == (EyeGrey("left", pupil=None, iris=None),)

    def test_no_eye_found_is_the_image_mean_alone(self):
        image = eye_image()
        assert grey_levels(image, []) == CameraGrey(mean=pytest.approx(float(image.mean())))

    def test_the_frame_is_not_changed(self):
        image = eye_image()
        before = image.copy()
        grey_levels(image, [("left", 100.0, 100.0, 10.0, 10.0, 60.0)])
        assert np.array_equal(image, before)


class TestTheFrameCarriesItsGreyLevels:
    def device(self, fake_pypixxlib):
        """A full-resolution image with an eye where the fake device says
        each pupil is, and pupils of 20 by 16 px across."""
        libdpx = fake_pypixxlib.libdpx
        libdpx.pupil_centres = per_eye(right=(900.0, 500.0), left=(400.0, 500.0))
        libdpx.pupils = per_eye(right=(20.0, 16.0), left=(20.0, 16.0))
        image = eye_image(
            1024, 1280, centres=((400.0, 500.0), (900.0, 500.0)), pupil=20.0, iris=150.0
        )
        # The camera's right pupil is a little lighter.
        image[image == PUPIL] = np.where(np.nonzero(image == PUPIL)[1] > 640, 30, PUPIL).astype(
            np.uint8
        )
        libdpx.image = image
        return libdpx

    def test_they_are_measured_on_the_full_image_with_the_one_read(self, fake_pypixxlib):
        libdpx = self.device(fake_pypixxlib)
        tracker = connected()
        reads = libdpx.image_reads
        measure = tracker._grey_levels

        def with_no_device(*args):
            # The levels come from the pixels in hand: no device to call.
            held, tracker._libdpx = tracker._libdpx, None
            try:
                return measure(*args)
            finally:
                tracker._libdpx = held

        tracker._grey_levels = with_no_device
        frame = tracker.camera_frame()
        assert frame.pixels.shape != libdpx.image.shape
        assert libdpx.image_reads == reads + 1
        assert frame.grey is not None
        assert frame.grey.mean == pytest.approx(float(libdpx.image.mean()))
        levels = {eye.eye: (eye.pupil, eye.iris) for eye in frame.grey.eyes}
        assert levels == {"left": (10.0, 60.0), "right": (30.0, 60.0)}

    def test_the_levels_are_named_as_the_markers_are(self, fake_pypixxlib):
        self.device(fake_pypixxlib)
        frame = connected(camera_left_is="subject_right").camera_frame()
        assert sorted(eye.eye for eye in frame.eyes) == ["left", "right"]
        # The camera's left eye, the darker pupil, is the subject's right.
        levels = {eye.eye: eye.pupil for eye in frame.grey.eyes}
        assert levels == {"right": 10.0, "left": 30.0}

    def test_no_eye_found_leaves_the_image_mean(self, fake_pypixxlib):
        libdpx = self.device(fake_pypixxlib)
        libdpx.pupils = per_eye(right=(0.0, 0.0), left=(0.0, 0.0))
        frame = connected().camera_frame()
        assert frame.grey == CameraGrey(mean=pytest.approx(float(libdpx.image.mean())))


class GreyTracker(SetupTracker):
    grey: CameraGrey | None = CameraGrey(
        mean=28.04, eyes=(EyeGrey("left", 2.0, 20.26), EyeGrey("right", None, 18.0))
    )

    def camera_frame(self) -> CameraFrame:
        return replace(super().camera_frame(), grey=self.grey)


class TestTheCameraPanelsGreyLevels:
    def test_the_record_is_the_levels_under_the_markers_names(self):
        frame = CameraFrame(np.zeros((2, 2), np.uint8), t=0.0, grey=GreyTracker.grey)
        assert grey_record(frame) == {
            "mean": 28.0,
            "eyes": [
                {"eye": "left", "pupil": 2.0, "iris": 20.3},
                {"eye": "right", "pupil": None, "iris": 18.0},
            ],
        }

    def test_a_tracker_that_measures_none_has_no_record(self):
        assert grey_record(CameraFrame(np.zeros((2, 2), np.uint8), t=0.0)) is None

    def test_they_are_in_the_panel_with_the_line_about_the_threshold(self):
        data = trackpixx_session(GreyTracker).panel("Camera", camera=True)["data"]
        assert data["shows_grey"] is True
        assert data["grey"]["mean"] == 28.0 and len(data["grey"]["eyes"]) == 2
        assert data["threshold_note"] == setup.THRESHOLD_NOTE
        assert "0 (black) to 255 (white)" in data["threshold_note"]

    def test_a_tracker_without_them_says_nothing(self):
        data = trackpixx_session().panel("Camera", camera=True)["data"]
        assert not {"shows_grey", "grey", "threshold_note"} & set(data)

    def test_a_streamed_frame_brings_its_own(self):
        s = trackpixx_session(GreyTracker)
        frames: list[CameraFrame] = []
        s.monitor.camera_sink = frames.append
        s.monitor.stream_camera()
        data = s.panel("Camera", camera=True)["data"]
        assert data["shows_grey"] is True and "grey" not in data
        assert grey_record(frames[0])["mean"] == 28.0


class TestTheIlluminatorNote:
    @pytest.mark.parametrize(
        ("intensity", "species", "said"),
        [
            (5, None, True),
            (7, "human", True),
            (8, "human", False),
            (8, None, False),
            (3, "nhp", False),
            (None, "human", False),
        ],
    )
    def test_under_eight_on_a_rig_that_is_not_nhp(self, intensity, species, said):
        note = illuminator_note(intensity, species)
        assert (note == setup.ILLUMINATOR_NOTE) is said and (note is None) is not said

    def test_the_words_are_vpixxs(self):
        assert setup.ILLUMINATOR_NOTE == (
            "VPixx: leave the illuminator at 8 and set the brightness with the lens aperture ring."
        )

    def test_the_panel_says_it_and_changes_nothing(self):
        s = trackpixx_session()
        s.monitor.setting_values["led_intensity"] = 5
        data = s.panel("Camera", camera=True)["data"]
        assert data["illuminator_note"] == setup.ILLUMINATOR_NOTE
        assert s.monitor.setting_values["led_intensity"] == 5

    def test_the_panel_is_quiet_at_the_default_and_for_nhp(self):
        s = trackpixx_session()
        s.monitor.setting_values["led_intensity"] = 8
        assert "illuminator_note" not in s.panel("Camera", camera=True)["data"]
        s = trackpixx_session(species="nhp")
        s.monitor.setting_values["led_intensity"] = 3
        assert "illuminator_note" not in s.panel("Camera", camera=True)["data"]


def two_eyes(read_mean=0.4, other_mean=0.19, read_n=5, other_n=5, **changes):
    """A walk that read the left eye and also fitted the right."""
    return replace(
        walked(ok=True, note="", unmeasured=()),
        required_eyes=(
            CalibrationEye(
                "left",
                read_n,
                (),
                0.9,
                3,
                read_mean,
                n_looks=40,
                pupil_fraction=0.9,
                reflection_fraction=0.85,
            ),
        ),
        other_eyes=(
            CalibrationEye(
                "right",
                other_n,
                (),
                0.3,
                2,
                other_mean,
                required=False,
                n_looks=40,
                pupil_fraction=1.0,
                reflection_fraction=1.0,
            ),
        ),
        **changes,
    )


class TestTheBetterEyeLine:
    def test_under_half_the_read_eyes_error_with_as_many_targets(self):
        result = two_eyes(read_mean=0.4, other_mean=0.19)
        assert result.better_other_eye() is result.other_eyes[0]
        line = better_eye_line(result)
        assert line.startswith("The right eye, which this session does not read, fitted better")
        assert "0.19° against 0.40° for the left eye" in line
        assert "eyetracker.eye: right" in line and "monocular: true" in line

    @pytest.mark.parametrize("other_mean", [0.2, 0.21, 0.4, 0.8])
    def test_half_or_more_is_not_a_clear_margin(self, other_mean):
        result = two_eyes(read_mean=0.4, other_mean=other_mean)
        assert result.better_other_eye() is None and better_eye_line(result) is None

    def test_fewer_targets_measured_is_not_better(self):
        assert better_eye_line(two_eyes(other_mean=0.1, read_n=5, other_n=4)) is None
        assert better_eye_line(two_eyes(other_mean=0.1, read_n=4, other_n=5)) is not None

    def test_an_eye_with_no_fitted_error_is_not_compared(self):
        assert better_eye_line(two_eyes(other_mean=None)) is None
        assert better_eye_line(two_eyes(read_mean=None)) is None

    def test_one_eye_or_two_required_has_no_line(self):
        result = two_eyes()
        assert better_eye_line(replace(result, other_eyes=())) is None
        both = replace(result, required_eyes=(*result.required_eyes, *result.other_eyes))
        assert better_eye_line(replace(both, other_eyes=())) is None

    def test_camera_names_say_whose_side(self):
        line = better_eye_line(two_eyes(eye_naming="camera"))
        assert line.startswith("The camera's right eye,") and "the camera's left eye" in line
        assert "eyetracker.eye: right" in line

    @pytest.mark.parametrize("other_mean", [0.19, 0.4])
    def test_ok_is_what_the_walk_said(self, other_mean):
        for ok in (True, False, None):
            assert replace(two_eyes(other_mean=other_mean), ok=ok).ok is ok


class TestTheCalibrationPanelsTwoEyes:
    def test_the_two_eyes_are_side_by_side_left_first(self):
        data = calibration_eyes(two_eyes())
        assert data["eye_results"] == [
            {
                "eye": "left eye",
                "role": "read by the session",
                "measured": "5 of 5",
                "mean": "0.40°",
                "worst": "0.90° at target 3",
                "pupil": "90%",
                "reflection": "85%",
            },
            {
                "eye": "right eye",
                "role": "not read",
                "measured": "5 of 5",
                "mean": "0.19°",
                "worst": "0.30° at target 2",
                "pupil": "100%",
                "reflection": "100%",
            },
        ]
        assert data["eye_note"] == better_eye_line(two_eyes())

    def test_no_line_without_a_clear_margin(self):
        assert "eye_note" not in calibration_eyes(two_eyes(other_mean=0.3))

    def test_what_was_not_measured_is_a_dash(self):
        result = replace(two_eyes(), other_eyes=(CalibrationEye("right", 0, required=False),))
        column = calibration_eyes(result)["eye_results"][1]
        assert (column["mean"], column["worst"], column["pupil"]) == ("—", "—", "—")

    def test_a_result_with_no_eye_records_adds_nothing(self):
        assert calibration_eyes(replace(two_eyes(), required_eyes=(), other_eyes=())) == {}

    def test_the_panel_shows_them(self, session):
        s = session(validate_after_calibration=False)
        s.tracker.calibration = two_eyes()
        s.monitor.calibrate()
        data = s.panel("Calibration")["data"]
        assert [column["eye"] for column in data["eye_results"]] == ["left eye", "right eye"]
        assert data["eye_note"].startswith("The right eye")
        assert data["value"] != "NOT calibrated"


class TestTheCalibrationBackgroundIsTheTasks:
    """Pupil size follows luminance and the gaze estimate follows pupil size,
    so a calibration is to be done on the background the trials are drawn
    on. Both are the window's one clear colour: these pin that."""

    SRC = Path(__file__).resolve().parents[2] / "src" / "alhazen"

    def trees(self):
        for path in sorted(self.SRC.rglob("*.py")):
            yield path, ast.parse(path.read_text(encoding="utf-8"))

    def test_the_one_window_is_opened_on_the_one_background(self):
        from alhazen.display import psychopy_backend

        assert psychopy_backend.WINDOW_BACKGROUND == (0, 0, 0)
        opened = [
            (path.name, call)
            for path, tree in self.trees()
            for call in ast.walk(tree)
            if isinstance(call, ast.Call)
            and isinstance(call.func, ast.Attribute)
            and call.func.attr == "Window"
        ]
        assert [name for name, _ in opened] == ["psychopy_backend.py"]
        (colour,) = [k.value for k in opened[0][1].keywords if k.arg == "color"]
        assert isinstance(colour, ast.Name) and colour.id == "WINDOW_BACKGROUND"

    def test_nothing_changes_the_windows_colour_afterwards(self):
        def is_window(node: ast.AST) -> bool:
            name = node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "")
            return name in {"window", "_window", "win"}

        changed = []
        for path, tree in self.trees():
            for node in ast.walk(tree):
                targets = (
                    node.targets
                    if isinstance(node, ast.Assign)
                    else [node.target]
                    if isinstance(node, (ast.AugAssign, ast.AnnAssign))
                    else []
                )
                for target in targets:
                    if (
                        isinstance(target, ast.Attribute)
                        and target.attr in {"color", "colour", "backgroundColor"}
                        and is_window(target.value)
                    ):
                        changed.append(f"{path.name}:{node.lineno}")
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in {"setColor", "setBackgroundColor"}
                    and is_window(node.func.value)
                ):
                    changed.append(f"{path.name}:{node.lineno}")
        assert changed == []

    def test_a_walk_leaves_the_windows_colour_as_it_found_it(self, fake_pypixxlib, fake_psychopy):
        tracker = backend_tests.calibrating(fake_pypixxlib, fake_psychopy, calibration_type="HV5")
        window = tracker._display.window
        window.color = (0, 0, 0)
        fake_psychopy.keys.extend([backend_tests.START] + ["space"] * 5)
        tracker.calibrate()
        assert window.color == (0, 0, 0)

    def test_the_standard_targets_hole_is_the_windows_colour(self):
        source = (self.SRC / "devices" / "eyetracker" / "calibration_targets.py").read_text(
            encoding="utf-8"
        )
        assert "fillColor=window.color" in source
