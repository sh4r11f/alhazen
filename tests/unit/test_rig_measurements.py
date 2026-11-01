"""A rig config's measurements (cli/rig_measurements.py): the store kept with each config,
Measure rig run on the Rigs page with no experiment, a Run page's Measure rig kept with the
config it measured, a gamma applied from a luminance measurement, and the summary the
platform is sent.

The run with no experiment is real: the dashboard's own alhazen runs measure mode on a
simulated laptop rig from a state folder with no experiment anywhere, and the report it
writes is the one kept.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest
from tests.unit.test_workspace import http, workspace  # noqa: F401

from alhazen.cli import machine_rig as mr
from alhazen.cli.machine_rig_sync import RigSync
from alhazen.cli.rig_measurements import (
    RigMeasurementStore,
    applied_by_run,
    builtin_catalog,
    check_selection,
    companion_state,
    report_of,
)
from alhazen.cli.workspace import Launch, Workspace
from alhazen.experiment_platform import rigsync

RIG = Path(__file__).parents[2] / "examples/minimal_fixation/rig-sim.yaml"


def report(jobs, *, ok=False, finished="2026-11-01T10:00:00+00:00", rig_sha="sha-a"):
    return {
        "rig": "rig-laptop.yaml",
        "ok": ok,
        "schema": 2,
        "selected": [j["key"] for j in jobs],
        "stopped": False,
        "jobs": [
            {"title": j["key"], "group": "Monitor", "ok": None, "summary": "", **j} for j in jobs
        ],
        "provenance": {"started": finished, "finished": finished, "rig_sha256": rig_sha},
    }


def write_report(folder: Path, name: str, data: dict, beside: dict | None = None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    if beside:
        (folder / name).mkdir()
        for file, text in beside.items():
            (folder / name / file).write_text(text, encoding="utf-8")
    return path


CONFIG = {"id": "c1", "name": "laptop", "revision": 2, "sha256": "sha-a"}


class TestTheStore:
    def test_a_report_is_copied_with_what_it_wrote_and_indexed(self, tmp_path):
        source = write_report(
            tmp_path / "data/measurements",
            "rig-laptop_1",
            report([{"key": "monitor.luminance", "state": "measured", "summary": "gamma 2.2"}]),
            beside={"luminance.csv": "level,luminance\n0,1\n1,90\n"},
        )
        store = RigMeasurementStore(tmp_path / "config")
        entry = store.add(
            source,
            source={"kind": "rig", "run": "r1"},
            config=CONFIG,
            affects={"monitor.luminance": ["gamma"]},
        )
        kept = tmp_path / "config/measurements"
        assert (kept / entry["file"]).read_bytes() == source.read_bytes()
        assert (kept / entry["id"] / "luminance.csv").is_file()
        # Copied, never moved: the experiment's own copy stays.
        assert source.is_file()
        assert entry["config"] == CONFIG and entry["rig_sha256"] == "sha-a"
        assert entry["jobs"][0]["affects"] == ["gamma"]
        assert store.report(entry["id"])["jobs"][0]["summary"] == "gamma 2.2"
        assert store.view()["history"][0]["id"] == entry["id"]

    def test_a_later_attempt_without_a_result_does_not_hide_the_last_result(self, tmp_path):
        store = RigMeasurementStore(tmp_path / "config")
        older = write_report(
            tmp_path / "in",
            "a",
            report([{"key": "monitor.refresh", "state": "passed", "summary": "60.0 Hz"}]),
        )
        newer = write_report(
            tmp_path / "in",
            "b",
            report(
                [
                    {"key": "monitor.refresh", "state": "unavailable", "summary": "no panel"},
                    {"key": "reward.connection", "state": "cancelled", "summary": "stopped"},
                ],
                finished="2026-11-02T10:00:00+00:00",
            ),
        )
        store.add(older, source={"kind": "rig"}, config=CONFIG)
        store.add(newer, source={"kind": "rig"}, config=CONFIG)
        latest = store.latest()
        assert latest["monitor.refresh"]["state"] == "passed"
        assert latest["monitor.refresh"]["summary"] == "60.0 Hz"
        assert latest["monitor.refresh"]["later"]["state"] == "unavailable"
        assert latest["monitor.refresh"]["config"] == CONFIG
        # Only ever attempted: no verdict, the attempt said.
        assert latest["reward.connection"]["state"] is None
        assert latest["reward.connection"]["later"]["state"] == "cancelled"
        summary = store.summary()
        assert {j["key"]: j["state"] for j in summary["jobs"]} == {
            "monitor.refresh": "passed",
            "reward.connection": "cancelled",
        }

    def test_a_newer_failure_replaces_an_older_pass(self, tmp_path):
        store = RigMeasurementStore(tmp_path / "config")
        for name, state in (("a", "passed"), ("b", "failed")):
            path = write_report(
                tmp_path / "in", name, report([{"key": "monitor.refresh", "state": state}])
            )
            store.add(path, source={"kind": "rig"}, config=CONFIG)
        assert store.latest()["monitor.refresh"]["state"] == "failed"
        assert store.latest()["monitor.refresh"]["later"] is None

    def test_what_is_not_a_report_is_refused_and_nothing_is_indexed(self, tmp_path):
        bad = tmp_path / "bad.json"
        bad.write_text(json.dumps({"rig": "x"}), encoding="utf-8")
        store = RigMeasurementStore(tmp_path / "config")
        with pytest.raises(ValueError, match="job list"):
            store.add(bad, source={"kind": "rig"}, config=CONFIG)
        assert store.entries() == []
        assert store.summary() is None

    def test_an_unreadable_index_reads_as_empty_and_is_not_rewritten(self, tmp_path):
        store = RigMeasurementStore(tmp_path / "config")
        store.folder.mkdir(parents=True)
        (store.folder / "index.json").write_text("{broken", encoding="utf-8")
        assert store.entries() == []
        assert (store.folder / "index.json").read_text(encoding="utf-8") == "{broken"


class TestAppliedToTheConfig:
    def test_a_reward_calibration_the_run_stored_is_recorded(self, tmp_path):
        rig = tmp_path / "rig-laptop.yaml"
        rig.write_bytes(RIG.read_bytes())
        before = companion_state(rig)
        assert before == {"gamma": None, "reward": None}
        (tmp_path / "rig-laptop.reward.yaml").write_text("widths: {}\n", encoding="utf-8")
        applied = applied_by_run(before, rig, CONFIG)
        assert [a["what"] for a in applied] == ["reward"]
        assert applied[0]["config"]["revision"] == 2
        # Nothing new since: nothing applied.
        assert applied_by_run(companion_state(rig), rig, CONFIG) == []

    def test_gamma_is_applied_from_the_readings_keeping_the_old_one(self, tmp_path):
        rig = tmp_path / "rig-laptop.yaml"
        rig.write_bytes(RIG.read_bytes())
        old = tmp_path / "rig-laptop_gamma.yaml"
        old.write_text("schema_version: 1\ngamma: 1.8\n", encoding="utf-8")
        readings = "level,luminance\n" + "".join(
            f"{level / 10},{0.5 + 120 * (level / 10) ** 2.2}\n" for level in range(11)
        )
        source = write_report(
            tmp_path / "in",
            "lum",
            report([{"key": "monitor.luminance", "state": "measured"}]),
            beside={"luminance.csv": readings},
        )
        store = RigMeasurementStore(tmp_path / "config")
        entry = store.add(source, source={"kind": "rig"}, config=CONFIG)
        applied = store.apply_gamma(entry["id"], rig, {**CONFIG, "revision": 3})["applied"][-1]
        assert applied["what"] == "gamma" and applied["config"]["revision"] == 3
        assert 2.0 < applied["value"] < 2.4
        assert "gamma: 1.8" not in old.read_text(encoding="utf-8")
        kept = store.folder / "replaced" / applied["replaced"]
        assert kept.read_text(encoding="utf-8") == "schema_version: 1\ngamma: 1.8\n"

    def test_gamma_needs_a_luminance_result(self, tmp_path):
        source = write_report(
            tmp_path / "in", "x", report([{"key": "monitor.luminance", "state": "cancelled"}])
        )
        store = RigMeasurementStore(tmp_path / "config")
        entry = store.add(source, source={"kind": "rig"}, config=CONFIG)
        with pytest.raises(ValueError, match="no luminance readings"):
            store.apply_gamma(entry["id"], tmp_path / "rig-laptop.yaml", CONFIG)


class TestTheSelection:
    def test_only_alhazens_own_measurements_with_their_prerequisites(self):
        catalog = builtin_catalog()
        assert all(job["provider"] == "alhazen" for job in catalog)
        assert next(j for j in catalog if j["key"] == "monitor.luminance")["affects"] == ["gamma"]
        with pytest.raises(ValueError, match="at least one"):
            check_selection(catalog, [])
        with pytest.raises(ValueError, match="experiment's measurements"):
            check_selection(catalog, ["kde.bead"])
        with pytest.raises(ValueError, match="needs Calibration"):
            check_selection(catalog, ["tracker.accuracy"])
        with pytest.raises(ValueError, match="twice"):
            check_selection(catalog, ["monitor.refresh", "monitor.refresh"])
        # In run order whatever order they were ticked in.
        assert check_selection(catalog, ["reward.connection", "monitor.refresh"]) == [
            "monitor.refresh",
            "reward.connection",
        ]


@pytest.fixture
def rigs(tmp_path):
    """A workspace with one rig config, the simulated laptop, and no experiment at all."""
    space = Workspace(tmp_path / "state")
    space.machine.create("laptop", RIG.read_text(encoding="utf-8"), origin={"kind": "text"}, by="t")
    yield space
    space.close()


def config_id(space) -> str:
    return space.machine.status()["configs"][0]["id"]


class TestMeasuringAConfigWithNoExperiment:
    def test_it_runs_measure_mode_on_the_configs_file_and_keeps_the_report(self, rigs):
        cid = config_id(rigs)
        answer = rigs.measure_rig({"id": cid, "measurements": ["reward.connection"]})
        assert answer["run"]["status"] == "running"
        assert answer["measuring"] == cid
        rigs.rig_measure.worker.join(timeout=60)
        view = rigs.rig_measurements(cid)
        run = view["run"]
        assert run["status"] == "completed", run["log"]
        assert run["entry"] == view["history"][0]["id"]
        entry = view["history"][0]
        assert entry["source"]["kind"] == "rig"
        assert entry["jobs"][0]["state"] == "unavailable"
        assert entry["config"]["revision"] == 1
        command = rigs.rig_measure.runs[run["id"]]["command"]
        assert command[1:7] == ["-u", "-m", "alhazen", "run", "--mode", "measure"]
        assert command[command.index("--rig") + 1] == str(rigs.machine.require(cid).path)
        # The relative data root is never used: nothing under the config's folder but the
        # config, its history and its measurements.
        folder = rigs.machine.require(cid).path.parent
        assert not (folder / "data").exists()
        assert (folder / "measurements" / entry["file"]).is_file()
        assert rigs.machine_status()["configs"][0]["measured"]["count"] == 1

    def test_refused_while_a_session_runs_and_a_session_refused_while_it_measures(self, rigs):
        cid = config_id(rigs)
        rigs.active = "a-session"
        try:
            with pytest.raises(ValueError, match="A session is running"):
                rigs.measure_rig({"id": cid, "measurements": ["reward.connection"]})
        finally:
            rigs.active = None
        rigs.rig_measure.active = "a-measurement"
        try:
            with pytest.raises(ValueError, match="being measured"):
                rigs.measure_rig({"id": cid, "measurements": ["reward.connection"]})
            with pytest.raises(ValueError, match="being measured on the Rigs page"):
                rigs.start(Launch(project="none", mode="measure"))
        finally:
            rigs.rig_measure.active = None
        assert not (rigs.directory / "rig-measurements").exists()

    def test_a_subject_measurement_needs_a_plain_subject_id(self, rigs):
        cid = config_id(rigs)
        both = ["tracker.calibration", "tracker.accuracy"]
        with pytest.raises(ValueError, match="give a subject ID"):
            rigs.measure_rig({"id": cid, "measurements": both})
        with pytest.raises(ValueError, match="letters, digits"):
            rigs.measure_rig({"id": cid, "measurements": both, "subject": "../s1"})

    def test_a_config_being_measured_cannot_be_deleted(self, rigs):
        cid = config_id(rigs)
        rigs.rig_measure.active = "r"
        rigs.rig_measure.runs["r"] = {"id": "r", "config": {"id": cid}}
        try:
            with pytest.raises(ValueError, match="being measured"):
                rigs.delete_machine({"id": cid, "sha256": None})
        finally:
            rigs.rig_measure.active = None

    def test_a_config_being_measured_or_used_by_a_session_cannot_be_renamed(self, rigs):
        cid = config_id(rigs)
        sha = rigs.machine.require(cid).sha256
        rigs.rig_measure.active = "r"
        rigs.rig_measure.runs["r"] = {"id": "r", "config": {"id": cid}}
        try:
            with pytest.raises(ValueError, match="being measured on the Rigs page"):
                rigs.rename_machine({"id": cid, "name": "booth", "sha256": sha})
        finally:
            rigs.rig_measure.active = None
        rigs.active = "s"
        rigs.runs["s"] = {"id": "s", "status": "running", "rig_config": cid}
        try:
            with pytest.raises(ValueError, match="A session is running on this config"):
                rigs.rename_machine({"id": cid, "name": "booth", "sha256": sha})
        finally:
            rigs.active = None
            del rigs.runs["s"]
        assert rigs.machine.require(cid).name == "laptop"
        # free again: renamed
        rigs.rename_machine({"id": cid, "name": "booth", "sha256": sha})
        assert rigs.machine.require(cid).name == "booth"

    def test_the_measurement_check_and_the_delete_are_one_hold_of_the_lock(self, rigs, monkeypatch):
        """A measurement that starts just before the delete takes the lock is seen by it
        (the check is made under the same hold as the delete, not before it)."""
        import contextlib

        cid = config_id(rigs)
        held = rigs._rig_edit

        @contextlib.contextmanager
        def measurement_starts_first():  # type: ignore[no-untyped-def]
            rigs.rig_measure.active = "r"
            rigs.rig_measure.runs["r"] = {"id": "r", "config": {"id": cid}}
            with held():
                yield

        monkeypatch.setattr(rigs, "_rig_edit", measurement_starts_first)
        try:
            with pytest.raises(ValueError, match="being measured"):
                rigs.delete_machine({"id": cid, "sha256": None})
        finally:
            rigs.rig_measure.active = None
        assert rigs.machine.require(cid).name == "laptop"

    def test_a_platform_rename_waits_while_the_config_is_measured(self, rigs):
        cid = config_id(rigs)
        machine = rigs.machine.require(cid)
        rigs.rig_measure.active = "r"
        rigs.rig_measure.runs["r"] = {"id": "r", "config": {"id": cid}}
        try:
            with pytest.raises(mr.MachineRigBusy):
                rigs.machine.rename(cid, "booth", machine.sha256, by="platform")
        finally:
            rigs.rig_measure.active = None
        rigs.machine.rename(cid, "booth", machine.sha256, by="platform")
        assert rigs.machine.require(cid).name == "booth"

    def test_a_file_that_moved_during_a_measurement_records_nothing_as_applied(self, rigs):
        cid = config_id(rigs)
        machine = rigs.machine.require(cid)
        run_dir = rigs.directory / "rig-measurements" / "moved"
        path = write_report(
            run_dir, "rig-laptop_x", report([{"key": "monitor.refresh", "state": "passed"}])
        )
        (run_dir / "measure-status.json").write_text(json.dumps({"report": str(path)}))
        stamp = {"id": cid, "name": "laptop", "revision": 1, "sha256": machine.sha256}
        elsewhere = rigs.directory / "elsewhere" / "rig-laptop.yaml"
        run = {"id": "moved", "config": stamp, "file": str(elsewhere), "companions": {}}
        rigs.rig_measure._record(run, run_dir)
        assert run["entry"] and "moved during the measurement" in run["record_note"]
        latest = rigs.rig_measurements(cid)["latest"]["monitor.refresh"]
        assert latest["state"] == "passed"

    def test_a_run_the_dashboard_lost_is_kept_when_it_starts_again(self, rigs, tmp_path):
        cid = config_id(rigs)
        machine = rigs.machine.require(cid)
        run_dir = rigs.directory / "rig-measurements" / "lost"
        path = write_report(
            run_dir, "rig-laptop_x", report([{"key": "monitor.refresh", "state": "passed"}])
        )
        (run_dir / "measure-status.json").write_text(json.dumps({"report": str(path)}))
        stamp = {"id": cid, "name": "laptop", "revision": 1, "sha256": machine.sha256}
        (run_dir / "run.json").write_text(
            json.dumps(
                {"id": "lost", "config": stamp, "file": str(machine.path), "status": "running"}
            )
        )
        again = Workspace(rigs.directory)
        try:
            run = again.rig_measure.runs["lost"]
            assert run["status"] == "interrupted" and run["entry"]
            assert again.rig_measurements(cid)["latest"]["monitor.refresh"]["state"] == "passed"
        finally:
            again.close()


class TestARunPagesMeasureRigIsKeptWithTheConfig:
    def test_the_report_is_copied_to_the_config_with_the_run_it_came_from(
        self,
        workspace,  # noqa: F811
        monkeypatch,
    ):
        project = workspace.project(workspace.projects[0]["id"])
        monkeypatch.setitem(
            project,
            "measurements",
            [
                {
                    "key": "monitor.refresh",
                    "group": "Monitor",
                    "title": "Refresh",
                    "order": 10,
                    "requires": [],
                    "subject": "none",
                }
            ],
        )
        config = workspace.machine.create(
            "booth", RIG.read_text(encoding="utf-8"), origin={"kind": "text"}, by="t"
        )
        run = workspace.start(
            Launch(
                project=project["id"],
                mode="measure",
                rig_config=config.id,
                measurements=["monitor.refresh"],
            )
        )
        workspace.worker.join(timeout=20)
        record = workspace.runs[run["id"]]
        assert record["rig_measurement"]["config"]["id"] == config.id
        # The fake run.py wrote no report: nothing kept, nothing claimed.
        assert record["rig_measurement"]["entry"] is None
        run_dir = Path(record["directory"])
        data = Path(project["path"]) / "data/measurements"
        path = write_report(
            data, "rig-booth_1", report([{"key": "monitor.refresh", "state": "passed"}])
        )
        (run_dir / "measure-status.json").write_text(json.dumps({"report": str(path)}))
        assert workspace._keep_rig_measurement(record)
        entry = RigMeasurementStore(config.folder).entries()[-1]
        assert entry["source"] == {
            "kind": "experiment",
            "project": project["id"],
            "name": project["name"],
            "run": run["id"],
            "report": str(path),
        }
        assert path.is_file()  # the experiment's copy stays
        assert entry["jobs"][0]["affects"] == ["refresh rate", "frame timing"]
        # Kept once.
        assert not workspace._keep_rig_measurement(record)

    def test_an_older_alhazen_without_a_status_file_is_found_by_its_written_line(self, tmp_path):
        path = write_report(tmp_path / "data", "rig-x_1", report([]))
        (tmp_path / "run").mkdir()
        (tmp_path / "run/console.log").write_text(f"rig measurements\nwritten: {path}\n")
        assert report_of(tmp_path / "run", None) == path


class TestTheCommandLine:
    def test_measure_out_puts_the_report_where_it_is_asked(self, tmp_path, monkeypatch, capsys):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "rig-laptop.yaml").write_bytes(RIG.read_bytes())
        out = tmp_path / "kept"
        cli_main = importlib.import_module("alhazen.cli.main")
        code = cli_main.main(
            [
                "run",
                "--mode",
                "measure",
                "--rig",
                "rig-laptop.yaml",
                "--measure",
                "reward.connection",
                "--measure-out",
                str(out),
            ]
        )
        assert code == 1  # unavailable is not a clean bill of health
        written = list(out.glob("rig-laptop_*.json"))
        assert len(written) == 1
        assert not (tmp_path / "data").exists()
        assert f"written: {written[0]}" in capsys.readouterr().out


class TestThePlatformSeesTheLatest:
    def test_the_sync_sends_the_summary_with_the_calibration(self, rigs):
        cid = config_id(rigs)
        machine = rigs.machine.require(cid)
        path = write_report(
            rigs.directory / "in", "r", report([{"key": "monitor.refresh", "state": "passed"}])
        )
        RigMeasurementStore(machine.path.parent).add(path, source={"kind": "rig"}, config=CONFIG)
        status = rigs.machine.status()["configs"][0]
        calibration = RigSync._calibration(None, status)  # type: ignore[arg-type]
        assert calibration["measurements"]["jobs"][0]["key"] == "monitor.refresh"

    def test_the_platform_keeps_it_bounded(self):
        small = {"gamma": {"at": "x"}, "reward": None, "measurements": {"jobs": []}}
        assert rigsync._calibration(small) == small
        big = {"gamma": {"at": "x"}, "measurements": {"jobs": ["x" * 40000]}}
        assert rigsync._calibration(big) == {"gamma": {"at": "x"}}
        assert rigsync._calibration("nope") is None


class TestTheRoutes:
    def test_the_measurements_of_a_config_and_a_refused_selection(self, http, workspace):  # noqa: F811
        call, _ = http
        config = workspace.machine.create(
            "booth", RIG.read_text(encoding="utf-8"), origin={"kind": "text"}, by="t"
        )
        status, _, body = call(f"/api/machine-rigs/measurements?id={config.id}")
        view = json.loads(body)
        assert status == 200 and view["history"] == [] and view["run"] is None
        assert {j["key"] for j in view["catalog"]} >= {"monitor.refresh", "tracker.accuracy"}
        status, _, body = call("/api/machine-rigs/measure", {"id": config.id, "measurements": []})
        assert status == 400 and b"at least one" in body
        assert call("/workspace_rig_measure.js")[0] == 200
        assert call("/workspace_rig_measure.css")[0] == 200


def test_a_deleted_first_config_takes_its_measurements_to_the_trash(tmp_path):
    space = Workspace(tmp_path / "state")
    try:
        # The first config sits in machine-rig/ itself (the 3.5.0 slot) when set up as 3.5.0 did.
        legacy = space.machine.folder / "rig-old.yaml"
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_bytes(RIG.read_bytes())
        first = space.machine.status()["configs"][0]
        assert first["legacy"]
        other = space.machine.create("new", RIG.read_text(encoding="utf-8"), origin={}, by="t")
        space.machine.set_default(other.id)
        (space.machine.folder / "measurements").mkdir()
        (space.machine.folder / "measurements/index.json").write_text("{}")
        removed = space.machine.delete(first["id"], None, by="t")
        assert (Path(removed["trash"]) / "measurements/index.json").is_file()
        assert not (space.machine.folder / "measurements").exists()
    finally:
        space.close()
