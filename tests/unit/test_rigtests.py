"""The rig testing tasks (alhazen.rigtests) and ``alhazen rig-test``.

Everything here runs on stand-ins, so it proves the tests run and read their
runs correctly, never anything about a rig: that is what running them on one
is for (docs/rig-tests.md).
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from alhazen.config.loader import load_rig
from alhazen.rigtests.analysis import analyze, find_diode_channel
from alhazen.rigtests.report import FAILED, PASSED, UNAVAILABLE
from alhazen.rigtests.tasks import TASKS, RigEventsTask, flash_event, for_rig
from alhazen.testing.spikeglx import DigitalEvent, write_synthetic_spikeglx_run

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def rig_file(tmp_path: Path) -> Path:
    rig = yaml.safe_load((REPO / "examples" / "rig-rehearsal.yaml").read_text())
    rig["data_root"] = str(tmp_path / "data")
    rig["display"]["photodiode"] = {"corner": "br", "size_px": 60, "events": ["STIM_ON"]}
    rig["devices"]["sync"]["event_lines"]["CUE_ON"] = "Dev1/port0/line3"
    path = tmp_path / "rig-bench.yaml"
    path.write_text(yaml.safe_dump(rig))
    return path


def test_for_rig_declares_the_rigs_own_event_names(rig_file: Path) -> None:
    cls = for_rig(RigEventsTask, load_rig(rig_file))
    assert {"STIM_ON", "CUE_ON"} <= set(cls.events.declared)
    task = cls(cls.params_model())
    # The reserved names (TRIAL_START, REWARD) go out on their own; the rest are sent.
    assert sorted(task.sent_names()) == ["CUE_ON", "STIM_ON"]
    assert cls.diode_event_names == ("STIM_ON",)


def test_flash_event_is_the_rigs_armed_event_else_rt_flash() -> None:
    assert flash_event(("TRIAL_START", "STIM_ON")) == "STIM_ON"
    assert flash_event(()) == "RT_FLASH"


def test_every_test_runs_and_reports_on_stand_ins(rig_file: Path, tmp_path: Path) -> None:
    from alhazen.cli.main import main

    out = tmp_path / "reports"
    code = main(
        [
            "rig-test",
            "--rig",
            str(rig_file),
            "--test",
            "rt3",
            "--test",
            "rt4",
            "--simulate-all",
            "--reward-train",
            "3,50,150",
            "--out",
            str(out),
        ]
    )
    assert code == 0
    report = json.loads(next(out.glob("rig-bench_*.json")).read_text())
    assert report["ok"] and [r["test"] for r in report["results"]] == ["rt3", "rt4"]
    rt3 = {c["key"]: c for c in report["results"][0]["checks"]}
    assert rt3["reward.requests"]["state"] == PASSED
    assert rt3["reward.requests"]["values"]["trains"] == [
        {"inter_pulse_ms": 150, "n_pulses": 3, "pulse_ms": 50, "volume_ul": None}
    ]
    # A stand-in pump is never reported as measured.
    assert rt3["reward.timing"]["state"] == UNAVAILABLE
    assert next(out.glob("rig-bench_*.txt")).read_text().endswith("OK\n")


def _rt4_run(rig_file: Path, tmp_path: Path) -> Path:
    from alhazen.cli.main import main

    assert (
        main(
            [
                "rig-test",
                "--rig",
                str(rig_file),
                "--test",
                "rt4",
                "--simulate-all",
                "--out",
                str(tmp_path / "r"),
            ]
        )
        == 0
    )
    return next((tmp_path / "data-rehearsal").glob("**/run-*_task-rig-events"))


@pytest.mark.parametrize("drop", [False, True])
def test_rt4_against_a_recording_names_a_missing_pulse(
    rig_file: Path, tmp_path: Path, drop: bool
) -> None:
    run = _rt4_run(rig_file, tmp_path)
    events = pd.read_csv(next(run.glob("*_events.csv")))
    bits = {"TRIAL_START": 0, "STIM_ON": 1, "CUE_ON": 3}
    host = [
        DigitalEvent(bit=bits[e.event], start_s=float(e.t), duration_s=0.002)
        for e in events.itertuples()
        if e.event in bits
    ]
    if drop:
        host = [h for h in host if not (h.bit == 3 and h is host[5])]
        host.pop(5)
    rec = write_synthetic_spikeglx_run(
        tmp_path / "sglx" / "rt_g0",
        duration_s=float(events.t.max()) + 2,
        run_name="rt",
        host_events=host,
    ).run_dir
    checks = {c.key: c for c in analyze("rt4", run, rec, None, bits)}
    if not drop:
        assert checks["recording.events"].state == PASSED
        assert checks["recording.events"].values["counts"]["CUE_ON"]["matched"] == 10
    else:
        assert checks["recording.events"].state == FAILED
        assert "missing rising edge" in checks["recording.events"].summary
        assert "trial=" in checks["recording.events"].summary


def test_diode_finder_picks_the_input_that_follows_the_codes(tmp_path: Path) -> None:
    from alhazen.analysis.io import spikeglx

    rec = tmp_path / "rt_g0"
    write_synthetic_spikeglx_run(rec, duration_s=14.0, ni_analog_channels=4, run_name="rt")
    files = spikeglx.find_run_files(rec)
    meta = spikeglx.parse_meta(files["meta_path"])
    data = np.memmap(files["bin_path"], dtype="<i2", mode="r+").reshape(
        -1, int(meta["nSavedChans"])
    )
    rate = spikeglx.sample_rate_hz(meta)
    data[:, 1] = np.random.default_rng(0).normal(0, 3000, len(data)).astype("<i2")  # noise
    t = 1.0
    codes = [1, 2, 3, 1, 2, 3]
    for code in codes:
        for i in range(code):
            s = int((t + 0.1 * i) * rate)
            data[s : s + int(0.008 * rate), 2] = 20000
        t += 1.5
    data.flush()
    found = find_diode_channel(rec, codes)
    assert found["channel"] == 2
    assert found["candidates"] == [2]


def test_every_test_is_registered() -> None:
    assert sorted(TASKS) == ["rt1", "rt2", "rt3", "rt4", "rt5", "rt6"]
    assert len({cls.name for cls in TASKS.values()}) == 6
