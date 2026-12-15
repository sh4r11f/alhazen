"""An EyeLink calibration opens on the camera image by default
(eyetracker.calibration_opens_camera): ENTER from the
setup menu, no target drawn, and Resume starts the walk with C."""

from alhazen.config.models import EyeTrackerConfig
from alhazen.devices.eyetracker.eyelink_drive import (
    CAMERA,
    ENTERING,
    RESUME,
    CalibrationDrive,
    TrackerSays,
)


class Clock:
    t = 0.0

    def now(self):
        return self.t


def test_the_defaults_open_the_camera_and_wait_for_validate():
    cfg = EyeTrackerConfig(backend="eyelink")
    assert cfg.calibration_opens_camera is True
    assert cfg.validation_on_command is True


def test_camera_first_opens_the_image_then_resume_starts_the_targets():
    drive = CalibrationDrive(9, "manual", Clock(), camera_first=True)
    assert drive.step(TrackerSays(calibrating=False, mode=3), []) == ["return"]
    assert drive.state == CAMERA and drive.positions == []
    assert drive.step(TrackerSays(calibrating=False), []) == []
    assert drive.step(TrackerSays(calibrating=False), [RESUME]) == ["c"]
    assert drive.state == ENTERING


def test_without_it_the_first_key_is_c_as_before():
    drive = CalibrationDrive(9, "manual", Clock())
    assert drive.step(TrackerSays(calibrating=False), []) == ["c"]
    assert drive.state == ENTERING


def test_camera_waits_for_menu_and_retries_only_there():
    clock = Clock()
    drive = CalibrationDrive(9, "auto", clock, camera_first=True)

    def poll(mode):
        return drive.step(TrackerSays(False, mode=mode), [])

    assert poll(1) == [] and poll(None) == []
    assert poll(3) == ["return"]
    assert poll(3) == []
    clock.t = 0.5
    assert poll(3) == ["return"]
    clock.t = 1.2
    assert poll(2) == []
    assert poll(3) == []
    assert drive.step(TrackerSays(False, mode=2), [RESUME]) == ["c"]


def test_camera_already_open_does_not_toggle():
    drive = CalibrationDrive(9, "auto", Clock(), camera_first=True)
    assert drive.step(TrackerSays(False, mode=2), []) == []
    assert drive.state == CAMERA
