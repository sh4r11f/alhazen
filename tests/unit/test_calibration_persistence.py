"""A failed calibration save must not destroy the last measured values."""

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from alhazen.config.gamma import gamma_path, write_gamma
from alhazen.config.reward_calibration import record_reward_calibration, reward_calibration_path


@pytest.fixture(params=["gamma", "reward"])
def calibration(request, tmp_path):
    rig = tmp_path / "rig-test.yaml"
    if request.param == "gamma":
        return gamma_path(rig), lambda value: write_gamma(rig, {"gamma": value})
    return reward_calibration_path(rig), lambda value: record_reward_calibration(
        rig, {"pulse_ms": 100, "ul_per_pulse": value, "line": "Dev1/ao0", "voltage": 5.0}
    )


@pytest.mark.parametrize("already_measured", [False, True])
def test_an_interrupted_save_preserves_the_last_calibration(
    calibration, already_measured, monkeypatch
):
    path, save = calibration
    if already_measured:
        save(2.2)
    before = path.read_bytes() if already_measured else None
    original_open = Path.open

    @contextmanager
    def disk_full(target, mode="r", *args, **kwargs):
        with original_open(target, mode, *args, **kwargs) as stream:
            if "w" in mode and target.parent == path.parent:

                def partial_write(text):
                    stream.write(text[:16])
                    stream.flush()
                    raise OSError(28, "No space left on device")

                yield SimpleNamespace(write=partial_write)
            else:
                yield stream

    monkeypatch.setattr(Path, "open", disk_full)
    with pytest.raises(OSError, match="No space left"):
        save(2.4)
    assert path.read_bytes() == before if already_measured else not path.exists()
    assert sorted(path.parent.iterdir()) == ([path] if already_measured else [])
