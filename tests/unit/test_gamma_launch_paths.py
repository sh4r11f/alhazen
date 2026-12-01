"""The rig's measured gamma on every launch path, and what is recorded of it.

A gamma file used to be applied only when the session was built from a rig
*path*: a launch that had already loaded the rig (the command line, and so
the dashboard) ran uncorrected with the file sitting beside the config.
Measure mode opened its window through whatever ramp the monitor carried, so
a re-measurement through a correction fitted an exponent near 1.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pytest
import yaml
from tests.unit.test_measure_jobs import MONITOR, Operator, builtin_job
from tests.unit.test_measure_jobs import run as run_measure
from tests.unit.test_rig_measurements import CONFIG, report, write_report

from alhazen.cli.rig_measurements import RigMeasurementStore
from alhazen.config import gamma as gamma_mod
from alhazen.config.gamma import fit_gamma, load_gamma, read_measurements, write_gamma
from alhazen.config.loader import load_rig
from alhazen.config.models import ConfigError, DisplayConfig
from alhazen.modes import measure_builtin as builtin
from alhazen.modes.measure_jobs import FAILED, MEASURED, PASSED, Devices


def rig_file(tmp_path: Path) -> Path:
    path = tmp_path / "rig-sim.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "monitor": MONITOR.model_dump(),
                "display": {"backend": "simulated"},
                "data_root": str(tmp_path / "data"),
            }
        )
    )
    return path


def build(rig, **kwargs):
    from alhazen.core.events import EventSchema
    from alhazen.paradigms.base import Condition, SimpleSequence
    from alhazen.session.builder import build_session
    from alhazen.task.plan import TrialPlan
    from support import COMPLETED, RunForFrames

    return build_session(
        rig=rig,
        subject="s01",
        session=1,
        run=1,
        task_name="gamma-demo",
        task_params=DisplayConfig(backend="simulated"),
        event_schema=EventSchema(()),
        build_trial=lambda setup: TrialPlan(phases=[RunForFrames(0, COMPLETED)]),
        make_source=lambda params, rng: SimpleSequence([Condition({})], n_repeats=1, rng=rng),
        simulated_frame_period_s=0.0,
        date_yyyymmdd="20260826",
        experiment_version="0.1.0",
        **kwargs,
    )


def session_json(runner, tmp_path) -> dict:
    runner.run()
    found = list((tmp_path / "data").rglob("session.json"))
    assert len(found) == 1
    return json.loads(found[0].read_text(encoding="utf-8"))


class TestEveryLaunchPath:
    def test_a_rig_loaded_before_the_builder_still_gets_its_gamma(self, tmp_path):
        # The command line loads the rig and hands the builder a RigConfig
        # with the path in `sources`: that launch skipped the gamma file.
        path = rig_file(tmp_path)
        write_gamma(path, {"gamma": 2.27})

        runner = build(load_rig(path), sources={"rig": str(path)})

        assert runner._display.gamma == pytest.approx(2.27)

    def test_a_shared_rigs_gamma_is_found_beside_the_experiments_file(self, tmp_path):
        shared = rig_file(tmp_path)
        local = tmp_path / "experiment" / "configs" / "rig-sim.yaml"
        local.parent.mkdir(parents=True)
        write_gamma(local, {"gamma": 1.9})

        runner = build(load_rig(shared), sources={"rig": str(shared)}, gamma_beside=local)

        assert runner._display.gamma == pytest.approx(1.9)

    def test_the_rigs_own_file_wins_over_the_second_place(self, tmp_path):
        path = rig_file(tmp_path)
        write_gamma(path, {"gamma": 2.4})
        other = tmp_path / "other" / "rig-sim.yaml"
        other.parent.mkdir()
        write_gamma(other, {"gamma": 1.5})

        assert build(path, gamma_beside=other)._display.gamma == pytest.approx(2.4)

    def test_the_demo_applies_it(self, tmp_path, monkeypatch):
        from tests.unit.test_modes_demo_layout import _fake_psychopy, _laptop_rig, a_long_table

        from alhazen.display import psychopy_backend
        from alhazen.modes.demo import run_demo

        path = rig_file(tmp_path)
        write_gamma(path, {"gamma": 2.1})
        _fake_psychopy(monkeypatch, [[]], [])
        made = []
        fake = psychopy_backend.PsychoPyDisplay

        class Recording(fake):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.gammas = []
                made.append(self)

            def set_gamma(self, gamma):
                self.gammas.append(gamma)

        monkeypatch.setattr(psychopy_backend, "PsychoPyDisplay", Recording)
        state = a_long_table(toggle=None)
        for beside, expected in (((None, path), [2.1]), ((), [])):
            made.clear()
            assert (
                run_demo(
                    lambda setup, state=state: list(state.views),
                    rig=_laptop_rig(),
                    params=None,
                    echo=lambda _line: None,
                    gamma_beside=beside,
                )
                == 0
            )
            assert made[0].gammas == expected
            _fake_psychopy(monkeypatch, [[]], [])
            monkeypatch.setattr(psychopy_backend, "PsychoPyDisplay", Recording)


class TestWhatIsRecorded:
    def test_session_json_has_the_applied_values_and_the_files_hash(self, tmp_path):
        path = rig_file(tmp_path)
        written = write_gamma(path, {"gamma": 2.27, "min_luminance": 0.1})

        record = session_json(build(path), tmp_path)["display"]["gamma"]

        assert record["applied"] is True
        assert record["source"] == "gamma file"
        assert record["file"] == "rig-sim_gamma.yaml"  # the name, never the folder
        assert record["sha256"] == hashlib.sha256(written.read_bytes()).hexdigest()
        assert record["exponent"] == [2.27, 2.27, 2.27]
        assert record["per_gun"] is False
        assert str(tmp_path) not in json.dumps(record)

    def test_a_rig_with_no_gamma_file_runs_as_before_and_says_so(self, tmp_path, caplog):
        with caplog.at_level("INFO"):
            runner = build(rig_file(tmp_path))
            record = session_json(runner, tmp_path)["display"]["gamma"]

        assert runner._display.gamma is None
        assert record["applied"] is False
        assert record["file"] is None and record["sha256"] is None and record["exponent"] is None
        assert not [r for r in caplog.records if r.name == "alhazen.config.gamma"]


class TestOneExponentPerGun:
    def test_a_per_gun_file_is_applied_gun_by_gun(self, tmp_path):
        path = rig_file(tmp_path)
        write_gamma(path, {"gamma": 2.2, "gamma_r": 2.0, "gamma_g": 2.2, "gamma_b": 2.4})

        runner = build(path)
        record = session_json(runner, tmp_path)["display"]["gamma"]

        assert runner._display.gamma == pytest.approx((2.0, 2.2, 2.4))
        assert record["exponent"] == [2.0, 2.2, 2.4] and record["per_gun"] is True

    def test_a_file_naming_only_some_guns_is_refused(self, tmp_path):
        path = rig_file(tmp_path)
        write_gamma(path, {"gamma": 2.2, "gamma_r": 2.0})
        with pytest.raises(ConfigError, match="gamma_r, gamma_g and gamma_b"):
            build(path)

    def test_an_old_scalar_file_and_an_old_csv_read_as_they_did(self, tmp_path):
        path = rig_file(tmp_path)
        gamma_mod.gamma_path(path).write_text("schema_version: 1\ngamma: 1.8\n", encoding="utf-8")
        assert load_gamma(path) == {"gamma": 1.8}
        assert gamma_mod.exponents(load_gamma(path)) == 1.8

        csv = tmp_path / "old.csv"
        levels = np.linspace(0, 1, 9)
        csv.write_text(
            "level,luminance\n" + "".join(f"{v},{0.5 + 99.5 * v**2.2}\n" for v in levels),
            encoding="utf-8",
        )
        assert fit_gamma(*read_measurements(csv))["gamma"] == pytest.approx(2.2, abs=1e-6)
        assert set(gamma_mod.fit_measurements(csv)) == set(fit_gamma(*read_measurements(csv)))

    def test_a_csv_with_a_gun_column_fits_each_gun(self, tmp_path):
        csv = tmp_path / "guns.csv"
        rows = ["level,luminance,gun"]
        for gun, exponent in (("r", 2.0), ("g", 2.2), ("b", 2.4)):
            rows += [f"{v},{0.1 + 50 * v**exponent},{gun}" for v in np.linspace(0, 1, 9)]
        csv.write_text("\n".join(rows) + "\n", encoding="utf-8")

        fit = gamma_mod.fit_measurements(csv)

        assert [fit[f"gamma_{g}"] for g in "rgb"] == pytest.approx([2.0, 2.2, 2.4], abs=1e-6)
        assert gamma_mod.exponents(fit) == pytest.approx((2.0, 2.2, 2.4), abs=1e-6)

    def test_the_psychopy_window_takes_three_exponents(self):
        from types import SimpleNamespace

        from alhazen.display.psychopy_backend import DisplayError, PsychoPyDisplay

        display = PsychoPyDisplay.__new__(PsychoPyDisplay)
        display.window = SimpleNamespace(gamma=None)
        display.set_gamma((2.0, 2.2, 2.4))
        assert display.window.gamma == [2.0, 2.2, 2.4]
        display.set_gamma(2.2)
        assert display.window.gamma == 2.2
        with pytest.raises(DisplayError):
            display.set_gamma((2.0, 2.2))


class Window:
    """A display that records the ramps it is put on."""

    def __init__(self):
        self.ramps = []

    def set_gamma(self, gamma):
        self.ramps.append(gamma)


def guided(tmp_path, monkeypatch, window, readings, **inputs):
    shown = []
    monkeypatch.setattr(
        builtin,
        "patch_holder",
        lambda display: lambda level, gun="grey": shown.append((gun, level, display.ramps[-1])),
    )
    result = run_measure(
        [builtin_job("monitor.luminance")],
        tmp_path,
        operator=Operator(list(readings), confirms=[True]),
        devices=Devices({"display": lambda stack: window}),
        inputs={f"monitor.luminance.{k}": v for k, v in inputs.items()},
    )
    return result.records[0], shown


class TestMeasureMode:
    def test_the_measure_window_opens_on_the_identity_ramp(self, tmp_path, monkeypatch):
        from alhazen.config.models import RigConfig
        from alhazen.display import psychopy_backend

        opened = []

        class Fake(Window):
            def __init__(self, monitor, windowed=False):
                super().__init__()
                opened.append(self)

            def open(self):
                self.ramps.append("as registered")

            def close(self):
                pass

        monkeypatch.setattr(psychopy_backend, "PsychoPyDisplay", Fake)
        devices = builtin.rig_devices(RigConfig(monitor=MONITOR, data_root="data"))
        devices.get("display")

        assert opened[0].ramps == ["as registered", 1.0]

    def test_a_fit_is_read_through_identity_even_with_a_stored_gamma(self, tmp_path, monkeypatch):
        write_gamma(tmp_path / "rig-test.yaml", {"gamma": 2.2})
        window = Window()
        readings = [0.5 + 100 * (i / 4) ** 2.2 for i in range(5)]

        record, shown = guided(tmp_path, monkeypatch, window, readings, levels="5")

        assert {ramp for _gun, _level, ramp in shown} == {1.0}
        assert record.state == MEASURED
        assert record.detail["ramp"]["through"] == "identity"
        assert record.detail["fit"]["gamma"] == pytest.approx(2.2, rel=1e-6)

    def test_a_verification_is_read_through_the_stored_correction(self, tmp_path, monkeypatch):
        written = write_gamma(tmp_path / "rig-test.yaml", {"gamma": 2.2})
        window = Window()
        linear = [0.5 + 100 * (i / 4) for i in range(5)]

        record, shown = guided(
            tmp_path, monkeypatch, window, linear, levels="5", through="correction"
        )

        assert {ramp for _gun, _level, ramp in shown} == {2.2}
        assert window.ramps[-1] == 1.0  # back on identity afterwards
        assert record.state == PASSED
        assert record.detail["ramp"]["sha256"] == hashlib.sha256(written.read_bytes()).hexdigest()
        assert record.detail["verification"]["ok"] is True
        assert "verification" in record.summary

    def test_a_correction_that_leaves_a_curve_fails_verification(self, tmp_path, monkeypatch):
        write_gamma(tmp_path / "rig-test.yaml", {"gamma": 2.2})
        curved = [0.5 + 100 * (i / 4) ** 1.3 for i in range(5)]

        record, _shown = guided(
            tmp_path, monkeypatch, Window(), curved, levels="5", through="correction"
        )

        assert record.state == FAILED and record.detail["verification"]["ok"] is False

    def test_there_is_nothing_to_verify_without_a_stored_gamma(self, tmp_path, monkeypatch):
        record, shown = guided(tmp_path, monkeypatch, Window(), [], through="correction")
        assert record.state not in (MEASURED, PASSED) and shown == []
        assert "no stored gamma to verify" in record.summary

    def test_each_gun_is_read_on_its_own(self, tmp_path, monkeypatch):
        readings = [0.1 + 50 * (i / 4) ** e for e in (2.0, 2.2, 2.4) for i in range(5)]

        record, shown = guided(tmp_path, monkeypatch, Window(), readings, levels="5", guns="rgb")

        assert [gun for gun, _level, _ramp in shown] == ["r"] * 5 + ["g"] * 5 + ["b"] * 5
        fit = record.detail["fit"]
        assert [fit[f"gamma_{g}"] for g in "rgb"] == pytest.approx([2.0, 2.2, 2.4], rel=1e-6)
        assert Path(record.detail["readings_csv"]).read_text().splitlines()[0] == (
            "level,luminance,gun"
        )


def stored_entry(tmp_path, detail):
    readings = "level,luminance\n" + "".join(
        f"{level / 10},{0.5 + 120 * (level / 10)}\n" for level in range(11)
    )
    job = {"key": "monitor.luminance", "state": "measured"}
    if detail is not None:
        job["detail"] = detail
    source = write_report(tmp_path / "in", "lum", report([job]), beside={"luminance.csv": readings})
    store = RigMeasurementStore(tmp_path / "config")
    return store, store.add(source, source={"kind": "rig"}, config=CONFIG)


class TestApplyingAMeasurement:
    def test_readings_made_through_a_correction_are_refused(self, tmp_path):
        rig = tmp_path / "rig-laptop.yaml"
        old = write_gamma(rig, {"gamma": 2.2})
        before = old.read_bytes()
        store, entry = stored_entry(tmp_path, {"ramp": {"through": "correction"}})

        assert entry["jobs"][0]["through"] == "correction"
        with pytest.raises(ValueError, match="through a gamma correction"):
            store.apply_gamma(entry["id"], rig, CONFIG)
        assert old.read_bytes() == before  # the stored gamma is not replaced by ~1.0

    @pytest.mark.parametrize("detail", [None, {"ramp": {"through": "identity"}}])
    def test_identity_and_older_reports_still_apply(self, tmp_path, detail):
        rig = tmp_path / "rig-laptop.yaml"
        store, entry = stored_entry(tmp_path, detail)
        applied = store.apply_gamma(entry["id"], rig, CONFIG)["applied"][-1]
        assert applied["what"] == "gamma" and load_gamma(rig)["gamma"] == pytest.approx(
            applied["value"], abs=1e-4
        )
