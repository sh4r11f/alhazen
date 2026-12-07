"""Whose left and right on a TRACKPixx3 (scientific review B2-01).

VPixx's left and right are the sides of the camera image. The rig file says
which of the subject's eyes is on the left of it
(``eyetracker.camera_left_is``); with it, ``eye`` and every label, record and
reader name the SUBJECT's eyes, through one mapping. Without it everything is
the camera's, exactly as before, and says so.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import re
import shutil
from pathlib import Path
from typing import get_args

import pandas as pd
import pytest
import test_devices_viewpixx as backend_tests
import test_session_eyetracker as monitor_tests
from pydantic import ValidationError
from test_analysis_viewpixx import (
    FIXTURES,
    LEFT_COLUMNS_DEG,
    RIGHT_COLUMNS_DEG,
    assert_read_side,
    write_snapshot,
    write_two_sided_run,
)
from test_devices_viewpixx import START, calibrating, connected, guide_body
from test_session_eyetracker import CameraTracker
from test_session_eyetracker import result as monitor_result

from alhazen.analysis.io.viewpixx import (
    BinocularRecording,
    file_columns,
    read_run,
    read_run_binocular,
)
from alhazen.config.models import (
    EYETRACKER_IGNORED_FIELDS,
    VIEWPIXX_ONLY_FIELDS,
    DevicesConfig,
    DisplayConfig,
    EyeTrackerConfig,
    MonitorConfig,
    RigConfig,
)
from alhazen.devices.eyetracker import eye_naming
from alhazen.devices.eyetracker import viewpixx as viewpixx_module
from alhazen.devices.eyetracker.eye_naming import (
    camera_eye_of,
    eye_words,
    set_eyes_line,
    shown_eye_of,
    subject_eye_of,
    unknown_eyes_notice,
)
from alhazen.devices.eyetracker.protocol import CalibrationResult, CalibrationTarget, CameraEye
from alhazen.devices.eyetracker.settings import configured_settings
from alhazen.devices.eyetracker.viewpixx import (
    TRACKING_LOST_PX,
    calibrated_eye_message,
    eye_used_message,
    eyes_to_verify,
    parse_calibrated_eye,
    parse_eye_used,
    parse_subject_eyes,
    subject_eyes_message,
)
from alhazen.errors import DataError, TrackerError
from alhazen.session import checks
from alhazen.session.checks import check_rig
from alhazen.session.eyetracker import CAMERA_NAMES_NOTE
from alhazen.session.startup_calibration import (
    CalibrationLedger,
    ledger_entry,
    measurement_of,
    previous_calibration,
)
from fake_sdk import per_eye
from support import MONITOR, SCREEN

# The other modules' fixtures, under their own names.
fake_pypixxlib = backend_tests.fake_pypixxlib
fake_psychopy = backend_tests.fake_psychopy
session = monitor_tests.session

FACING = "subject_right"  # the camera faces the subject
MIRROR = "subject_left"  # the camera sees a mirror image
BACKEND_LOG = "alhazen.devices.eyetracker.viewpixx"
ASSETS = Path(checks.__file__).resolve().parents[1] / "cli" / "assets"


def messages_of(tracker) -> list[str]:
    return [text for _, _, text in tracker._messages]


# ----------------------------------------------------------------------
# The mapping
# ----------------------------------------------------------------------


class TestTheMapping:
    @pytest.mark.parametrize(
        ("eye", "camera_left_is", "camera", "subject"),
        [
            # A camera facing the subject: the two namings are opposite.
            ("left", FACING, "right", "left"),
            ("right", FACING, "left", "right"),
            ("average", FACING, "average", "average"),
            # A mirror image: they coincide.
            ("left", MIRROR, "left", "left"),
            ("right", MIRROR, "right", "right"),
            ("average", MIRROR, "average", "average"),
            # Not stated: `eye` is the camera's side, the subject's eye unknown.
            ("left", None, "left", None),
            ("right", None, "right", None),
            ("average", None, "average", "average"),
        ],
    )
    def test_truth_table(self, eye, camera_left_is, camera, subject):
        assert camera_eye_of(eye, camera_left_is) == camera
        assert subject_eye_of(camera, camera_left_is) == subject

    @pytest.mark.parametrize("camera_left_is", [FACING, MIRROR])
    @pytest.mark.parametrize("eye", ["left", "right", "average"])
    def test_there_and_back_is_the_same_eye(self, eye, camera_left_is):
        assert subject_eye_of(camera_eye_of(eye, camera_left_is), camera_left_is) == eye

    def test_the_name_shown_is_the_subjects_when_known_and_the_cameras_otherwise(self):
        assert shown_eye_of("left", FACING) == "right"
        assert shown_eye_of("left", MIRROR) == "left"
        assert shown_eye_of("left", None) == "left"
        assert eye_naming.eye_naming(FACING) == eye_naming.eye_naming(MIRROR) == "subject"
        assert eye_naming.eye_naming(None) == "camera"

    def test_a_text_says_when_a_name_is_the_cameras(self):
        assert eye_words("left", None) == "camera's left"
        assert eye_words("left", FACING) == "left"
        assert eye_words("average", None) == "average"

    @pytest.mark.parametrize(
        ("eye", "camera_left_is"), [("both", None), ("left", "mirror"), ("left", "subject")]
    )
    def test_an_unknown_word_is_refused(self, eye, camera_left_is):
        with pytest.raises(ValueError, match="unknown"):
            camera_eye_of(eye, camera_left_is)
        with pytest.raises(ValueError, match="unknown"):
            subject_eye_of(eye, camera_left_is)

    def test_the_set_up_line_says_it_in_plain_words(self):
        assert set_eyes_line("right", FACING) == (
            "eye: right is the subject's right eye, the TRACKPixx3's Left channel "
            "(camera_left_is: subject_right)"
        )
        assert "the TRACKPixx3's Right channel" in set_eyes_line("right", MIRROR)

    def test_vpixxs_orders_are_unchanged(self):
        assert viewpixx_module.NATIVE_EYE_ORDER == ("right", "left")
        assert viewpixx_module.PUPIL_EYE_ORDER == ("left", "right")


# ----------------------------------------------------------------------
# The rig field
# ----------------------------------------------------------------------


class TestTheRigField:
    def test_it_is_unset_by_default(self):
        assert EyeTrackerConfig(backend="viewpixx").camera_left_is is None

    @pytest.mark.parametrize("value", [FACING, MIRROR, None])
    def test_its_values(self, value):
        assert EyeTrackerConfig(backend="viewpixx", camera_left_is=value).camera_left_is == value

    @pytest.mark.parametrize("value", ["left", "right", "subject", "mirror", True])
    def test_any_other_value_is_refused(self, value):
        with pytest.raises(ValidationError):
            EyeTrackerConfig(backend="viewpixx", camera_left_is=value)

    @pytest.mark.parametrize("backend", ["eyelink", "mouse_sim", "scripted"])
    def test_it_is_refused_on_every_other_backend(self, backend):
        assert "camera_left_is" in VIEWPIXX_ONLY_FIELDS
        assert "camera_left_is" in EYETRACKER_IGNORED_FIELDS[backend]
        with pytest.raises(ValidationError, match="ignores camera_left_is"):
            EyeTrackerConfig(backend=backend, camera_left_is=FACING)

    def test_the_mapping_takes_the_models_values(self):
        annotation = EyeTrackerConfig.model_fields["camera_left_is"].annotation
        literal = next(arg for arg in get_args(annotation) if arg is not type(None))
        assert get_args(literal) == eye_naming.CAMERA_LEFT_IS

    def test_the_dashboards_option_list_agrees_with_the_model(self):
        script = (ASSETS / "workspace_options.js").read_text(encoding="utf-8")
        (line,) = [text for text in script.splitlines() if "et + 'camera_left_is'" in text]
        options = line[line.index("options:") :]
        assert tuple(re.findall(r"\['(subject_[a-z]+)'", options)) == eye_naming.CAMERA_LEFT_IS
        assert "nullable: true" in line and "when: etIs('viewpixx')" in line

    def test_no_shipped_rig_sets_it(self):
        rigs = Path(checks.__file__).resolve().parents[1] / "rigs"
        for path in sorted(rigs.glob("*.yaml")):
            text = path.read_text(encoding="utf-8")
            assert not re.search(r"^\s*camera_left_is:", text, re.MULTILINE), path.name
        assert "# camera_left_is: subject_right" in (rigs / "rig-vpixx.yaml").read_text(
            encoding="utf-8"
        )


# ----------------------------------------------------------------------
# The marks
# ----------------------------------------------------------------------


class TestTheMarks:
    def test_eye_used_names_the_rigs_eye_and_the_columns_read(self):
        assert eye_used_message("right", "left") == "EYE_USED right file:Left"
        assert eye_used_message("right") == "EYE_USED right file:Right"
        assert parse_eye_used("EYE_USED right file:Left") == ("right", "left")
        assert len(eye_used_message("right", "left").split()) == 3

    @pytest.mark.parametrize(
        ("stated", "mark"),
        [
            (FACING, "SUBJECT_EYES file:Left=right file:Right=left"),
            (MIRROR, "SUBJECT_EYES file:Left=left file:Right=right"),
            (None, "SUBJECT_EYES unknown"),
        ],
    )
    def test_subject_eyes_is_written_and_read_back(self, stated, mark):
        assert subject_eyes_message(stated) == mark
        assert parse_subject_eyes(mark) == stated

    @pytest.mark.parametrize(
        "text",
        [
            "SUBJECT_EYES",
            "SUBJECT_EYES known",
            "SUBJECT_EYES file:Left=right",
            "SUBJECT_EYES file:Left=right file:Right=right",
            "SUBJECT_EYES file:Right=left file:Left=right",
            "SUBJECT_EYES file:Left=right file:Right=left again",
            "EYE_USED left file:Left",
        ],
    )
    def test_a_subject_eyes_mark_the_backend_could_not_write_is_refused(self, text):
        with pytest.raises(ValueError, match="SUBJECT_EYES"):
            parse_subject_eyes(text)

    def test_an_unknown_value_is_not_written(self):
        with pytest.raises(TrackerError, match="camera_left_is"):
            subject_eyes_message("mirror")

    def test_calibrated_eye_names_the_side_of_the_file(self):
        assert calibrated_eye_message("right", "left") == "CALIBRATED_EYE right file:Left"
        assert parse_calibrated_eye("CALIBRATED_EYE right file:Left") == "left"
        assert parse_calibrated_eye("CALIBRATED_EYE left file:Left") == "left"

    def test_the_two_word_calibrated_eye_of_earlier_runs_names_the_files_side(self):
        assert parse_calibrated_eye("CALIBRATED_EYE right") == "right"
        assert parse_calibrated_eye("CALIBRATED_EYE left") == "left"

    @pytest.mark.parametrize(
        "text",
        [
            "CALIBRATED_EYE",
            "CALIBRATED_EYE average",
            "CALIBRATED_EYE right Left",
            "CALIBRATED_EYE right file:Left+Right",
            "CALIBRATED_EYE right file:Left again",
        ],
    )
    def test_a_calibrated_eye_mark_the_backend_could_not_write_is_refused(self, text):
        with pytest.raises(ValueError, match="CALIBRATED_EYE|file:"):
            parse_calibrated_eye(text)


# ----------------------------------------------------------------------
# The live backend
# ----------------------------------------------------------------------

# One eye per array position, so a read of the wrong one cannot pass: the
# device's first pair (VPixx's right) at (10, 20), its second (VPixx's left)
# at (-30, 40).
GAZE = per_eye(right=(10.0, 20.0), left=(-30.0, 40.0))
FIRST_PAIR = (SCREEN.width_px / 2 + 10.0, SCREEN.height_px / 2 - 20.0)
SECOND_PAIR = (SCREEN.width_px / 2 - 30.0, SCREEN.height_px / 2 - 40.0)


def gaze_of(tracker, fake) -> tuple[float, float]:
    fake.positions = GAZE
    sample = tracker.get_gaze()
    assert sample is not None
    return sample.gx, sample.gy


class TestACameraFacingTheSubject:
    """``camera_left_is: subject_right`` and ``eye: right``: the subject's
    right eye is VPixx's left, the device's second gaze pair and first pupil
    position."""

    CFG = {"eye": "right", "camera_left_is": FACING}

    def test_the_gaze_read_is_the_devices_left_pair(self, fake_pypixxlib):
        tracker = connected(**self.CFG)
        assert gaze_of(tracker, fake_pypixxlib) == SECOND_PAIR
        assert tracker.gaze_status() == "tracked"

    def test_losing_the_devices_left_eye_loses_the_gaze(self, fake_pypixxlib):
        tracker = connected(**self.CFG)
        fake_pypixxlib.positions = per_eye(
            right=(10.0, 20.0), left=(TRACKING_LOST_PX, TRACKING_LOST_PX)
        )
        assert tracker.get_gaze() is None

    def test_the_raw_vector_checked_is_the_devices_left(self, fake_pypixxlib):
        tracker = connected(**self.CFG)
        fake_pypixxlib.calibrated = False
        tracker._calibrated = False
        fake_pypixxlib.positions = GAZE
        fake_pypixxlib.libdpx.raw_positions = per_eye(right=(0.0, 0.0), left=(1.4, -0.4))
        tracker._reader.read_now()
        assert "the camera SEES the eye" in tracker.gaze_status()
        fake_pypixxlib.libdpx.raw_positions = per_eye(right=(1.5, -0.5), left=(0.0, 0.0))
        tracker._reader.read_now()
        assert "no eye in the camera image" in tracker.gaze_status()

    def test_a_target_is_accepted_on_the_first_pupil_position(self, fake_pypixxlib, fake_psychopy):
        # VPixx's left pupil only (the pupil arrays' first position): the
        # subject's right eye is in view, and every target is accepted.
        tracker = calibrating(fake_pypixxlib, fake_psychopy, calibration_type="HV5", **self.CFG)
        fake_pypixxlib.libdpx.pupils = per_eye(right=(0.0, 0.0), left=(3.0, 2.0))
        fake_psychopy.keys.extend([START] + ["space"] * 5)
        assert tracker.calibrate().ok is True
        assert len(fake_pypixxlib.calibration_points) == 5

    def test_a_target_is_refused_without_it(self, fake_pypixxlib, fake_psychopy, caplog):
        tracker = calibrating(fake_pypixxlib, fake_psychopy, calibration_type="HV5", **self.CFG)
        fake_pypixxlib.libdpx.pupils = per_eye(right=(3.0, 2.0), left=(0.0, 0.0))
        fake_psychopy.keys.extend([START] + ["space"] * 2)
        with caplog.at_level(logging.WARNING, logger=BACKEND_LOG):
            result = tracker.calibrate()
        assert fake_pypixxlib.calibration_points == [] and result.aborted
        assert "target 1 of 5 not accepted: no right eye in the camera image" in caplog.text

    def test_a_monocular_calibration_verifies_vpixxs_left(self, fake_pypixxlib, fake_psychopy):
        cfg = EyeTrackerConfig(backend="viewpixx", monocular=True, **self.CFG)
        assert eyes_to_verify(cfg) == 1
        tracker = calibrating(
            fake_pypixxlib, fake_psychopy, calibration_type="HV5", monocular=True, **self.CFG
        )
        assert fake_pypixxlib.eye_to_verify == 1
        fake_psychopy.keys.extend([START] + ["space"] * 5)
        result = tracker.calibrate()
        assert [eye for _, _, eye in fake_pypixxlib.calibration_points] == [1] * 5
        assert result.eye == "right (monocular: only this eye calibrated)"
        # The fit kept is the subject's right eye's, VPixx's left.
        assert result.targets
        assert all(t.right_px is not None and t.left_px is None for t in result.targets)

    def test_the_marks(self, fake_pypixxlib):
        tracker = connected(**self.CFG)
        tracker.start_trial(7, "attempt 2")
        assert messages_of(tracker) == [
            "TRIAL 7 attempt 2",
            "EYE_USED right file:Left",
            "SUBJECT_EYES file:Left=right file:Right=left",
        ]

    def test_the_monocular_marks(self, fake_pypixxlib):
        tracker = connected(monocular=True, **self.CFG)
        tracker.start_trial(7, "attempt 2")
        assert messages_of(tracker) == [
            "TRIAL 7 attempt 2",
            "EYE_USED right file:Left",
            "SUBJECT_EYES file:Left=right file:Right=left",
            "CALIBRATED_EYE right file:Left",
        ]

    def test_session_json_says_the_same(self):
        record = configured_settings(EyeTrackerConfig(backend="viewpixx", **self.CFG))
        assert record["eye"] == "right"
        assert record["camera_left_is"] == FACING
        assert record["camera_eye"] == "left"
        assert record["subject_eye"] == "right"
        assert record["eye_naming"] == "subject"
        json.dumps(record)

    def test_the_eye_line_names_the_subjects_eyes(self, fake_pypixxlib):
        tracker = connected(**self.CFG)
        # Only VPixx's left pupil: the subject's right eye.
        fake_pypixxlib.libdpx.pupils = per_eye(right=(0.0, 0.0), left=(3.0, 2.0))
        assert tracker.eye_status() == "eyes: right only"
        fake_pypixxlib.libdpx.pupils = per_eye(right=(3.0, 2.0), left=(0.0, 0.0))
        assert tracker.eye_status() == "eyes: left only"

    def test_the_monocular_eye_line_is_about_the_subjects_eye(self, fake_pypixxlib):
        tracker = connected(monocular=True, **self.CFG)
        fake_pypixxlib.libdpx.pupils = per_eye(right=(0.0, 0.0), left=(3.0, 2.0))
        assert tracker.eye_status() == "eye: right tracked (monocular)"
        fake_pypixxlib.libdpx.pupils = per_eye(right=(3.0, 2.0), left=(0.0, 0.0))
        assert tracker.eye_status().startswith("NO RIGHT EYE IN THE CAMERA IMAGE")

    def test_the_camera_circles_name_the_subjects_eyes(self, fake_pypixxlib):
        # The fake's pupil on VPixx's left is at (8, 10): the subject's right.
        tracker = connected(**self.CFG)
        fake_pypixxlib.libdpx.iris_size = 6
        assert set(tracker.camera_frame().eyes) == {
            CameraEye(
                eye="right",
                x=8.0,
                y=10.0,
                iris_px=6.0,
                reflection_x=9.0,
                reflection_y=11.0,
                pupil_semi_px=(3.0, 2.0),
            ),
            CameraEye(
                eye="left",
                x=20.0,
                y=12.0,
                iris_px=6.0,
                reflection_x=21.0,
                reflection_y=13.0,
                pupil_semi_px=(3.0, 2.0),
            ),
        }

    def test_a_monocular_rig_marks_only_the_subjects_eye(self, fake_pypixxlib):
        tracker = connected(monocular=True, **self.CFG)
        fake_pypixxlib.libdpx.iris_size = 6
        assert tracker.camera_frame().eyes == (
            CameraEye(
                eye="right",
                x=8.0,
                y=10.0,
                iris_px=6.0,
                reflection_x=9.0,
                reflection_y=11.0,
                pupil_semi_px=(3.0, 2.0),
            ),
        )

    def test_an_eye_outside_the_image_is_named_as_the_subjects(self, fake_pypixxlib, caplog):
        tracker = connected(**self.CFG)
        fake_pypixxlib.libdpx.pupil_centres = per_eye(right=(20.0, 12.0), left=(900.0, 10.0))
        with caplog.at_level(logging.WARNING, logger=BACKEND_LOG):
            eyes = tracker.camera_frame().eyes
        assert [eye.eye for eye in eyes] == ["left"]
        assert "(right eye at (900, 10), camera px)" in caplog.text

    def test_the_calibration_targets_name_the_subjects_eyes(self, fake_pypixxlib, fake_psychopy):
        tracker = calibrating(fake_pypixxlib, fake_psychopy, calibration_type="HV5", **self.CFG)
        # VPixx's right eye (the first pair) lands 10 px right of every
        # target: that is the subject's LEFT eye.
        fake_pypixxlib.libdpx.raw_at_target = lambda x, y: (
            (x + 10.0) / 100.0 + 1.0,
            y / 100.0 + 1.0,
            x / 100.0 + 1.0,
            y / 100.0 + 1.0,
        )
        fake_psychopy.keys.extend([START] + ["space"] * 5)
        result = tracker.calibrate()
        assert result.eye == "right (both eyes calibrated)"
        assert (result.eye_naming, result.camera_eye) == ("subject", "left")
        for target in result.targets:
            assert target.right_px == pytest.approx(target.target_px)
            assert target.right_error_deg == pytest.approx(0.0, abs=1e-9)
            assert target.left_px == pytest.approx(
                (target.target_px[0] + 10.0, target.target_px[1])
            )
            assert target.left_error_deg == pytest.approx(SCREEN.px2deg(10.0))

    def test_the_guide_names_the_subjects_eye(self, fake_pypixxlib, fake_psychopy, caplog):
        caplog.set_level(logging.INFO)
        tracker = calibrating(fake_pypixxlib, fake_psychopy, **self.CFG)
        fake_psychopy.keys.extend(["escape"])
        tracker.calibrate()
        body = guide_body(tracker, caplog)
        assert "RIGHT eye read by the session" in body and "CAMERA" not in body

    def test_it_is_logged_once_at_set_up_in_plain_words(self, fake_pypixxlib, caplog):
        with caplog.at_level(logging.INFO, logger=BACKEND_LOG):
            connected(**self.CFG)
        lines = [r for r in caplog.records if "camera_left_is" in r.getMessage()]
        assert len(lines) == 1 and lines[0].levelno == logging.INFO
        assert lines[0].getMessage() == (
            "TRACKPixx3 eye: right is the subject's right eye, the TRACKPixx3's Left channel "
            "(camera_left_is: subject_right)"
        )

    def test_eye_left_reads_the_devices_right_pair(self, fake_pypixxlib):
        tracker = connected(eye="left", camera_left_is=FACING)
        assert gaze_of(tracker, fake_pypixxlib) == FIRST_PAIR
        tracker.start_trial(1, "attempt 1")
        assert messages_of(tracker)[1] == "EYE_USED left file:Right"

    def test_average_is_both_eyes_either_way(self, fake_pypixxlib):
        tracker = connected(eye="average", camera_left_is=FACING)
        tracker.start_trial(1, "attempt 1")
        assert messages_of(tracker)[1:] == [
            "EYE_USED average file:Left+Right",
            "SUBJECT_EYES file:Left=right file:Right=left",
        ]


class TestAMirrorImage:
    """``camera_left_is: subject_left``: everything coincides with VPixx's
    names, and is said to be the subject's."""

    CFG = {"eye": "right", "camera_left_is": MIRROR}

    def test_the_gaze_read_is_the_devices_right_pair(self, fake_pypixxlib):
        assert gaze_of(connected(**self.CFG), fake_pypixxlib) == FIRST_PAIR

    def test_the_marks(self, fake_pypixxlib):
        tracker = connected(monocular=True, **self.CFG)
        tracker.start_trial(7, "attempt 2")
        assert messages_of(tracker) == [
            "TRIAL 7 attempt 2",
            "EYE_USED right file:Right",
            "SUBJECT_EYES file:Left=left file:Right=right",
            "CALIBRATED_EYE right file:Right",
        ]

    def test_the_mask_the_eye_line_and_the_circles(self, fake_pypixxlib):
        tracker = connected(monocular=True, **self.CFG)
        assert fake_pypixxlib.eye_to_verify == 2
        fake_pypixxlib.libdpx.iris_size = 6
        assert tracker.eye_status() == "eye: right tracked (monocular)"
        assert tracker.camera_frame().eyes == (
            CameraEye(
                eye="right",
                x=20.0,
                y=12.0,
                iris_px=6.0,
                reflection_x=21.0,
                reflection_y=13.0,
                pupil_semi_px=(3.0, 2.0),
            ),
        )

    def test_the_binocular_eye_line_has_no_camera_in_it(self, fake_pypixxlib):
        tracker = connected(**self.CFG)
        fake_pypixxlib.libdpx.pupils = per_eye(right=(3.0, 2.0), left=(0.0, 0.0))
        assert tracker.eye_status() == "eyes: right only"

    def test_session_json(self):
        record = configured_settings(EyeTrackerConfig(backend="viewpixx", **self.CFG))
        assert (record["camera_eye"], record["subject_eye"], record["eye_naming"]) == (
            "right",
            "right",
            "subject",
        )

    def test_the_calibration_result(self, fake_pypixxlib, fake_psychopy):
        tracker = calibrating(fake_pypixxlib, fake_psychopy, calibration_type="HV5", **self.CFG)
        fake_psychopy.keys.extend([START] + ["space"] * 5)
        result = tracker.calibrate()
        assert result.eye == "right (both eyes calibrated)"
        assert (result.eye_naming, result.camera_eye) == ("subject", "right")


class TestARigThatDoesNotSay:
    """Unset: the channel read, the mask, target acceptance and EYE_USED are
    what they were; SUBJECT_EYES unknown and a warning are added, and every
    text says the names are the camera's."""

    def test_the_channel_read_is_vpixxs_own(self, fake_pypixxlib):
        assert gaze_of(connected(eye="right"), fake_pypixxlib) == FIRST_PAIR
        assert gaze_of(connected(eye="left"), fake_pypixxlib) == SECOND_PAIR

    def test_the_marks_are_the_same_plus_subject_eyes_unknown(self, fake_pypixxlib):
        tracker = connected(eye="right")
        tracker.start_trial(7, "attempt 2")
        assert messages_of(tracker) == [
            "TRIAL 7 attempt 2",
            "EYE_USED right file:Right",
            "SUBJECT_EYES unknown",
        ]

    def test_the_mask_is_vpixxs_own(self, fake_pypixxlib):
        connected(monocular=True, eye="right")
        assert fake_pypixxlib.eye_to_verify == 2
        connected(monocular=True, eye="left")
        assert fake_pypixxlib.eye_to_verify == 1

    def test_a_target_is_accepted_on_vpixxs_own_eye(self, fake_pypixxlib, fake_psychopy):
        tracker = calibrating(fake_pypixxlib, fake_psychopy, calibration_type="HV5", eye="right")
        fake_pypixxlib.libdpx.pupils = per_eye(right=(0.0, 0.0), left=(3.0, 2.0))
        fake_psychopy.keys.extend([START] + ["space"] * 2)
        assert tracker.calibrate().aborted and fake_pypixxlib.calibration_points == []

    def test_it_warns_before_trial_1_and_does_not_refuse(self, fake_pypixxlib, caplog):
        with caplog.at_level(logging.INFO, logger=BACKEND_LOG):
            tracker = connected(eye="right")
        warnings = [r for r in caplog.records if "camera_left_is" in r.getMessage()]
        assert len(warnings) == 1 and warnings[0].levelno == logging.WARNING
        text = warnings[0].getMessage()
        assert "sides of the TRACKPixx3's camera image" in text
        assert "not known which is the subject's left eye" in text
        assert "Run the cover test" in text and "set eyetracker.camera_left_is" in text
        assert tracker.is_recording() is False  # set up, not refused

    def test_the_record_says_the_names_are_the_cameras(self, fake_pypixxlib, fake_psychopy):
        record = configured_settings(EyeTrackerConfig(backend="viewpixx", eye="right"))
        assert record["camera_left_is"] is None and record["subject_eye"] is None
        assert (record["camera_eye"], record["eye_naming"]) == ("right", "camera")
        tracker = calibrating(fake_pypixxlib, fake_psychopy, calibration_type="HV5", eye="right")
        fake_psychopy.keys.extend([START] + ["space"] * 5)
        result = tracker.calibrate()
        assert result.eye == "camera's right (both eyes calibrated)"
        assert (result.eye_naming, result.camera_eye) == ("camera", "right")

    def test_the_circles_keep_the_cameras_names(self, fake_pypixxlib):
        tracker = connected()
        fake_pypixxlib.libdpx.iris_size = 6
        assert tracker.camera_frame().eyes == (
            CameraEye(
                eye="left",
                x=8.0,
                y=10.0,
                iris_px=6.0,
                reflection_x=9.0,
                reflection_y=11.0,
                pupil_semi_px=(3.0, 2.0),
            ),
            CameraEye(
                eye="right",
                x=20.0,
                y=12.0,
                iris_px=6.0,
                reflection_x=21.0,
                reflection_y=13.0,
                pupil_semi_px=(3.0, 2.0),
            ),
        )

    def test_the_average_of_both_eyes_is_known_without_it(self):
        record = configured_settings(EyeTrackerConfig(backend="viewpixx", eye="average"))
        assert record["subject_eye"] == "average" and record["eye_naming"] == "camera"

    def test_other_backends_records_have_no_such_keys(self):
        record = configured_settings(EyeTrackerConfig(backend="eyelink"))
        assert not {"camera_left_is", "camera_eye", "subject_eye", "eye_naming"} & set(record)


# ----------------------------------------------------------------------
# What the session shows and records
# ----------------------------------------------------------------------


def fitted_result(naming: str | None, camera_eye: str | None) -> CalibrationResult:
    centre = CalibrationTarget((0.0, 0.0), (0.0, 0.0), (30.0, 0.0), 0.0, SCREEN.px2deg(30.0))
    return dataclasses.replace(
        monitor_result(True), targets=(centre,), eye_naming=naming, camera_eye=camera_eye
    )


class TestTheCalibrationPlotAndEvent:
    def calibrated(self, session, naming, camera_eye):
        s = session(validate_after_calibration=False)
        s.tracker.calibration = fitted_result(naming, camera_eye)
        s.monitor.calibrate()
        return s

    def test_the_plot_names_the_subjects_eyes(self, session):
        data = self.calibrated(session, "subject", "left").panel("Calibration")["data"]
        assert [series["name"] for series in data["series"]] == ["left eye", "right eye"]
        assert [stat["label"] for stat in data["stats"][1:]] == [
            "left mean",
            "left worst",
            "right mean",
            "right worst",
        ]

    def test_the_plot_says_when_they_are_the_cameras(self, session):
        data = self.calibrated(session, "camera", "left").panel("Calibration")["data"]
        assert [series["name"] for series in data["series"]] == [
            "camera's left eye",
            "camera's right eye",
        ]
        assert [series["slot"] for series in data["series"]] == [1, 2]
        assert data["stats"][1]["label"] == "camera's left mean"

    @pytest.mark.parametrize(("naming", "camera_eye"), [("subject", "left"), ("camera", "right")])
    def test_the_event_says_which_naming_and_the_camera_eye(self, session, naming, camera_eye):
        s = self.calibrated(session, naming, camera_eye)
        ((_name, payload),) = [event for event in s.events if event[0] == "CALIBRATION"]
        assert (payload["eye_naming"], payload["camera_eye"]) == (naming, camera_eye)

    def test_a_tracker_with_no_such_distinction_has_the_event_it_always_had(self, session):
        s = self.calibrated(session, None, None)
        ((_name, payload),) = [event for event in s.events if event[0] == "CALIBRATION"]
        assert "eye_naming" not in payload and "camera_eye" not in payload
        data = s.panel("Calibration")["data"]
        assert [series["name"] for series in data["series"]] == ["left eye", "right eye"]


class TestTheCameraPanelNote:
    def panel(self, session, **cfg):
        s = session(CameraTracker)
        s.monitor._cfg = EyeTrackerConfig(backend="viewpixx", **cfg)
        s.tracker.found = (CameraEye(eye="right", x=3.0, y=1.0, iris_px=2.0),)
        return s.panel("Camera", camera=True)["data"]

    def test_an_unset_rig_says_the_letters_are_the_cameras(self, session):
        data = self.panel(session)
        assert data["eye_names_note"] == CAMERA_NAMES_NOTE
        assert "sides of the camera image" in CAMERA_NAMES_NOTE
        assert "set eyetracker.camera_left_is" in CAMERA_NAMES_NOTE
        assert data["eyes"][0]["eye"] == "right"  # drawn as it always was

    @pytest.mark.parametrize("value", [FACING, MIRROR])
    def test_a_rig_that_says_has_no_note(self, session, value):
        assert "eye_names_note" not in self.panel(session, camera_left_is=value)

    def test_another_tracker_has_no_note(self, session):
        s = session(CameraTracker)
        s.tracker.found = (CameraEye(eye="right", x=3.0, y=1.0, iris_px=2.0),)
        assert "eye_names_note" not in s.panel("Camera", camera=True)["data"]


class TestCheckRig:
    def rig(self, tmp_path, **tracker) -> RigConfig:
        return RigConfig(
            monitor=MONITOR,
            display=DisplayConfig(backend="simulated"),
            devices=DevicesConfig(eyetracker=EyeTrackerConfig(**tracker)),
            data_root=tmp_path / "data",
        )

    def line(self, tmp_path, **tracker):
        found = checks._check_eye_naming(self.rig(tmp_path, **tracker))
        return found[0] if found else None

    def test_an_unset_rig_gets_a_line_that_is_not_a_failure(self, tmp_path):
        line = self.line(tmp_path, backend="viewpixx", eye="right")
        assert line.name == "eyetracker eyes" and line.ok is True
        assert line.detail == f"NOT KNOWN: {unknown_eyes_notice()}"
        assert line.evidence == {
            "camera_left_is": None,
            "camera_eye": "right",
            "eye_naming": "camera",
        }

    def test_a_set_rig_says_which_channel_its_eye_is(self, tmp_path):
        line = self.line(tmp_path, backend="viewpixx", eye="right", camera_left_is=FACING)
        assert line.ok is True and line.detail == set_eyes_line("right", FACING)
        assert line.evidence["camera_eye"] == "left"

    def test_another_tracker_gets_no_such_line(self, tmp_path):
        assert self.line(tmp_path, backend="mouse_sim") is None

    def test_the_line_is_in_check_rig(self, tmp_path, monkeypatch):
        class Silent:
            def connect(self) -> None: ...
            def configure(self, screen, clock, /) -> None: ...
            def shutdown(self, destination, /) -> None: ...

        monkeypatch.setattr(checks, "make_tracker", lambda *args, **_: Silent())
        names = [r.name for r in check_rig(self.rig(tmp_path, backend="viewpixx"))]
        assert names.index("eyetracker eyes") == names.index("eyetracker") + 1


# ----------------------------------------------------------------------
# Reusing a calibration
# ----------------------------------------------------------------------

REUSE_MONITOR = MonitorConfig(
    width_px=1920, height_px=1080, width_cm=52.0, distance_cm=57.0, refresh_rate_hz=60.0
)


class Holding:
    def calibration_state(self) -> bool:
        return True


def kept(cfg: EyeTrackerConfig, **changes) -> dict:
    result = CalibrationResult(
        ok=True,
        layout="HV5",
        n_targets=5,
        eye="right (both eyes calibrated)",
        advance="manual",
        t=1.0,
        targets=(CalibrationTarget((0.0, 0.0), (1.0, 1.0), (2.0, 0.0), 0.2, 0.3),),
        eye_naming=eye_naming.eye_naming(cfg.camera_left_is),
        camera_eye=camera_eye_of(cfg.eye, cfg.camera_left_is),
    )
    entry = ledger_entry(result, cfg, REUSE_MONITOR, subject="s01", session=1, run_dir="old")
    return {**entry, **changes}


def offered(tmp_path, record: dict, cfg: EyeTrackerConfig):
    ledger = CalibrationLedger(tmp_path / "rig.jsonl")
    ledger.append(record)
    return previous_calibration(Holding(), cfg, REUSE_MONITOR, ledger, "s01")


class TestCalibrationReuse:
    UNSET = EyeTrackerConfig(backend="viewpixx", eye="right")
    FACING_RIGHT = EyeTrackerConfig(backend="viewpixx", eye="right", camera_left_is=FACING)
    FACING_LEFT = EyeTrackerConfig(backend="viewpixx", eye="left", camera_left_is=FACING)

    def test_the_ledger_record_carries_the_camera_eye_and_the_naming(self):
        record = kept(self.FACING_RIGHT)
        assert (record["eye_setting"], record["camera_eye"], record["eye_naming"]) == (
            "right",
            "left",
            "subject",
        )
        assert kept(self.UNSET)["eye_naming"] == "camera"
        assert measurement_of(self.FACING_RIGHT)["camera_eye"] == "left"

    def test_the_same_rig_file_is_offered(self, tmp_path):
        assert offered(tmp_path, kept(self.FACING_RIGHT), self.FACING_RIGHT).reusable is True

    def test_a_change_of_camera_eye_is_not_offered(self, tmp_path):
        # Kept before the rig file said camera_left_is: `eye: right` was
        # VPixx's right. Now the same `eye` names VPixx's left.
        previous = offered(tmp_path, kept(self.UNSET), self.FACING_RIGHT)
        assert previous.reusable is False
        assert "camera_eye" in previous.reason and "eye_setting" not in previous.reason

    def test_a_record_from_before_the_camera_eye_was_kept_is_compared_by_its_eye(self, tmp_path):
        old = kept(self.UNSET)
        del old["camera_eye"], old["eye_naming"]
        # The same channel, still not stated: offered as it was.
        assert offered(tmp_path, old, self.UNSET).reusable is True
        # The rig now says the camera faces the subject: the other channel.
        previous = offered(tmp_path, old, self.FACING_RIGHT)
        assert previous.reusable is False and "camera_eye" in previous.reason

    def test_the_same_channel_under_another_name_is_still_another_eye_setting(self, tmp_path):
        # VPixx's right both times, but the rig's `eye` word changed with it.
        previous = offered(tmp_path, kept(self.UNSET), self.FACING_LEFT)
        assert previous.reusable is False and "eye_setting" in previous.reason


# ----------------------------------------------------------------------
# The offline readers
# ----------------------------------------------------------------------

READER_LOG = "alhazen.analysis.io.viewpixx"
SAYS_FACING = "SUBJECT_EYES file:Left=right file:Right=left"
SAYS_MIRROR = "SUBJECT_EYES file:Left=left file:Right=right"
SAYS_UNKNOWN = "SUBJECT_EYES unknown"


def run_with(run_dir: Path, eye_mark: str, *marks: str) -> Path:
    """The two-sided run on the device's real header (its Left columns at
    LEFT_COLUMNS_DEG, its Right at RIGHT_COLUMNS_DEG), with ``marks`` written
    after its EYE_USED mark, as the backend writes them."""
    run = write_two_sided_run(run_dir, eye_mark)
    path = next(run.glob("*_gaze-messages.csv"))
    table = pd.read_csv(path)
    at = int(table.index[table["message"] == eye_mark][0])
    extra = pd.DataFrame([{**table.loc[at].to_dict(), "message": mark} for mark in marks])
    pd.concat([table.iloc[: at + 1], extra, table.iloc[at + 1 :]]).to_csv(path, index=False)
    return run


def real_run(run_dir: Path, *marks: str) -> Path:
    """The recording a device wrote (tests/fixtures/trackpixx3), with ``marks``
    added after each of its EYE_USED marks."""
    for path in FIXTURES.glob("*.csv"):
        shutil.copy(path, run_dir / path.name)
    write_snapshot(run_dir)
    path = next(run_dir.glob("*_gaze-messages.csv"))
    rows = []
    for row in pd.read_csv(path).to_dict("records"):
        rows.append(row)
        if str(row["message"]).startswith("EYE_USED"):
            rows.extend({**row, "message": mark} for mark in marks)
    pd.DataFrame(rows).to_csv(path, index=False)
    return run_dir


def x_medians(recording: BinocularRecording) -> tuple[float, float]:
    samples = recording.samples
    return (
        pytest.approx(samples["left_x_dva"].median()),
        pytest.approx(samples["right_x_dva"].median()),
    )


class TestReadRun:
    def test_the_file_word_still_decides_the_columns(self, tmp_path):
        recording = read_run(run_with(tmp_path, "EYE_USED right file:Left", SAYS_FACING))
        assert recording.eye == "left"
        assert_read_side(recording, "left")
        assert recording.subject_eye == "right"

    def test_a_mirror_image_run(self, tmp_path):
        recording = read_run(run_with(tmp_path, "EYE_USED right file:Right", SAYS_MIRROR))
        assert (recording.eye, recording.subject_eye) == ("right", "right")

    @pytest.mark.parametrize("marks", [(), (SAYS_UNKNOWN,)])
    def test_a_run_that_does_not_say_has_no_subject_eye(self, tmp_path, marks):
        recording = read_run(run_with(tmp_path, "EYE_USED right file:Right", *marks))
        assert recording.eye == "right" and recording.subject_eye is None
        assert_read_side(recording, "right")

    def test_an_explicit_eye_still_names_the_files_side(self, tmp_path):
        run = run_with(tmp_path, "EYE_USED right file:Left", SAYS_FACING)
        recording = read_run(run, eye="right")
        assert_read_side(recording, "right")
        assert (recording.eye, recording.subject_eye) == ("right", "left")

    def test_an_eye_used_without_file_reads_as_it_does_now(self, tmp_path, caplog):
        # Before 2.2.1: `left` tracked the file's Right columns.
        with caplog.at_level(logging.INFO, logger=READER_LOG):
            recording = read_run(run_with(tmp_path, "EYE_USED left"))
        assert recording.eye == "right" and recording.subject_eye is None
        assert_read_side(recording, "right")
        assert "has no 'file:' word" in caplog.text

    def test_the_real_recording_reads_as_it_does_now(self, tmp_path):
        recording = read_run(real_run(tmp_path))
        assert recording.eye == "right" and recording.subject_eye is None
        assert len(recording.samples) == 40

    def test_the_real_recording_with_the_mark_says_the_subjects_eye(self, tmp_path):
        recording = read_run(real_run(tmp_path, SAYS_FACING))
        assert (recording.eye, recording.subject_eye) == ("right", "left")

    def test_marks_that_change_leave_the_subject_eye_unknown(self, tmp_path, caplog):
        run = run_with(tmp_path, "EYE_USED right file:Left", SAYS_FACING, SAYS_MIRROR)
        with caplog.at_level(logging.WARNING, logger=READER_LOG):
            recording = read_run(run)
        assert recording.eye == "left" and recording.subject_eye is None
        assert "SUBJECT_EYES marks change within the run" in caplog.text

    def test_a_mark_the_backend_could_not_write_is_refused(self, tmp_path):
        run = run_with(tmp_path, "EYE_USED right file:Left", "SUBJECT_EYES file:Left=up")
        with pytest.raises(DataError, match="SUBJECT_EYES"):
            read_run(run)


class TestReadRunBinocular:
    LEFT_X, RIGHT_X = LEFT_COLUMNS_DEG[0], RIGHT_COLUMNS_DEG[0]

    def test_a_facing_camera_run_names_the_subjects_eyes(self, tmp_path, caplog):
        run = run_with(tmp_path, "EYE_USED right file:Left", SAYS_FACING)
        with caplog.at_level(logging.WARNING, logger=READER_LOG):
            recording = read_run_binocular(run)
        # The subject's left eye is the file's Right columns.
        assert x_medians(recording) == (self.RIGHT_X, self.LEFT_X)
        assert (recording.eye_naming, recording.naming_source) == ("subject", "run")
        assert recording.camera_left_is == FACING
        assert recording.file_sides == {"left": "right", "right": "left"}
        assert recording.file_side("left") == "right"
        assert file_columns(recording.file_side("left"))["saccade"] == "Right Eye Saccade"
        assert caplog.text == ""

    def test_each_eye_keeps_its_own_blinks_and_pupil(self, tmp_path):
        from test_analysis_viewpixx import LEFT_BLINK_ROWS, LEFT_PUPIL, RIGHT_PUPIL

        samples = read_run_binocular(
            run_with(tmp_path, "EYE_USED right file:Left", SAYS_FACING)
        ).samples
        # The subject's right eye is the file's Left side, blinks and all.
        lost = (~samples["right_tracked"]).to_numpy().nonzero()[0].tolist()
        assert lost == [*LEFT_BLINK_ROWS]
        assert samples["right_pupil"].median() == pytest.approx(LEFT_PUPIL)
        assert samples["left_pupil"].median() == pytest.approx(RIGHT_PUPIL)

    def test_vergence_has_the_anatomical_sign(self, tmp_path):
        """The file's Left column is one degree to the left of its Right one.
        Read by the file's names that is divergence; on a rig whose camera
        faces the subject the eyes are the other way round, and it is the
        subject's eyes converging by one degree."""
        from test_analysis_viewpixx import PX_PER_DEG, RunBuilder

        def run(directory: Path, *marks: str) -> Path:
            directory.mkdir()
            builder = RunBuilder(directory)
            builder.trial_of(gaze_px=(0.0, 0.0), eye_offset_px={"left": 0.0, "right": PX_PER_DEG})
            written = builder.write()
            path = next(written.glob("*_gaze-messages.csv"))
            table = pd.read_csv(path)
            extra = pd.DataFrame([{**table.loc[1].to_dict(), "message": m} for m in marks])
            pd.concat([table.iloc[:2], extra, table.iloc[2:]]).to_csv(path, index=False)
            return written

        def vergence(recording: BinocularRecording) -> float:
            samples = recording.samples
            return float((samples["left_x_dva"] - samples["right_x_dva"]).median())

        assert vergence(read_run_binocular(run(tmp_path / "a", SAYS_FACING))) == pytest.approx(1.0)
        assert vergence(read_run_binocular(run(tmp_path / "b", SAYS_MIRROR))) == pytest.approx(-1.0)
        assert vergence(read_run_binocular(run(tmp_path / "c"))) == pytest.approx(-1.0)
        stated = read_run_binocular(run(tmp_path / "d"), camera_left_is=FACING)
        assert vergence(stated) == pytest.approx(1.0)

    def test_a_mirror_image_run_coincides_with_the_file(self, tmp_path):
        recording = read_run_binocular(run_with(tmp_path, "EYE_USED right file:Right", SAYS_MIRROR))
        assert x_medians(recording) == (self.LEFT_X, self.RIGHT_X)
        assert (recording.eye_naming, recording.naming_source) == ("subject", "run")
        assert recording.file_sides == {"left": "left", "right": "right"}

    @pytest.mark.parametrize("marks", [(), (SAYS_UNKNOWN,)])
    def test_a_run_that_does_not_say_keeps_the_files_names_and_warns_once(
        self, tmp_path, caplog, marks
    ):
        run = run_with(tmp_path, "EYE_USED right file:Right", *marks)
        with caplog.at_level(logging.WARNING, logger=READER_LOG):
            recording = read_run_binocular(run)
        assert x_medians(recording) == (self.LEFT_X, self.RIGHT_X)
        assert (recording.eye_naming, recording.naming_source) == ("camera", None)
        assert recording.camera_left_is is None
        assert recording.file_sides == {"left": "left", "right": "right"}
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1
        assert "the sign of left minus right (vergence) is not known" in warnings[0].getMessage()

    @pytest.mark.parametrize("marks", [(), (SAYS_UNKNOWN,)])
    def test_the_argument_states_it_for_such_a_run(self, tmp_path, caplog, marks):
        run = run_with(tmp_path, "EYE_USED right file:Right", *marks)
        with caplog.at_level(logging.WARNING, logger=READER_LOG):
            recording = read_run_binocular(run, camera_left_is=FACING)
        assert x_medians(recording) == (self.RIGHT_X, self.LEFT_X)
        assert (recording.eye_naming, recording.naming_source) == ("subject", "caller")
        assert recording.camera_left_is == FACING
        assert caplog.text == ""
        mirror = read_run_binocular(run, camera_left_is=MIRROR)
        assert x_medians(mirror) == (self.LEFT_X, self.RIGHT_X)
        assert (mirror.eye_naming, mirror.naming_source) == ("subject", "caller")

    def test_an_argument_that_agrees_with_the_run_is_the_runs_word(self, tmp_path):
        run = run_with(tmp_path, "EYE_USED right file:Left", SAYS_FACING)
        assert read_run_binocular(run, camera_left_is=FACING).naming_source == "run"

    def test_an_argument_that_conflicts_with_the_run_is_refused(self, tmp_path):
        run = run_with(tmp_path, "EYE_USED right file:Left", SAYS_FACING)
        with pytest.raises(DataError, match="SUBJECT_EYES marks say camera_left_is subject_right"):
            read_run_binocular(run, camera_left_is=MIRROR)

    @pytest.mark.parametrize(
        "marks",
        [(SAYS_FACING, SAYS_MIRROR), (SAYS_FACING, SAYS_UNKNOWN), (SAYS_UNKNOWN, SAYS_MIRROR)],
    )
    def test_marks_that_change_within_a_run_are_refused(self, tmp_path, marks):
        run = run_with(tmp_path, "EYE_USED right file:Left", *marks)
        with pytest.raises(DataError, match="changed within the run"):
            read_run_binocular(run)
        with pytest.raises(DataError, match="changed within the run"):
            read_run_binocular(run, camera_left_is=FACING)

    def test_the_argument_is_keyword_only_and_checked(self, tmp_path):
        run = run_with(tmp_path, "EYE_USED right file:Right")
        with pytest.raises(TypeError):
            read_run_binocular(run, None, None, "centered_y_up", True, FACING)
        with pytest.raises(DataError, match="camera_left_is must be"):
            read_run_binocular(run, camera_left_is="left")

    def test_the_real_recording(self, tmp_path, caplog):
        with caplog.at_level(logging.WARNING, logger=READER_LOG):
            unsaid = read_run_binocular(real_run(tmp_path))
        assert (unsaid.eye_naming, unsaid.naming_source) == ("camera", None)
        assert "not known" in caplog.text
        stated = read_run_binocular(tmp_path, camera_left_is=FACING)
        assert (stated.eye_naming, stated.naming_source) == ("subject", "caller")
        assert stated.file_sides == {"left": "right", "right": "left"}

    def test_the_real_recording_with_each_form_of_the_mark(self, tmp_path):
        for name, mark, sides in (
            ("facing", SAYS_FACING, {"left": "right", "right": "left"}),
            ("mirror", SAYS_MIRROR, {"left": "left", "right": "right"}),
        ):
            (tmp_path / name).mkdir()
            recording = read_run_binocular(real_run(tmp_path / name, mark))
            assert (recording.eye_naming, recording.naming_source) == ("subject", "run")
            assert recording.file_sides == sides
            assert len(recording.samples) == 40

    def test_a_recording_built_by_hand_keeps_the_files_names(self):
        fields = {f.name: f for f in dataclasses.fields(BinocularRecording)}
        assert fields["eye_naming"].default == "camera"
        assert fields["naming_source"].default is None
        assert fields["file_sides"].default_factory() == {"left": "left", "right": "right"}


class TestMonocularRunsThroughTheFileSide:
    def facing(self, tmp_path) -> Path:
        # The subject's right eye, VPixx's left: the file's Left columns.
        return run_with(
            tmp_path, "EYE_USED right file:Left", SAYS_FACING, "CALIBRATED_EYE right file:Left"
        )

    def test_the_calibrated_side_reads(self, tmp_path):
        recording = read_run(self.facing(tmp_path))
        assert (recording.eye, recording.subject_eye) == ("left", "right")
        assert_read_side(recording, "left")

    @pytest.mark.parametrize("eye", ["right", "average"])
    def test_the_uncalibrated_side_is_refused(self, tmp_path, eye):
        # eye= names the file's side: its Right columns were never calibrated,
        # though the mark's eye word is "right".
        with pytest.raises(DataError, match="MONOCULAR.*file's Left columns"):
            read_run(self.facing(tmp_path), eye=eye)

    def test_there_is_no_binocular_recording(self, tmp_path):
        with pytest.raises(DataError, match="no binocular recording"):
            read_run_binocular(self.facing(tmp_path))
        with pytest.raises(DataError, match=r"read_run\(\.\.\., eye='left'\)"):
            read_run_binocular(self.facing(tmp_path), camera_left_is=FACING)

    def test_the_two_word_mark_of_earlier_runs_names_the_files_side(self, tmp_path):
        run = run_with(tmp_path, "EYE_USED right file:Right", "CALIBRATED_EYE right")
        assert read_run(run).eye == "right"
        with pytest.raises(DataError, match="MONOCULAR.*file's Right columns"):
            read_run(run, eye="left")
        with pytest.raises(DataError, match="no binocular recording"):
            read_run_binocular(run)

    def test_marks_naming_two_sides_are_refused(self, tmp_path):
        run = run_with(
            tmp_path,
            "EYE_USED right file:Left",
            "CALIBRATED_EYE right file:Left",
            "CALIBRATED_EYE right file:Right",
        )
        with pytest.raises(DataError, match="changed mid-session"):
            read_run(run)
