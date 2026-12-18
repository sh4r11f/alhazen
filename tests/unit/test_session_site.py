"""The session's recording site: validation, the RF-map source, the last-used
rule, a task's requirement, the clipping helper, and where it is written
(session.json, the snapshot, the launch record, History, the export).

No rig: sessions run on the simulated display, headless.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pytest
import yaml
from pydantic import ValidationError
from test_builder import Params, build
from test_export_deidentified import write_run

from alhazen.analysis.export import (
    PATH_REMOVED,
    ExportOptions,
    _modes_are_private,
    export_deidentified,
)
from alhazen.cli.capabilities import CAPABILITIES
from alhazen.cli.site import add_site_arguments, last_site, settle_site
from alhazen.config.models import MonitorConfig
from alhazen.config.site import Site, SiteSource
from alhazen.core.events import EventSchema
from alhazen.core.trial import outcomes as make_outcomes
from alhazen.data.paths import find_runs
from alhazen.devices.reward import SimulatedReward
from alhazen.display.screen import Screen
from alhazen.errors import ConfigError, DataError
from alhazen.neural.rf_site import (
    read_rfmap_result,
    rf_center_dva,
    site_from_rfmap,
    write_rfmap_result,
)
from alhazen.neural.rfmap import ProbeGrid, RFAccumulator
from alhazen.task.plan import TrialPlan
from alhazen.task.site import place_site, require_site
from alhazen.task.task import Task
from support import COMPLETED, RunForFrames

SITE = Site(rf_center_dva=(-3.5, 2.0), rf_size_dva=4.0, area="V4", note="chamber left")
RECORD = {
    "rf_center_dva": [-3.5, 2.0],
    "rf_size_dva": 4.0,
    "area": "V4",
    "note": "chamber left",
    "source": "operator",
}


def site_args(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    add_site_arguments(parser)
    return parser.parse_args(list(argv))


def rfmap_file(tmp_path: Path) -> Path:
    """An RF-map result whose channel 0 fires at (2, -1) and channel 1 at
    (-2, 1), twice as much."""
    grid = ProbeGrid.from_extent(4, 4, 8.0, 8.0)
    acc = RFAccumulator(grid, 2, 0.1)
    for row in range(4):
        for col in range(4):
            x, y = grid.cell_center_dva(col, row)
            counts = np.array([10 if (x, y) == (1.0, -1.0) else 0, 0])
            counts[1] = 20 if (x, y) == (-1.0, 1.0) else 0
            acc.add_flash(col, row, counts)
    return write_rfmap_result(acc, tmp_path / "rfmap.json")


def write_card(root: Path, subject: str, session: int, site: dict | None, created: str) -> Path:
    run_dir = root / "v0.1.0" / f"sub-{subject}" / f"ses-{session:03d}" / "run-01_task-demo"
    run_dir.mkdir(parents=True)
    card = {"schema_version": 1, "created": created, "subject": {"id": subject}}
    if site is not None:
        card["site"] = site
    (run_dir / "session.json").write_text(json.dumps(card), encoding="utf-8")
    return run_dir


class TestValidation:
    def test_a_site_is_written_as_its_fields(self):
        assert SITE.as_json() == RECORD
        assert Site.from_json(RECORD) == SITE
        assert Site.from_json(json.loads(json.dumps(SITE.as_json()))) == SITE

    def test_area_and_note_are_optional_and_trimmed(self):
        site = Site(rf_center_dva=(0, 0), rf_size_dva=1, area="  V1 ", note="\n")
        assert (site.area, site.note, site.source.kind) == ("V1", "", "operator")

    @pytest.mark.parametrize(
        "fields, match",
        [
            ({"rf_size_dva": 0}, "greater than 0"),
            ({"rf_size_dva": -2}, "greater than 0"),
            ({"rf_size_dva": float("nan")}, "greater than 0"),
            ({"rf_center_dva": (float("inf"), 0)}, "two finite numbers"),
            ({"rf_center_dva": (1,)}, "rf_center_dva"),
            ({"rf_center_dva": (1, 2, 3)}, "rf_center_dva"),
            ({"area": "x" * 81}, "one line of at most 80"),
            ({"area": "V4\nV2"}, "one line"),
            ({"note": "x" * 501}, "at most 500"),
            ({"note": "a\x00b"}, "control characters"),
            ({"depth_um": 1200}, "Extra inputs"),
        ],
    )
    def test_what_is_refused(self, fields, match):
        with pytest.raises(ValidationError, match=match):
            Site(**{"rf_center_dva": (1.0, 1.0), "rf_size_dva": 2.0, **fields})

    def test_an_rfmap_source_needs_its_file_and_checksum(self):
        with pytest.raises(ValidationError, match="path and its SHA-256"):
            SiteSource(kind="rfmap", path="map.json")
        with pytest.raises(ValidationError, match="names no file"):
            SiteSource(kind="operator", path="map.json")
        assert SiteSource(kind="rfmap", path="map.json", sha256="a" * 64).channel is None

    def test_a_record_that_is_not_a_site_is_refused(self):
        for bad in (None, "V4", {"rf_size_dva": 2}, {**RECORD, "source": "guess"}):
            with pytest.raises(ValueError):
                Site.from_json(bad)


class TestFromAnRfMap:
    def test_the_centre_is_the_rfmap_estimate(self, tmp_path):
        path = rfmap_file(tmp_path)
        accumulator, digest = read_rfmap_result(path)
        assert rf_center_dva(accumulator, 0) == accumulator.centroid_dva(0) == (1.0, -1.0)
        site = site_from_rfmap(path, rf_size_dva=3.0, channel=0, area="V4")
        assert site.rf_center_dva == (1.0, -1.0) and site.rf_size_dva == 3.0
        assert site.as_json()["source"] == {"rfmap": str(path), "sha256": digest, "channel": 0}
        import hashlib

        assert digest == hashlib.sha256(path.read_bytes()).hexdigest()

    def test_without_a_channel_the_channels_are_pooled(self, tmp_path):
        site = site_from_rfmap(rfmap_file(tmp_path), rf_size_dva=3.0)
        # 10 spikes at (1, -1), 20 at (-1, 1): the pooled map's centroid.
        assert site.rf_center_dva == pytest.approx((-1 / 3, 1 / 3))
        assert site.source.channel is None

    def test_what_cannot_give_a_centre(self, tmp_path):
        path = rfmap_file(tmp_path)
        with pytest.raises(DataError, match="outside the RF map"):
            site_from_rfmap(path, rf_size_dva=3.0, channel=9)
        empty = write_rfmap_result(
            RFAccumulator(ProbeGrid.from_extent(2, 2, 4, 4), 1, 0.1), tmp_path / "empty.json"
        )
        with pytest.raises(DataError, match="no centre to estimate"):
            site_from_rfmap(empty, rf_size_dva=3.0)
        (tmp_path / "other.json").write_text('{"schema": "something-else"}')
        with pytest.raises(DataError, match="not an RF-map result"):
            site_from_rfmap(tmp_path / "other.json", rf_size_dva=3.0)
        with pytest.raises(DataError, match="cannot read"):
            site_from_rfmap(tmp_path / "absent.json", rf_size_dva=3.0)
        with pytest.raises(DataError, match="greater than 0"):
            site_from_rfmap(path, rf_size_dva=0.0, channel=0)


class TestTheLastUsedRule:
    """The last site of the same subject is shown and never applied
    silently: the operator confirms it (--site-last) or types another."""

    def root(self, tmp_path) -> Path:
        root = tmp_path / "data"
        write_card(root, "m1", 1, RECORD, "2026-01-05T10:00:00+00:00")
        write_card(root, "m1", 2, {**RECORD, "rf_size_dva": 5.0}, "2026-01-06T10:00:00+00:00")
        write_card(root, "m1", 3, None, "2026-01-07T10:00:00+00:00")  # no site that day
        write_card(root, "m2", 1, {**RECORD, "area": "MT"}, "2026-01-08T10:00:00+00:00")
        return root

    def test_the_newest_site_of_that_subject_is_found(self, tmp_path):
        root = self.root(tmp_path)
        found = last_site(root, "m1")
        assert found is not None and found.site.rf_size_dva == 5.0 and found.session == 2
        assert last_site(root, "m2").site.area == "MT"
        assert last_site(root, "m3") is None and last_site(tmp_path / "nowhere", "m1") is None

    def test_a_rehearsals_site_counts_and_an_unreadable_card_does_not(self, tmp_path):
        root = self.root(tmp_path)
        rehearsal = tmp_path / "data-rehearsal"
        write_card(rehearsal, "m1", 9, {**RECORD, "area": "V2"}, "2026-02-01T10:00:00+00:00")
        broken = write_card(root, "m1", 10, RECORD, "2026-03-01T10:00:00+00:00")
        (broken / "session.json").write_text("{not json")
        bad = write_card(root, "m1", 11, {"rf_size_dva": -1}, "2026-03-02T10:00:00+00:00")
        assert bad.is_dir()
        assert last_site(root, "m1").site.area == "V2"

    def test_given_nothing_the_last_site_is_shown_and_not_applied(self, tmp_path):
        site, line = settle_site(site_args(), self.root(tmp_path), "m1")
        assert site is None
        assert "last site: sub-m1 ses-002" in line and "diameter 5 dva" in line
        assert "Not applied" in line and "--site-last" in line

    def test_a_subject_with_no_site_gets_no_line(self, tmp_path):
        assert settle_site(site_args(), self.root(tmp_path), "m3") == (None, None)

    def test_site_last_is_the_confirmation(self, tmp_path):
        site, line = settle_site(site_args("--site-last"), self.root(tmp_path), "m1")
        assert site is not None and site.rf_size_dva == 5.0 and site.area == "V4"
        assert line.startswith("site (confirmed from sub-m1 ses-002")

    def test_site_last_with_nothing_to_confirm_is_refused(self, tmp_path):
        with pytest.raises(ValueError, match="no earlier session of sub-m3"):
            settle_site(site_args("--site-last"), self.root(tmp_path), "m3")

    def test_site_last_cannot_be_mixed_with_a_typed_site(self, tmp_path):
        args = site_args("--site-last", "--site-rf-size", "3")
        with pytest.raises(ValueError, match="give it\n?\\s*alone|give it alone"):
            settle_site(args, self.root(tmp_path), "m1")

    def test_a_typed_site_wins_and_the_last_one_is_printed_beside_it(self, tmp_path):
        args = site_args(
            "--site-rf-center", "-2", "1.5", "--site-rf-size", "3", "--site-area", "V4"
        )
        site, line = settle_site(args, self.root(tmp_path), "m1")
        assert site.as_json() == {
            "rf_center_dva": [-2.0, 1.5],
            "rf_size_dva": 3.0,
            "area": "V4",
            "note": "",
            "source": "operator",
        }
        assert line.splitlines()[0].startswith("site: RF centre (-2, 1.5) dva, diameter 3 dva")
        assert "last site was sub-m1 ses-002" in line.splitlines()[1]

    def test_the_centre_from_an_rfmap(self, tmp_path):
        path = rfmap_file(tmp_path)
        args = site_args(
            "--site-rfmap", str(path), "--site-rfmap-channel", "0", "--site-rf-size", "3"
        )
        site, _ = settle_site(args, tmp_path / "data", "m1")
        assert site.rf_center_dva == (1.0, -1.0) and site.source.path == str(path)

    @pytest.mark.parametrize(
        "argv, match",
        [
            (["--site-rf-center", "1", "2"], "needs --site-rf-size"),
            (["--site-rf-size", "3"], "needs --site-rf-center"),
            (["--site-area", "V4"], "needs --site-rf-size"),
            (["--site-rf-center", "1", "2", "--site-rf-size", "0"], "greater than 0"),
            (["--site-rf-size", "3", "--site-rfmap-channel", "1"], "needs --site-rfmap"),
            (
                ["--site-rf-size", "3", "--site-rf-center", "1", "2", "--site-rfmap", "x.json"],
                "one way",
            ),
            (["--site-rf-size", "3", "--site-rfmap", "absent.json"], "cannot read"),
        ],
    )
    def test_options_that_do_not_make_a_site(self, tmp_path, argv, match):
        with pytest.raises(ValueError, match=match):
            settle_site(site_args(*argv), tmp_path / "data", "m1")


class TestPlacement:
    SCREEN = Screen.from_monitor(
        MonitorConfig(
            width_px=1920, height_px=1080, width_cm=53.0, distance_cm=57.0, refresh_rate_hz=60
        )
    )

    def half(self) -> tuple[float, float]:
        return (
            self.SCREEN.px2deg(self.SCREEN.width_px / 2),
            self.SCREEN.px2deg(self.SCREEN.height_px / 2),
        )

    def test_a_site_inside_the_screen_is_as_given(self):
        placed = place_site(SITE, self.SCREEN)
        assert placed.center_dva == (-3.5, 2.0) and placed.size_dva == 4.0 and not placed.clipped

    def test_a_field_past_an_edge_keeps_its_centre_and_is_clipped(self):
        half_w, half_h = self.half()
        site = Site(rf_center_dva=(0.0, half_h - 1.0), rf_size_dva=6.0)
        placed = place_site(site, self.SCREEN)
        assert placed.center_dva == (0.0, half_h - 1.0) and placed.clipped
        assert placed.size_dva == pytest.approx(2.0)
        left = place_site(Site(rf_center_dva=(-(half_w - 0.5), 0.0), rf_size_dva=6.0), self.SCREEN)
        assert left.size_dva == pytest.approx(1.0)

    @pytest.mark.parametrize("center", [(40.0, 0.0), (0.0, -30.0), (-40.0, 30.0)])
    def test_a_centre_off_the_screen_is_a_clear_error(self, center):
        with pytest.raises(ConfigError, match=r"off the screen, which reaches ±\d+\.\d+ dva"):
            place_site(Site(rf_center_dva=center, rf_size_dva=2.0), self.SCREEN)

    def test_a_centre_on_the_edge_is_off_the_screen(self):
        half_w, _ = self.half()
        with pytest.raises(ConfigError, match="off the screen"):
            place_site(Site(rf_center_dva=(half_w, 0.0), rf_size_dva=2.0), self.SCREEN)

    def test_too_little_left_for_the_task(self):
        _, half_h = self.half()
        site = Site(rf_center_dva=(0.0, half_h - 0.25), rf_size_dva=6.0)
        with pytest.raises(ConfigError, match="the task needs 2 dva"):
            place_site(site, self.SCREEN, min_size_dva=2.0)
        assert place_site(site, self.SCREEN, min_size_dva=0.4).clipped


def site_task(required: bool, seen: list):
    class SiteTask(Task):
        name = "site-check"
        events = EventSchema(())
        outcomes = make_outcomes(COMPLETED=dict(completed=True, success=True))
        params_model = Params
        requires_site = required

        def build_trial(self, setup):
            seen.append(setup.site)
            return TrialPlan(phases=[RunForFrames(1, COMPLETED)])

    return SiteTask(Params())


def built_files(tmp_path: Path) -> set[str]:
    return {p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()}


def strip_volatile(card: dict) -> dict:
    return {
        k: v
        for k, v in card.items()
        if k not in ("created", "started", "ended", "environment", "alhazen")
    }


class TestTasksAndTheSession:
    def run(self, tmp_path, **kwargs):
        runner = build(tmp_path, EventSchema(()), **kwargs)
        runner.run()
        (run,) = find_runs(tmp_path)
        card = json.loads((run.path / "session.json").read_text())
        snapshot = yaml.safe_load((run.path / "config_snapshot.yaml").read_text())
        return run.path, card, snapshot

    def test_a_task_reads_the_site_from_its_setup(self, tmp_path):
        seen: list = []
        self.run(tmp_path, site=SITE, build_trial=lambda s: seen.append(s.site) or _one_frame())
        assert seen == [SITE]

    def test_no_site_is_none(self, tmp_path):
        seen: list = []
        self.run(tmp_path, build_trial=lambda s: seen.append(s.site) or _one_frame())
        assert seen == [None]

    def test_it_is_saved_in_session_json_the_snapshot_and_the_log(self, tmp_path):
        run_dir, card, snapshot = self.run(tmp_path, site=SITE)
        assert card["site"] == RECORD and snapshot["site"] == RECORD
        assert list(snapshot)[:3] == ["config", "provenance", "command"]
        (log,) = run_dir.glob("*session.log")
        assert "site: RF centre (-3.5, 2) dva, diameter 4 dva; area V4" in log.read_text()

    def test_a_session_without_a_site_writes_what_it_always_wrote(self, tmp_path):
        """Opt-in: no ``site`` key anywhere, the same files, and the same
        card as the one a session with a site writes minus that key."""
        without, card, snapshot = self.run(tmp_path / "a")
        assert "site" not in card and list(snapshot) == ["config", "provenance", "command"]
        (log,) = without.glob("*session.log")
        assert "site:" not in log.read_text()
        _, with_site, with_snapshot = self.run(tmp_path / "b", site=SITE)
        assert built_files(tmp_path / "a") == built_files(tmp_path / "b")
        assert [k for k in with_site if k not in card] == ["site"]
        with_site.pop("site")
        assert list(with_site) == list(card)
        assert strip_volatile(with_site) == strip_volatile(card)
        for config in (with_snapshot["config"], snapshot["config"]):
            config["rig"].pop("data_root")
        assert with_snapshot["config"] == snapshot["config"]

    def test_a_task_that_requires_a_site_is_refused_before_anything_is_written(self, tmp_path):
        seen: list = []
        with pytest.raises(ConfigError) as refused:
            build(tmp_path, EventSchema(()), task=site_task(True, seen), task_params=None)
        message = str(refused.value)
        assert "task 'site-check' needs the session's recording site" in message
        assert "--site-rf-center X Y --site-rf-size DIAMETER" in message
        assert "--site-last" in message and "Run page" in message
        assert list(tmp_path.iterdir()) == [], "nothing was written"
        assert seen == []

    def test_a_task_that_requires_a_site_runs_with_one(self, tmp_path):
        seen: list = []
        task = site_task(True, seen)
        self.run(tmp_path, task=task, build_trial=task.build_trial, task_params=None, site=SITE)
        assert seen == [SITE]

    def test_a_task_that_does_not_require_one_runs_without(self, tmp_path):
        seen: list = []
        task = site_task(False, seen)
        self.run(tmp_path, task=task, build_trial=task.build_trial, task_params=None)
        assert seen == [None]

    def test_requires_site_is_a_bool(self):
        with pytest.raises(TypeError, match="requires_site"):

            class Wrong(Task):
                name = "wrong"
                events = EventSchema(())
                outcomes = make_outcomes(DONE=dict(completed=True, success=True))
                params_model = Params
                requires_site = "yes"

    def test_require_site_passes_a_site_through(self):
        assert require_site(SITE, "x") is SITE

    @pytest.mark.parametrize("kind", ["monkey", "human"])
    def test_monkey_and_human_sessions_both_take_one(self, tmp_path, kind):
        from alhazen.config.models import Model

        class KindParams(Model):
            subject_kind: str = kind

        paid = {"reward": SimulatedReward()} if kind == "monkey" else {}
        _, card, _ = self.run(tmp_path, site=SITE, task_params=KindParams(), **paid)
        assert card["subject_kind"] == kind and card["site"] == RECORD


def _one_frame() -> TrialPlan:
    return TrialPlan(phases=[RunForFrames(1, COMPLETED)])


class TestTheCommandLine:
    def start(self, tmp_path, argv, monkeypatch):
        """run.py's entry point up to the builder, stopped there."""
        from test_cli_modes import rig_file

        import alhazen.modes.session as session_module
        from alhazen.cli.modes import run_experiment

        seen: dict = {}

        def stop(mode, **kwargs):
            seen.update(kwargs, mode=mode)
            raise ConfigError("stopped by the test")

        monkeypatch.setattr(session_module, "build_mode_session", stop)
        task = type(site_task(False, []))
        code = run_experiment(
            task_class=task,
            default_rig=rig_file(tmp_path),
            argv=["--task", "site-check", "--mode", "simulate", "--headless", *argv],
        )
        return code, seen

    def test_the_site_reaches_the_session(self, tmp_path, monkeypatch, capsys):
        argv = ["--site-rf-center", "-3.5", "2", "--site-rf-size", "4", "--site-area", "V4"]
        code, seen = self.start(tmp_path, argv, monkeypatch)
        assert code == 1  # the stop above
        assert seen["site"].as_json() == {**RECORD, "note": ""}
        assert "site: RF centre (-3.5, 2) dva" in capsys.readouterr().out

    def test_no_site_passes_none(self, tmp_path, monkeypatch):
        _, seen = self.start(tmp_path, [], monkeypatch)
        assert "site" not in seen

    def test_the_last_site_is_printed_and_not_passed(self, tmp_path, monkeypatch, capsys):
        write_card(tmp_path / "data-rehearsal", "sim", 1, RECORD, "2026-01-05T10:00:00+00:00")
        _, seen = self.start(tmp_path, [], monkeypatch)
        assert "site" not in seen
        out = capsys.readouterr().out
        assert "last site: sub-sim ses-001" in out and "Not applied" in out

    def test_site_last_passes_it(self, tmp_path, monkeypatch, capsys):
        write_card(tmp_path / "data-rehearsal", "sim", 1, RECORD, "2026-01-05T10:00:00+00:00")
        _, seen = self.start(tmp_path, ["--site-last"], monkeypatch)
        assert seen["site"] == SITE
        assert "site (confirmed from sub-sim ses-001" in capsys.readouterr().out

    def test_a_bad_site_is_a_usage_error_before_the_build(self, tmp_path, monkeypatch, capsys):
        code, seen = self.start(tmp_path, ["--site-rf-size", "3"], monkeypatch)
        assert code == 2 and seen == {}
        assert "INVALID" in capsys.readouterr().err

    def test_a_required_site_refuses_the_real_build(self, tmp_path, capsys):
        from test_cli_modes import rig_file

        from alhazen.cli.modes import run_experiment

        code = run_experiment(
            task_class=type(site_task(True, [])),
            default_rig=rig_file(tmp_path),
            argv=["--task", "site-check", "--mode", "simulate", "--headless"],
        )
        err = capsys.readouterr().err
        assert code == 1 and "CANNOT RUN" in err and "--site-rf-center X Y" in err
        assert not (tmp_path / "data").exists() and not (tmp_path / "data-rehearsal").exists()

    def test_the_capability_is_declared(self):
        assert "session-site" in CAPABILITIES


class TestTheExport:
    def root(self, tmp_path, site) -> Path:
        root = tmp_path / "lab" / "data"
        run_dir = write_run(root, "ab07")
        card = json.loads((run_dir / "session.json").read_text())
        card.pop("a_key_from_the_future")
        snapshot = yaml.safe_load((run_dir / "config_snapshot.yaml").read_text())
        if site is not None:
            card["site"] = snapshot["site"] = site
        (run_dir / "session.json").write_text(json.dumps(card))
        (run_dir / "config_snapshot.yaml").write_text(yaml.safe_dump(snapshot))
        from alhazen.data.manifest import write_manifest

        write_manifest(run_dir, run_dir / "manifest.yaml", experiment_version="0.5.0")
        (root / "participants.tsv").write_text(
            "participant_id\tinitials\tage\tsex\nsub-ab07\tQZ\t23.5\tfemale\n"
        )
        return root

    def exported(self, tmp_path, site):
        out = tmp_path / "share" / "export"
        # Where file modes cannot be checked (Windows) an export must be told the
        # folders are private, as a person exporting there has to say.
        options = ExportOptions(accept_unverified_permissions=not _modes_are_private())
        report = export_deidentified(self.root(tmp_path, site), out, options=options)
        (run,) = find_runs(out)
        card = json.loads((run.path / "session.json").read_text())
        snapshot = yaml.safe_load((run.path / "config_snapshot.yaml").read_text())
        return report, card, snapshot

    def test_the_site_is_exported_without_its_note(self, tmp_path):
        report, card, snapshot = self.exported(tmp_path, RECORD)
        expected = {**RECORD, "note": None}
        assert card["site"] == expected and snapshot["site"] == expected
        assert "site" not in report.dropped_card_keys

    def test_an_rfmap_source_keeps_its_checksum_and_not_its_path(self, tmp_path):
        source = {"rfmap": str(tmp_path / "lab" / "maps" / "today.json"), "sha256": "b" * 64}
        _, card, snapshot = self.exported(tmp_path, {**RECORD, "source": {**source, "channel": 3}})
        kept = {"rfmap": PATH_REMOVED, "sha256": "b" * 64, "channel": 3}
        assert card["site"]["source"] == kept and snapshot["site"]["source"] == kept

    def test_a_session_without_a_site_exports_none(self, tmp_path):
        _, card, snapshot = self.exported(tmp_path, None)
        assert "site" not in card and "site" not in snapshot


# ----------------------------------------------------------------------
# The dashboard: the Run page's launch, the launch record and History
# ----------------------------------------------------------------------

SITE_RUN_PY = r"""
import json, sys
from pathlib import Path
argv = sys.argv[1:]
print(json.dumps(argv), flush=True)
root = Path.cwd() / "data-rehearsal" / "v0.1.0" / "sub-007" / "ses-001" / "run-01_task-demo"
root.mkdir(parents=True)
card = {"schema_version": 1, "task": "demo", "mode": "test", "date": "20261007",
        "subject": {"id": "007", "initials": "HD"}}
if "--site-rf-center" in argv:
    at = argv.index("--site-rf-center")
    card["site"] = {
        "rf_center_dva": [float(argv[at + 1]), float(argv[at + 2])],
        "rf_size_dva": float(argv[argv.index("--site-rf-size") + 1]),
        "area": argv[argv.index("--site-area") + 1] if "--site-area" in argv else "",
        "note": argv[argv.index("--site-note") + 1] if "--site-note" in argv else "",
        "source": "operator"}
(root / "session.json").write_text(json.dumps(card), encoding="utf-8")
print("experiment: demo 0.1.0 — filed under v0.1.0/ (version from pyproject.toml)")
print("running demo: sub-007 ses-001 run-01", flush=True)
print(f"session complete — data under {(Path.cwd() / 'data-rehearsal').resolve()}")
"""

TYPED = {"rf_center_dva": [-3.5, 2], "rf_size_dva": 4, "area": "V4", "note": "chamber left"}


class TestTheDashboard:
    @pytest.fixture
    def workspace(self, tmp_path, monkeypatch):
        from tests.unit import test_workspace as base

        yield from base.workspace.__wrapped__(tmp_path, monkeypatch)

    def request(self, workspace, **overrides):
        from tests.unit.test_workspace import request_for

        return request_for(workspace, mode="test", subject="007", initials="HD", **overrides)

    @staticmethod
    def manage(workspace):
        from alhazen.cli.dashboard import DashboardServer

        server = DashboardServer(workspace)
        try:
            return server.manage
        finally:
            server.server_close()

    def project(self, workspace, capabilities=("session-site",)):
        project = workspace.project(workspace.projects[0]["id"])
        project["capabilities"] = list(capabilities) if capabilities is not None else None
        return project

    def test_the_site_is_sent_as_the_runners_own_flags(self, workspace):
        from alhazen.cli.main import add_mode_arguments

        self.project(workspace)
        command = workspace._command(
            self.request(workspace, site=TYPED), workspace.directory / "job"
        )
        parser = argparse.ArgumentParser()
        add_mode_arguments(parser)
        args = parser.parse_args(command[3:])
        assert args.site_rf_center == [-3.5, 2.0] and args.site_rf_size == 4.0
        assert (args.site_area, args.site_note) == ("V4", "chamber left")
        assert not args.site_last and args.site_rfmap is None
        site, _ = settle_site(args, workspace.directory / "nowhere", "007")
        assert site == SITE

    def test_a_launch_without_a_site_sends_none(self, workspace):
        self.project(workspace)
        command = workspace._command(self.request(workspace), workspace.directory / "job")
        assert not [token for token in command if token.startswith("--site")]

    def test_the_last_site_is_never_sent_on_its_own(self, workspace):
        """The server takes the site from the request only: an earlier
        session's site in the data folder changes nothing it sends."""
        project = self.project(workspace)
        write_card(
            Path(project["path"]) / "data-rehearsal", "007", 1, RECORD, "2026-01-05T10:00:00+00:00"
        )
        command = workspace._command(self.request(workspace), workspace.directory / "job")
        assert not [token for token in command if token.startswith("--site")]

    @pytest.mark.parametrize("capabilities", [(), None])
    def test_an_alhazen_that_takes_no_site_refuses_the_launch(self, workspace, capabilities):
        self.project(workspace, capabilities)
        with pytest.raises(ValueError, match="does not take a recording site"):
            workspace._command(self.request(workspace, site=TYPED), workspace.directory / "job")

    def test_a_site_that_is_not_one_refuses_the_launch(self, workspace):
        self.project(workspace)
        for bad in ({**TYPED, "rf_size_dva": 0}, {"area": "V4"}, {**TYPED, "depth": 1}):
            with pytest.raises(ValueError, match="The recording site is not valid"):
                workspace._command(self.request(workspace, site=bad), workspace.directory / "job")

    def test_a_mode_without_trials_takes_no_site(self, workspace):
        from tests.unit.test_workspace import request_for

        self.project(workspace)
        with pytest.raises(ValueError, match="mode that runs trials"):
            workspace._command(
                request_for(workspace, mode="demo", site=TYPED), workspace.directory / "job"
            )

    def test_site_flags_cannot_be_typed_as_extra_arguments(self, workspace):
        self.project(workspace)
        request = self.request(workspace, extra_args="--site-rf-size 3")
        with pytest.raises(ValueError, match="--site-rf-size is set from the dashboard"):
            workspace._command(request, workspace.directory / "job")

    def test_the_project_says_whether_it_takes_a_site(self, workspace):
        from alhazen.cli.workspace import takes_site

        assert takes_site(self.project(workspace)) is True
        assert takes_site(self.project(workspace, ())) is False
        assert takes_site(self.project(workspace, None)) is None
        project = self.project(workspace)
        assert workspace.describe(project["id"])["takes_site"] is True

    def test_the_launch_snapshot_and_history_hold_the_site(self, workspace):
        from tests.unit.test_workspace_manage import finish

        project = self.project(workspace)
        key = project["id"]
        (Path(project["path"]) / "run.py").write_text(SITE_RUN_PY, encoding="utf-8")
        run = finish(workspace, workspace.start(self.request(workspace, site=TYPED)))
        assert run["status"] == "completed", run["log"]
        directory = workspace.directory / "runs" / run["id"]
        launch = json.loads((directory / "launch.json").read_text())
        assert launch["site"] == RECORD
        assert json.loads((directory / "run.json").read_text())["site"] == RECORD
        history = self.manage(workspace).history(key)
        (listed,) = history["launches"]
        assert listed["site"] == RECORD
        (session,) = history["sessions"]
        assert session["site"] == RECORD and session["launch"] == run["id"]

    def test_a_launch_without_a_site_records_no_site_key(self, workspace):
        from tests.unit.test_workspace_manage import finish

        project = self.project(workspace)
        (Path(project["path"]) / "run.py").write_text(SITE_RUN_PY, encoding="utf-8")
        run = finish(workspace, workspace.start(self.request(workspace)))
        directory = workspace.directory / "runs" / run["id"]
        assert "site" not in json.loads((directory / "launch.json").read_text())
        assert "site" not in json.loads((directory / "run.json").read_text())
        history = self.manage(workspace).history(project["id"])
        assert history["launches"][0]["site"] is None
        assert history["sessions"][0]["site"] is None
