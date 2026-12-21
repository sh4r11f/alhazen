"""The routes no control of the page calls: the server answers them all the
same, so each is asked here and its answer checked against the files."""

from __future__ import annotations

import hashlib
import urllib.error
from pathlib import Path
from urllib.parse import quote

import pytest
from dashboard_e2e import Dashboard, Page, Refused, read_yaml
from test_e2e_sessions import launch, put, setup


def of(dashboard: Dashboard) -> tuple[str, Path]:
    project = dashboard.project("audit_scaffold")
    return project["id"], Path(project["path"])


def test_the_icon_and_a_calibration_picture_are_served(dashboard: Dashboard) -> None:
    pid, _ = of(dashboard)
    icon, _ = dashboard.raw("/favicon.svg")
    assert b"<svg" in icon
    offered = dashboard.project("audit_scaffold")["calibration_targets"]["images"]
    picture, _ = dashboard.raw(f"/calibration-picture?project={pid}&name={offered[0]}")
    assert picture.startswith(b"\x89PNG")
    # Only a name the experiment's alhazen listed, never a path.
    with pytest.raises(Exception) as refused:
        dashboard.raw(f"/calibration-picture?project={pid}&name=..%5C..%5Cpyproject")
    assert getattr(refused.value, "code", None) == 404


def test_a_rig_is_read_as_it_would_run(dashboard: Dashboard) -> None:
    pid, _ = of(dashboard)
    rig = dashboard.get(f"/api/rig?project={pid}&rig=alhazen/mac")
    assert rig["name"] == "mac" and rig["source"] == "alhazen"
    assert rig["values"]["monitor"]["distance_cm"] == 45.0
    with pytest.raises(Refused):
        dashboard.get(f"/api/rig?project={pid}&rig=alhazen/no-such-rig")


def test_the_runs_of_a_data_folder_and_what_a_subject_was_shown(
    page: Page, dashboard: Dashboard
) -> None:
    pid, _ = of(dashboard)
    setup(page, dashboard, "simulate")
    put(page, "usubject", "u01")
    put(page, "uinitials", "AB")
    put(page, "trials", "1")
    assert dashboard.wait_run(launch(page, dashboard)["id"])["status"] == "completed"
    roots = dashboard.get(f"/api/data/roots?project={pid}")["roots"]
    assert roots, "the scaffold has no data folder"
    held = 0
    for root in roots:
        answer = dashboard.get(f"/api/data/runs?project={pid}&root={root['id']}")
        held += len(answer["runs"])
        shown = dashboard.get(f"/api/data/exposure?project={pid}&root={root['id']}&subject=u01")
        # The scaffold shows no pictures: no ledger, no rows, and the answer says so.
        assert shown["subject"] == "u01" and shown["items"] == []
        assert shown["exists"] is Path(shown["ledger"]).exists() and shown["n_presentations"] == 0
    assert held >= 1
    # A file of a run is served as a download; a name outside the run folder is refused.
    root = next(
        r for r in roots if dashboard.get(f"/api/data/runs?project={pid}&root={r['id']}")["runs"]
    )
    run = dashboard.get(f"/api/data/runs?project={pid}&root={root['id']}")["runs"][0]
    at = f"/data/download?project={pid}&root={root['id']}&run={quote(run['id'], safe='')}"
    data, headers = dashboard.raw(at + "&name=manifest.yaml")
    held_file = next(Path(root["path"]).rglob("manifest.yaml"))
    assert hashlib.sha256(data).digest() in {
        hashlib.sha256(m.read_bytes()).digest() for m in Path(root["path"]).rglob("manifest.yaml")
    }, held_file
    assert headers["Content-Disposition"].endswith("''manifest.yaml")
    assert headers["Content-Disposition"].startswith("attachment")
    for name in ("..%2F..%2Fpyproject.toml", "no-such-file.csv"):
        with pytest.raises(urllib.error.HTTPError) as gone:
            dashboard.raw(f"{at}&name={name}")
        assert gone.value.code in (400, 404), gone.value.code
    with pytest.raises(Refused) as refused:
        dashboard.get(f"/api/data/exposure?project={pid}&root={roots[0]['id']}&subject=")
    assert "Choose a subject" in str(refused.value)
    assert dashboard.get("/api/upload/login")["state"] in ("disconnected", "connected")


def test_an_experiment_rig_file_is_read_checked_and_saved(dashboard: Dashboard) -> None:
    pid, folder = of(dashboard)
    shared = dashboard.get(f"/api/manage/rig-file?project={pid}&path=alhazen/mac")
    assert shared["editable"] is False and "monitor:" in shared["text"]
    name = "configs/rig-apitest.yaml"
    target = folder / "configs" / "rig-apitest.yaml"
    target.unlink(missing_ok=True)
    try:
        text = "extends: mac\nmonitor:\n  distance_cm: 57\n"
        # Nothing is written by a check, and a wrong value is said.
        dashboard.post("/api/manage/rig-check", {"project": pid, "text": text})
        assert not target.exists()
        with pytest.raises(Refused):
            dashboard.post(
                "/api/manage/rig-check", {"project": pid, "text": "monitor:\n  distance_cm: far\n"}
            )
        dashboard.post("/api/manage/rig-save", {"project": pid, "name": "apitest", "text": text})
        assert read_yaml(target)["monitor"]["distance_cm"] == 57
        # A new rig never lands on a file that is there.
        with pytest.raises(Refused):
            dashboard.post(
                "/api/manage/rig-save", {"project": pid, "name": "apitest", "text": text}
            )
        kept = dashboard.get(f"/api/manage/rig-file?project={pid}&path={quote(name)}")
        assert kept["editable"] is True
        assert kept["sha256"] == hashlib.sha256(target.read_bytes()).hexdigest()
        # A file changed since it was read is not written over.
        target.write_bytes(target.read_bytes().replace(b"57", b"58"))
        changed = text.replace("57", "60")
        with pytest.raises(Refused) as stale:
            dashboard.post(
                "/api/manage/rig-save",
                {"project": pid, "path": name, "sha256": kept["sha256"], "text": changed},
            )
        assert stale.value.status == 409, stale.value
        assert read_yaml(target)["monitor"]["distance_cm"] == 58
        now = hashlib.sha256(target.read_bytes()).hexdigest()
        dashboard.post(
            "/api/manage/rig-save", {"project": pid, "path": name, "sha256": now, "text": changed}
        )
        assert read_yaml(target)["monitor"]["distance_cm"] == 60
        assert not list(target.parent.glob("*.tmp"))
    finally:
        target.unlink(missing_ok=True)
