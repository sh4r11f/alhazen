"""Named calibration targets shared by the Workspace and the run command."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from pydantic import Field, StringConstraints

from alhazen.config.loader import load_model
from alhazen.config.models import CalibrationTargetConfig, Model
from alhazen.errors import ConfigError

PRESET_FILE = Path("configs/calibration.yaml")
BUILTIN_FILE = Path(__file__).with_name("calibration.yaml")
PresetName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]*$")]


class CalibrationPreset(Model):
    label: str = Field(min_length=1, max_length=100)
    target: CalibrationTargetConfig


class CalibrationPresets(Model):
    presets: dict[PresetName, CalibrationPreset]


def preset_file(root: Path) -> Path:
    custom = root / PRESET_FILE
    return custom if custom.exists() or custom.is_symlink() else BUILTIN_FILE


def load_presets(root: Path) -> CalibrationPresets:
    return load_model(preset_file(root), CalibrationPresets)


def load_preset(root: Path, name: str) -> CalibrationTargetConfig:
    path = preset_file(root)
    presets = load_model(path, CalibrationPresets).presets
    try:
        return presets[name].target
    except KeyError:
        offered = ", ".join(presets) or "none"
        raise ConfigError(
            f"unknown calibration preset {name!r} in {path}; available: {offered}"
        ) from None
