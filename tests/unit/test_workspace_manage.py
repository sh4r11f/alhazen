"""The management pages' API (workspace_manage.py) over real HTTP: people,
rig files, registration and history, with the server's own access checks."""

from __future__ import annotations

import json
import shutil
import sys
import threading
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlencode

import pytest
from tests.unit import test_workspace as base

from alhazen.cli.dashboard import DashboardServer
from alhazen.config.rigs import shared_rig_files

request_for = base.request_for
finish = base.finish
RIG = base.RIG


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    yield from base.workspace.__wrapped__(tmp_path, monkeypatch)


@pytest.fixture
def http(workspace):
    server = DashboardServer(workspace)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def call(path, body=None, headers=None, raw=False):
        conn = HTTPConnection("127.0.0.1", server.server_port, timeout=10)
        merged = {"X-Alhazen-Token": server.token, **(headers or {})}
        if body is not None:
            merged.setdefault("Content-Type", "application/json")
        conn.request(
            "POST" if body is not None else "GET",
            path,
            json.dumps(body) if body is not None else None,
            merged,
        )
        response = conn.getresponse()
        data = response.read()
        conn.close()
        if raw:
            return response.status, dict(response.getheaders()), data
        return response.status, json.loads(data) if data else None

    yield call, server
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def pid(workspace) -> str:
    return workspace.projects[0]["id"]


class TestPeople:
    def test_add_select_edit_and_conflict(self, http, workspace):
        call, _ = http
        key = pid(workspace)
        status, out = call(
            "/api/manage/people/experimenter-add",
            {"project": key, "fields": {"name": "Zoë Lee", "initials": "zl"}},
        )
        assert status == 200
        who = out["record"]
        assert [a["id"] for a in out["people"]["assigned"]] == [who["id"]]  # assigned by default
        status, out = call(
            "/api/manage/people/subject-add",
            {"project": key, "fields": {"code": "007", "initials": "HD"}},
        )
        subject = out["record"]
        assert out["people"]["subjects"][0]["used"] is False
        assert not out["people"]["export"]["pending"]
        assert Path(out["people"]["files"]["subjects"]).is_file()
        ok = call(
            "/api/manage/people/subject-update",
            {"project": key, "id": subject["id"], "revision": 1, "fields": {"notes": "a"}},
        )
        assert ok[0] == 200
        stale = call(
            "/api/manage/people/subject-update",
            {"project": key, "id": subject["id"], "revision": 1, "fields": {"notes": "b"}},
        )
        assert stale[0] == 409 and "changed elsewhere" in stale[1]["error"]
        status, people = call(f"/api/manage/people?project={key}")
        assert people["subjects"][0]["notes"] == "a"

    def test_age_and_sex_over_http(self, http, workspace):
        call, _ = http
        key = pid(workspace)
        status, out = call(
            "/api/manage/people/subject-add",
            {"project": key, "fields": {"code": "01", "age": "27", "sex": "female"}},
        )
        assert status == 200
        record = out["record"]
        assert (record["age"], record["sex"]) == ("27", "female") and record["age_recorded"]
        status, out = call(
            "/api/manage/people/subject-update",
            {"project": key, "id": record["id"], "revision": 1, "fields": {"age": "200"}},
        )
        assert status == 400 and "Age must be a number of years" in out["error"]
        status, people = call(f"/api/manage/people?project={key}")
        assert people["subjects"][0]["age"] == "27"

    def test_hostile_text_is_data(self, http, workspace):
        call, _ = http
        key = pid(workspace)
        assert (
            call(
                "/api/manage/people/subject-add", {"project": key, "fields": {"code": "<script>"}}
            )[0]
            == 400
        )
        hostile = '<img src=x onerror=alert(1)>\n=HYPERLINK("http://x")'
        status, out = call(
            "/api/manage/people/subject-add",
            {"project": key, "fields": {"code": "1", "notes": hostile}},
        )
        assert status == 200 and out["record"]["notes"] == hostile
        text = Path(out["people"]["files"]["subjects"]).read_text(encoding="utf-8-sig")
        assert "<img src=x onerror=alert(1)>" in text  # verbatim text, quoted as one cell

    def test_access_rules_hold_for_the_new_routes(self, http, workspace):
        call, server = http
        body = {"project": pid(workspace), "fields": {"name": "X"}}
        assert (
            call("/api/manage/people/experimenter-add", body, headers={"X-Alhazen-Token": "wrong"})[
                0
            ]
            == 403
        )
        assert (
            call(
                "/api/manage/people/experimenter-add",
                body,
                headers={"Origin": "http://evil.example"},
            )[0]
            == 403
        )
        assert (
            call(
                "/api/manage/people/experimenter-add", body, headers={"Content-Type": "text/plain"}
            )[0]
            == 400
        )
        assert call("/api/manage/nothing", {})[0] == 404
        assert call("/api/manage/people/nothing", {"project": pid(workspace)})[0] == 404
        assert call("/api/manage/people?project=unknown")[0] == 400
        assert workspace.people.experimenters() == []

    def test_participants_import_preview_then_apply(self, http, workspace):
        call, _ = http
        key = pid(workspace)
        data = Path(workspace.projects[0]["path"]) / "data"
        data.mkdir()
        (data / "participants.tsv").write_text(
            "participant_id\tinitials\tgroup\nsub-02\tAB\tx\nsub-01\tCD\ty\n", encoding="utf-8"
        )
        status, plan = call(f"/api/manage/participants-plan?project={key}")
        assert status == 200 and plan["counts"] == {"new": 2}
        status, out = call(
            "/api/manage/people/participants-apply", {"project": key, "digest": plan["digest"]}
        )
        assert status == 200 and out["record"]["applied"] == 2
        assert [s["code"] for s in out["people"]["subjects"]] == ["02", "01"]
        status, again = call(f"/api/manage/participants-plan?project={key}")
        assert again["counts"] == {"same": 2}
        stale = call(
            "/api/manage/people/participants-apply", {"project": key, "digest": plan["digest"]}
        )
        assert stale[0] == 409


class TestChosenFileImport:
    """POST /api/manage/csv-preview: the plan for a file the operator chose,
    in the shape GET /api/manage/csv-plan gives, then csv-apply with its text."""

    def subjects(self, call, key):
        return {s["code"]: s for s in call(f"/api/manage/people?project={key}")[1]["subjects"]}

    def test_a_plain_table_previews_then_applies(self, http, workspace):
        call, _ = http
        key = pid(workspace)
        fields = {"code": "007", "initials": "HD", "notes": "kept", "extra": [["hand", "left"]]}
        call("/api/manage/people/subject-add", {"project": key, "fields": fields})
        content = "participant_id,initials,age,sex\nsub-007,HD,31,female\n008,JK,24,male\n"
        body = {"project": key, "kind": "subjects", "name": "C:\\lab\\new.csv", "content": content}
        status, plan = call("/api/manage/csv-preview", body)
        assert status == 200
        exported = call(f"/api/manage/csv-plan?project={key}&kind=subjects")[1]
        assert set(plan) == set(exported)  # the same plan the exported-file path returns
        assert plan["path"] == "new.csv" and plan["counts"] == {"update": 1, "add": 1}
        update, add = plan["changes"]
        assert update["fields"] == {"age": "31", "sex": "female"}  # notes and extra untouched
        assert add["fields"]["code"] == "008" and add["line"] == 3
        assert set(self.subjects(call, key)) == {"007"}  # a preview writes nothing
        status, out = call("/api/manage/people/csv-apply", {**body, "digest": plan["digest"]})
        assert status == 200 and out["record"]["applied"] == 2
        now = self.subjects(call, key)
        assert (now["007"]["age"], now["007"]["notes"]) == ("31", "kept")
        assert now["007"]["extra"] == [["hand", "left"]]
        assert (now["008"]["initials"], now["008"]["sex"]) == ("JK", "male")
        again = call("/api/manage/csv-preview", body)[1]
        assert again["counts"] == {"unchanged": 2}

    def test_tabs_and_an_exported_copy_are_read_too(self, http, workspace):
        call, _ = http
        key = pid(workspace)
        out = call("/api/manage/people/subject-add", {"project": key, "fields": {"code": "1"}})[1]
        tsv = "participant_id\tinitials\n1\tAB\n"
        plan = call(
            "/api/manage/csv-preview",
            {"project": key, "kind": "subjects", "name": "p.tsv", "content": tsv},
        )[1]
        assert plan["changes"][0]["fields"] == {"initials": "AB"}
        copy = Path(out["people"]["files"]["subjects"]).read_text(encoding="utf-8-sig")
        plan = call(
            "/api/manage/csv-preview",
            {"project": key, "kind": "subjects", "name": "subjects.csv", "content": copy},
        )[1]
        assert plan["counts"] == {"unchanged": 1}

    def test_a_changed_file_or_bad_rows_are_refused(self, http, workspace):
        call, _ = http
        key = pid(workspace)
        body = {"project": key, "kind": "subjects", "name": "x.csv"}
        good = "participant_id,age\n5,30\n"
        plan = call("/api/manage/csv-preview", {**body, "content": good})[1]
        status, out = call(
            "/api/manage/people/csv-apply",
            {**body, "content": good + "6,31\n", "digest": plan["digest"]},
        )
        assert status == 409 and "preview again" in out["error"]
        bad = call("/api/manage/csv-preview", {**body, "content": "participant_id,age\n5,old\n"})[1]
        assert bad["counts"] == {"error": 1} and "Age" in bad["changes"][0]["reason"]
        status, out = call(
            "/api/manage/people/csv-apply",
            {**body, "content": "participant_id,age\n5,old\n", "digest": bad["digest"]},
        )
        assert status == 400 and "cannot be imported" in out["error"]
        assert self.subjects(call, key) == {}
        for content, why in (
            ("initials,age\nAB,3\n", "participant_id"),
            ("participant_id\n", "no rows"),
            ("x" * 1_000_001, "characters"),
        ):
            status, out = call("/api/manage/csv-preview", {**body, "content": content})
            assert status == 400 and why in out["error"]
        assert call("/api/manage/csv-preview", {**body, "content": 5})[0] == 400
        assert call("/api/manage/csv-preview", {**body, "kind": "rigs", "content": good})[0] == 400
        status, _ = call(
            "/api/manage/csv-preview", {**body, "content": good}, {"X-Alhazen-Token": "no"}
        )
        assert status == 403


class TestRigs:
    def test_a_new_rig_is_validated_and_never_overwrites(self, http, workspace):
        call, _ = http
        key = pid(workspace)
        root = Path(workspace.projects[0]["path"])
        text = RIG.read_text(encoding="utf-8")
        status, out = call("/api/manage/rig-save", {"project": key, "name": "bench", "text": text})
        assert status == 200 and out["path"] == "configs/rig-bench.yaml"
        assert (root / "configs/rig-bench.yaml").read_text(encoding="utf-8") == text
        assert "bench" in [r["name"] for r in workspace.describe(key)["rigs"]]
        again = call("/api/manage/rig-save", {"project": key, "name": "bench", "text": text})
        assert again[0] == 400 and "already has a rig" in again[1]["error"]
        for bad, words in [
            ("devices: [", "Not valid YAML"),
            ("- a\n- b\n", "mapping"),
            (text + "\nnot_a_setting: 1\n", "invalid config"),
        ]:
            status, out = call("/api/manage/rig-save", {"project": key, "name": "x", "text": bad})
            assert status == 400 and words in out["error"], out
        assert not (root / "configs/rig-x.yaml").exists()

    def test_editing_needs_the_text_that_was_opened(self, http, workspace):
        call, _ = http
        key = pid(workspace)
        root = Path(workspace.projects[0]["path"])
        status, opened = call(f"/api/manage/rig-file?project={key}&path=configs/rig-sim.yaml")
        assert status == 200 and opened["editable"]
        edited = opened["text"] + "\n# edited\n"
        ok = call(
            "/api/manage/rig-save",
            {
                "project": key,
                "path": "configs/rig-sim.yaml",
                "text": edited,
                "sha256": opened["sha256"],
            },
        )
        assert ok[0] == 200
        stale = call(
            "/api/manage/rig-save",
            {
                "project": key,
                "path": "configs/rig-sim.yaml",
                "text": opened["text"],
                "sha256": opened["sha256"],
            },
        )
        assert stale[0] == 409
        # Bytes, not read_text: the file must hold exactly the text that was
        # saved, and universal newlines would hide a CRLF file's \r.
        assert (root / "configs/rig-sim.yaml").read_bytes().decode("utf-8") == edited

    @pytest.mark.parametrize(
        "path",
        [
            "../outside/rig-a.yaml",
            "run.py",
            "configs/task.yaml",
            "configs/rig-sim_gamma.yaml",
            "/etc/passwd",
        ],
    )
    def test_only_the_experiments_rig_files(self, http, workspace, path):
        call, _ = http
        status, _ = call(f"/api/manage/rig-file?project={pid(workspace)}&path={path}")
        assert status in {400, 404}
        status, _ = call(
            "/api/manage/rig-save",
            {"project": pid(workspace), "path": path, "text": "a: 1", "sha256": "x"},
        )
        assert status in {400, 404}

    def test_a_local_override_of_a_shared_rig(self, http, workspace, monkeypatch):
        call, _ = http
        project = workspace.project(pid(workspace))
        shared = {name: str(path) for name, path in shared_rig_files().items()}
        monkeypatch.setitem(
            project, "shared_rigs", [{"name": n, "path": p} for n, p in shared.items()]
        )
        status, out = call(f"/api/manage/rig-file?project={project['id']}&path=alhazen/laptop")
        assert status == 200 and out["editable"] is False
        status, out = call(
            "/api/manage/rig-save",
            {
                "project": project["id"],
                "name": "laptop",
                "text": "extends: laptop\nmonitor:\n  distance_cm: 61\n",
            },
        )
        assert status == 200, out
        rigs = {(r["name"], r["source"]): r for r in workspace.describe(project["id"])["rigs"]}
        assert rigs[("laptop", "experiment")]["extends"] == "laptop"
        assert rigs[("laptop", "alhazen")]["shadowed"] is True
        assert Path(shared["laptop"]).read_text(encoding="utf-8")  # untouched, still readable


class TestRegistration:
    def test_register_refuses_duplicates_and_bad_folders(self, http, workspace, tmp_path):
        call, _ = http
        project = workspace.projects[0]
        # A registered folder is registered again (read afresh), not refused.
        status, out = call(
            "/api/manage/register", {"path": project["path"], "python": sys.executable}
        )
        assert status == 200 and out["id"] == project["id"]
        assert [p["id"] for p in workspace.projects].count(project["id"]) == 1
        status, out = call("/api/manage/register", {"path": str(tmp_path / "nothing")})
        assert status == 400 and "No run.py" in out["error"]
        other = tmp_path / "second"
        other.mkdir()
        (other / "run.py").write_text("print('x')\n")
        status, out = call(
            "/api/manage/register", {"path": str(other), "python": str(tmp_path / "no-python")}
        )
        assert status == 400 and "does not exist" in out["error"]
        status, out = call("/api/manage/register", {"path": str(other), "python": sys.executable})
        assert status == 200 and out["name"] == "second"
        assert [p["id"] for p in workspace.projects][0] == project["id"]  # kept, first

    @pytest.mark.skipif(
        sys.platform == "win32", reason="Windows has no folder name ending in a space"
    )
    def test_a_folder_whose_name_ends_in_a_space_is_registered_as_itself(
        self, http, workspace, tmp_path
    ):
        """The page sends the chooser's path exactly; the server does not cut it,
        not even when the folder the cut path names is there too."""
        call, _ = http
        for name in ("Data ", "Data"):
            (tmp_path / "x" / name).mkdir(parents=True)
            (tmp_path / "x" / name / "run.py").write_text("print('x')\n")
        spaced = str(tmp_path / "x" / "Data ")
        status, out = call("/api/manage/folder?" + urlencode({"path": spaced}))
        assert status == 200 and out["path"] == str(Path(spaced).resolve())
        assert out["run_py"] is True and out["problem"] is None
        status, out = call("/api/manage/register", {"path": spaced, "python": sys.executable})
        assert status == 200 and out["name"] == "Data "
        assert workspace.project(out["id"])["path"] == str(Path(spaced).resolve())

    def test_stray_space_around_a_path_is_dropped_when_nothing_is_there_with_it(
        self, http, workspace, tmp_path
    ):
        """A caller that sent ' /tmp/x/Data': no such folder, so the stripped one."""
        call, _ = http
        folder = tmp_path / "x" / "Data"
        folder.mkdir(parents=True)
        (folder / "run.py").write_text("print('x')\n")
        sent = " " + str(folder)
        status, out = call("/api/manage/folder?" + urlencode({"path": sent}))
        assert status == 200 and out["path"] == str(folder.resolve())
        assert out["run_py"] is True and out["problem"] is None
        status, out = call("/api/manage/register", {"path": sent, "python": f" {sys.executable}\n"})
        assert status == 200 and out["name"] == "Data"
        project = workspace.project(out["id"])
        assert project["path"] == str(folder.resolve())
        assert Path(project["python"]) == Path(sys.executable).absolute()

    @pytest.mark.skipif(
        sys.platform == "win32", reason="Windows has no folder name ending in a space"
    )
    def test_reload_refuses_when_the_registered_folder_is_gone(self, http, workspace, tmp_path):
        """A registered experiment's stored path is its identity: 'Data ' deleted
        is gone, and the experiment in 'Data' beside it is not read in its place."""
        call, _ = http
        for name in ("Data ", "Data"):
            (tmp_path / "x" / name).mkdir(parents=True)
            (tmp_path / "x" / name / "run.py").write_text("print('x')\n")
        spaced = tmp_path / "x" / "Data "
        status, out = call("/api/manage/register", {"path": str(spaced), "python": sys.executable})
        assert status == 200 and out["name"] == "Data "
        key, before = out["id"], json.dumps(workspace.projects, sort_keys=True)
        shutil.rmtree(spaced)
        reload = {"project": key, "path": str(spaced), "python": ""}
        for route in ("/api/manage/register", "/api/projects"):
            status, out = call(route, reload)
            assert status == 400
            assert out["error"] == f"The folder {spaced.resolve()} is no longer there"
            assert json.dumps(workspace.projects, sort_keys=True) == before
        assert all(p["name"] != "Data" for p in workspace.projects)

    def test_reload_reads_the_registered_folder_by_its_stored_path(self, http, workspace):
        call, _ = http
        project = workspace.projects[0]
        status, out = call(
            "/api/manage/register", {"project": project["id"], "path": "", "python": ""}
        )
        assert status == 200 and out["id"] == project["id"]
        status, out = call("/api/manage/register", {"project": "nope", "path": "", "python": ""})
        assert status == 400 and "not registered" in out["error"]

    def test_the_folder_check_says_what_registering_would_find(self, http, workspace, tmp_path):
        """GET /api/manage/folder: the registration dialog's check as the
        folder is typed. It registers nothing."""
        call, _ = http
        project = workspace.projects[0]
        ask = lambda path, python="": call(  # noqa: E731
            "/api/manage/folder?" + urlencode({"path": path, "python": python})
        )
        status, out = ask(project["path"])
        assert status == 200 and out["ok"] is True and out["problem"] is None
        assert out["registered"]["id"] == project["id"]
        assert "Already registered" in out["note"] and "again" in out["note"]
        status, out = ask(str(tmp_path / "nothing"))
        assert out["ok"] is False and out["problem"] == "No such folder"
        parent = tmp_path / "checkouts"
        other = parent / "second"
        (other / ".venv" / "bin").mkdir(parents=True)
        (other / "run.py").write_text("print('x')\n")
        # The folder above a checkout: not one itself, and the checkout is offered.
        status, out = ask(str(parent))
        assert out["ok"] is False and out["problem"] == "No run.py in this folder"
        assert out["nearby"] == [str(other.resolve())]
        status, out = ask(str(other))
        assert out["ok"] is True and out["run_py"] is True
        assert out["python"] == sys.executable and out["python_source"] == "dashboard"
        (other / ".venv" / "bin" / "python").write_text("")
        (other / ".venv" / "Scripts").mkdir()
        (other / ".venv" / "Scripts" / "python.exe").write_text("")
        assert ask(str(other))[1]["python_source"] == "venv"
        status, out = ask(str(other), str(tmp_path / "no-python"))
        assert out["ok"] is False and "does not exist" in out["problem"]
        assert out["python_source"] == "given"
        assert ask("")[1]["ok"] is False
        assert len(workspace.projects) == 1

    def test_meta_and_archive(self, http, workspace):
        call, _ = http
        key = pid(workspace)
        status, out = call(
            "/api/manage/meta", {"project": key, "fields": {"description": "Saccade study"}}
        )
        assert status == 200 and out["meta"]["description"] == "Saccade study"
        status, out = call("/api/manage/archive", {"project": key, "archived": True})
        assert status == 200 and out["archived"] is True
        state = json.loads(json.dumps(workspace.state()))
        assert state["projects"][0]["archived"] is True


SESSION_RUN_PY = r"""
import json, sys
from pathlib import Path
argv = sys.argv[1:]
print(json.dumps(argv), flush=True)
root = Path.cwd() / "data-rehearsal" / "v0.1.0" / "sub-007" / "ses-001" / "run-01_task-demo"
(root / "figures").mkdir(parents=True)
card = {"schema_version": 1, "task": "demo", "mode": "test", "date": "20261007",
        "subject": {"id": "007", "initials": "HD"},
        "experimenter": {"id": argv[argv.index("--experimenter-id") + 1],
                         "name": argv[argv.index("--experimenter") + 1]}}
(root / "session.json").write_text(json.dumps(card), encoding="utf-8")
(root / "sub-007_ses-001_run-01_task-demo_20261007_session.log").write_text(
    "session start: <b>not markup</b>\n", encoding="utf-8")
(root / "figures" / "live_monitor.html").write_text(
    "<!doctype html><title>saved</title><script>document.title='ran'</script>",
    encoding="utf-8")
# The lines a session prints (cli/main.py, modes/session.py) that name its folder.
print("experiment: demo 0.1.0 — filed under v0.1.0/ (version from pyproject.toml)")
print("running demo: sub-007 ses-001 run-01", flush=True)
print(f"session complete — data under {(Path.cwd() / 'data-rehearsal').resolve()}")
"""


class TestHistory:
    def test_launches_and_session_folders_join(self, http, workspace):
        call, _ = http
        key = pid(workspace)
        project = workspace.project(key)
        project["capabilities"] = ["experimenter"]
        root = Path(project["path"])
        (root / "run.py").write_text(SESSION_RUN_PY, encoding="utf-8")
        # An older session in the same folder, from before session.json named
        # the experimenter, and launched from a terminal (no launch record).
        old = root / "data-rehearsal" / "v0.1.0" / "sub-003" / "ses-001" / "run-01_task-demo"
        old.mkdir(parents=True)
        (old / "session.json").write_text(
            json.dumps({"schema_version": 1, "task": "demo", "subject": {"id": "003"}})
        )
        registry = workspace.people
        subject = registry.add_subject(key, {"code": "007", "initials": "HD"})
        who = registry.add_experimenter({"name": "Zoë Lee"})
        registry.assign(key, who["id"])
        run = finish(
            workspace,
            workspace.start(
                request_for(
                    workspace, mode="test", subject_record=subject["id"], experimenter=who["id"]
                )
            ),
        )
        assert run["status"] == "completed", run["log"]
        status, history = call(f"/api/manage/history?project={key}")
        assert status == 200
        (launch,) = history["launches"]
        assert launch["experimenter"]["name"] == "Zoë Lee"
        assert launch["experimenter_recorded_in"] == "session.json"
        assert "launch.json" in launch["files"] and "console.log" in launch["files"]
        sessions = {s["subject"]: s for s in history["sessions"]}
        assert sessions["007"]["launch"] == run["id"]
        assert launch["session_folder"] == {
            "root": sessions["007"]["root"],
            "run": sessions["007"]["id"],
        }
        assert sessions["007"]["experimenter"] == {
            "recorded": True,
            "id": who["id"],
            "name": "Zoë Lee",
        }
        assert sessions["007"]["page"] == "figures/live_monitor.html"
        assert sessions["007"]["has_log"] is True
        assert sessions["003"]["experimenter"]["recorded"] is False
        assert sessions["003"]["launch"] is None and sessions["003"]["page"] is None

        status, text = call(
            f"/api/manage/launch-text?project={key}&run={run['id']}&name=launch.json"
        )
        assert status == 200 and json.loads(text["text"])["identity"]["experimenter"]
        assert (
            call(f"/api/manage/launch-text?project={key}&run={run['id']}&name=../projects.json")[0]
            == 400
        )
        assert call(f"/api/manage/launch-text?project={key}&run=nope&name=run.json")[0] == 404

        session = sessions["007"]
        query = f"project={key}&root={session['root']}&run={session['id']}"
        status, headers, data = call(
            f"/data/download?{query}&name=figures/live_monitor.html", raw=True
        )
        assert status == 200 and data.startswith(b"<!doctype html>")
        assert headers["Content-Type"] == "application/octet-stream"
        assert headers["Content-Disposition"].startswith("attachment;")
        assert headers["Content-Security-Policy"].startswith("sandbox")
        assert call(f"/data/download?{query}&name=../../../../projects.json", raw=True)[0] == 400
        assert (
            call(f"/data/download?project={key}&root={session['root']}&run=../x&name=a", raw=True)[
                0
            ]
            == 400
        )
        # The saved monitor page opens through the Data view's ticket, under a
        # CSP that allows its own inline script and no requests at all.
        status, ticket = call(f"/api/data/page?{query}&name=figures/live_monitor.html")
        status, headers, page = call(ticket["url"], raw=True)
        assert status == 200 and b"<title>saved</title>" in page
        assert "connect-src 'none'" in headers["Content-Security-Policy"]
        assert "form-action 'none'" in headers["Content-Security-Policy"]

    def test_a_console_without_the_completion_line_is_matched_by_its_kind(self, tmp_path):
        from alhazen.cli.workspace_data import DataRoot
        from alhazen.cli.workspace_manage import _console_run_folder

        real, rehearsal = tmp_path / "data", tmp_path / "data-rehearsal"
        for folder in (real, rehearsal):
            (folder / "v1" / "sub-01" / "ses-001" / "run-02_task-t").mkdir(parents=True)
        roots = [DataRoot("a", real, "real"), DataRoot("b", rehearsal, "rehearsal")]
        console = tmp_path / "console.log"
        console.write_text("filed under v1/ (from pyproject)\nrunning t: sub-01 ses-001 run-02\n")
        found = _console_run_folder(console, roots, "test")
        assert found == str((rehearsal / "v1/sub-01/ses-001/run-02_task-t").resolve())
        assert _console_run_folder(console, roots, "run") == str(
            (real / "v1/sub-01/ses-001/run-02_task-t").resolve()
        )
        console.write_text("running t: sub-09 ses-001 run-02\n")  # no such folder
        assert _console_run_folder(console, roots, "test") is None
        console.write_text("starting\n")  # never got that far
        assert _console_run_folder(console, roots, "test") is None

    def test_a_session_written_to_a_folder_of_one_run_is_known_to_be_written(self, tmp_path):
        from alhazen.cli.workspace_manage import _console_wrote_elsewhere

        once = tmp_path / "once"
        (once / "v1" / "sub-01" / "ses-003" / "run-01_task-t").mkdir(parents=True)
        console = tmp_path / "console.log"
        lines = "filed under v1/ (from pyproject)\nrunning t: sub-01 ses-003 run-01\n"
        done = f"session complete \u2014 data under {once}\n"
        console.write_text(lines + done, encoding="utf-8")
        assert _console_wrote_elsewhere(console, tmp_path)
        console.write_text(lines, encoding="utf-8")  # no folder named: not known
        assert not _console_wrote_elsewhere(console, tmp_path)
        # Stopped after it began: the folder it said its data was going to, relative or not.
        for going in ("data: once", f"data: {once}  (NOT the rig's data root)"):
            console.write_text(f"{going}\n{lines}", encoding="utf-8")
            assert _console_wrote_elsewhere(console, tmp_path)
        console.write_text(f"data: other\n{lines}", encoding="utf-8")
        assert not _console_wrote_elsewhere(console, tmp_path)
        # A number whose folder was never written (a refused launch).
        console.write_text(lines.replace("ses-003", "ses-004") + done, encoding="utf-8")
        assert not _console_wrote_elsewhere(console, tmp_path)
        assert not _console_wrote_elsewhere(tmp_path / "none.log", tmp_path)

    def test_history_names_what_it_cannot_read(self, http, workspace):
        call, _ = http
        status, history = call(f"/api/manage/history?project={pid(workspace)}")
        assert status == 200
        assert history["launches"] == [] and history["sessions"] == []
        assert history["missing"]  # the rig's data folder does not exist yet


class TestOverview:
    """GET /api/manage/overview: every registered experiment in one answer."""

    def test_an_experiment_without_sessions(self, http, workspace):
        call, _ = http
        status, overview = call("/api/manage/overview")
        assert status == 200
        (row,) = overview["projects"]
        assert row == {
            "id": pid(workspace),
            "sessions": 0,
            "last_session": None,
            "launches": 0,
            "has_data": False,
            "has_results": False,
            "rig": None,
            "running": False,
            "problem": None,
        }

    def test_counts_the_sessions_and_names_the_last_rig(self, http, workspace):
        call, _ = http
        run = finish(workspace, workspace.start(request_for(workspace, mode="simulate")))
        assert run["status"] == "completed", run["log"]
        # Two session folders the way alhazen files them, one with its report.
        data = Path(workspace.project(pid(workspace))["path"]) / "data-rehearsal" / "v0.1.0"
        for subject in ("003", "004"):
            (data / f"sub-{subject}" / "ses-001" / "run-01_task-demo").mkdir(parents=True)
        (data / "sub-004" / "ses-001" / "run-01_task-demo" / "report.yaml").write_text("{}")
        _, history = call(f"/api/manage/history?project={pid(workspace)}")
        (row,) = call("/api/manage/overview")[1]["projects"]
        assert row["sessions"] == len(history["sessions"]) == 2
        assert row["launches"] == 1 and row["has_data"] is True and row["has_results"] is True
        assert row["last_session"] >= run["started"]
        assert row["rig"] == history["launches"][0]["rig"]
        assert row["running"] is False and row["problem"] is None

    def test_an_experiment_that_cannot_be_read_is_listed_with_why(
        self, http, workspace, monkeypatch
    ):
        call, _ = http

        def refuse(key):
            raise OSError("the folder is gone")

        monkeypatch.setattr(workspace, "describe", refuse)
        status, overview = call("/api/manage/overview")
        assert status == 200
        (row,) = overview["projects"]
        assert row["id"] == pid(workspace) and row["problem"] == "the folder is gone"
        assert row["sessions"] == 0 and row["has_data"] is False
