"""The workspace and an experiment that ships several tasks.

run.py declares them once — `TASKS = {...}` and `run_experiment(tasks=TASKS)` —
and the workspace reads that table from the file: it lists the tasks with the
project, reads each one's parameter schema, sends the chosen one as `--task`
right after the mode, keeps `--task` out of the extra arguments, and records
the task on the run. A table it cannot read is an error it reports and a
launch it refuses, never a project shown as having one task.

Every session names its task (alhazen 2.5): a launch of a project with one
task carries `--task` too, with the name its parameter schema reports, when
the project's alhazen takes it.
"""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

import pytest

# test_workspace's `workspace` fixture (a registered stub project and a
# Workspace over it) serves these tests too; pytest finds it through this
# module's namespace, and __all__ says the import is deliberate.
from test_workspace import request_for, workspace

from alhazen.cli.main import add_mode_arguments
from alhazen.cli.workspace import project_tasks
from alhazen.modes import Mode

__all__ = ["request_for", "workspace"]

MULTI = (
    "import json, sys\n"
    "def run_experiment(**kwargs): pass\n"
    "class A: pass\n"
    "class B: pass\n"
    'TASKS = {"mt-tuning": (A, "configs/task-tuning.yaml"), '
    '"mib-search": (B, "configs/task-search.yaml")}\n'
    "print(json.dumps(sys.argv[1:]), flush=True)\n"
    "if False:\n"
    '    run_experiment(tasks=TASKS, default_task="mib-search")\n'
)


def write_run_py(root: Path, text: str) -> None:
    (root / "run.py").write_text(text, encoding="utf-8")


class TestReadingTheTable:
    def test_one_task_is_no_table(self, tmp_path):
        write_run_py(tmp_path, "run_experiment(task_class=MyTask)\n")
        assert project_tasks(tmp_path) == {"tasks": [], "default": None, "error": None}

    def test_no_run_py_is_no_table(self, tmp_path):
        assert project_tasks(tmp_path) == {"tasks": [], "default": None, "error": None}

    def test_the_table_lists_names_params_and_the_default(self, tmp_path):
        write_run_py(tmp_path, MULTI)
        assert project_tasks(tmp_path) == {
            "tasks": [
                {"name": "mt-tuning", "params": "configs/task-tuning.yaml"},
                {"name": "mib-search", "params": "configs/task-search.yaml"},
            ],
            "default": "mib-search",
            "error": None,
        }

    def test_without_default_task_the_first_declared_is_the_default(self, tmp_path):
        write_run_py(tmp_path, MULTI.replace(', default_task="mib-search"', ""))
        assert project_tasks(tmp_path)["default"] == "mt-tuning"

    def test_a_default_named_through_a_module_level_name(self, tmp_path):
        write_run_py(
            tmp_path,
            MULTI.replace('default_task="mib-search"', "default_task=DEFAULT").replace(
                "TASKS = {", 'DEFAULT = "mt-tuning"\nTASKS = {'
            ),
        )
        assert project_tasks(tmp_path)["default"] == "mt-tuning"

    def test_a_params_file_given_as_an_expression_is_unknown_not_guessed(self, tmp_path):
        write_run_py(
            tmp_path,
            MULTI.replace('"configs/task-tuning.yaml"', 'HERE / "configs/task-tuning.yaml"'),
        )
        assert project_tasks(tmp_path)["tasks"][0] == {"name": "mt-tuning", "params": None}

    @pytest.mark.parametrize(
        "binding",
        [
            "HERE = Path(__file__).parent",
            "HERE = Path(__file__).resolve().parent",
            "HERE: Path = Path(__file__).parent",
        ],
    )
    def test_run_pys_own_folder_form_is_read(self, tmp_path, binding):
        """`HERE / "configs" / "x.yaml"` is how amodal-averaging's run.py
        names its files: relative to run.py, so the command works from any
        directory. The workspace reads it as the project-relative path."""
        text = MULTI.replace('"configs/task-tuning.yaml"', 'HERE / "configs" / "task-tuning.yaml"')
        write_run_py(tmp_path, f"from pathlib import Path\n{binding}\n{text}")
        tasks = project_tasks(tmp_path)["tasks"]
        assert tasks[0]["params"] == "configs/task-tuning.yaml"
        # The string entry beside it is read as before.
        assert tasks[1]["params"] == "configs/task-search.yaml"

    @pytest.mark.parametrize(
        "binding, entry",
        [
            # A folder that is not run.py's: not the project, not guessed.
            ('HERE = Path("/data")', 'HERE / "configs" / "x.yaml"'),
            ("HERE = Path.home()", 'HERE / "configs" / "x.yaml"'),
            # A non-string operand in the chain.
            ("HERE = Path(__file__).parent", 'HERE / "configs" / NAME'),
            # A bare name with no path after it.
            ("HERE = Path(__file__).parent", "HERE"),
            # A call rather than a chain.
            ("HERE = Path(__file__).parent", 'HERE.joinpath("x.yaml")'),
        ],
    )
    def test_other_expressions_are_unknown_not_guessed(self, tmp_path, binding, entry):
        text = MULTI.replace('"configs/task-tuning.yaml"', entry)
        write_run_py(tmp_path, f"from pathlib import Path\n{binding}\n{text}")
        result = project_tasks(tmp_path)
        assert result["error"] is None
        assert result["tasks"][0] == {"name": "mt-tuning", "params": None}

    def test_a_windows_path_in_the_table_is_recorded_in_posix_form(self, tmp_path):
        write_run_py(
            tmp_path, MULTI.replace("configs/task-tuning.yaml", "configs\\\\task-tuning.yaml")
        )
        assert project_tasks(tmp_path)["tasks"][0]["params"] == "configs/task-tuning.yaml"

    @pytest.mark.parametrize(
        "text, message",
        [
            # The table written inline, not as a name the file binds.
            ('run_experiment(tasks={"a": (A, "x.yaml")})\n', "module-level dict literal"),
            # A name bound to something the file alone cannot read.
            ("TASKS = build()\nrun_experiment(tasks=TASKS)\n", "module-level dict literal"),
            # A name never bound at the top level.
            ("run_experiment(tasks=TASKS)\n", "module-level dict literal"),
            # A key that is not a string.
            (
                'TASKS = {1: (A, "x.yaml")}\nrun_experiment(tasks=TASKS)\n',
                "module-level dict literal",
            ),
            ("TASKS = {}\nrun_experiment(tasks=TASKS)\n", "table is empty"),
            (
                'TASKS = {"a": (A, "x.yaml")}\nrun_experiment(tasks=TASKS, default_task="b")\n',
                "default_task 'b' is not one of its tasks: a",
            ),
            (
                'TASKS = {"a": (A, "x.yaml")}\nrun_experiment(tasks=TASKS, default_task=pick())\n',
                "default_task= must be a string literal",
            ),
            ("def broken(:\n", "cannot be read for its tasks"),
        ],
    )
    def test_a_table_the_file_cannot_show_is_an_error_with_the_shape(self, tmp_path, text, message):
        write_run_py(tmp_path, text)
        result = project_tasks(tmp_path)
        assert result["tasks"] == [] and result["default"] is None
        assert message in result["error"]


class TestTheProjectAndItsLaunches:
    def multi(self, workspace):
        root = Path(workspace.projects[0]["path"])
        write_run_py(root, MULTI)
        return workspace.projects[0]["id"]

    def test_describe_lists_the_tasks(self, workspace):
        key = self.multi(workspace)
        described = workspace.describe(key)
        assert [task["name"] for task in described["tasks"]] == ["mt-tuning", "mib-search"]
        assert described["default_task"] == "mib-search" and described["tasks_error"] is None

    def test_a_single_task_project_describes_none(self, workspace):
        described = workspace.describe(workspace.projects[0]["id"])
        assert (described["tasks"], described["default_task"], described["tasks_error"]) == (
            [],
            None,
            None,
        )

    def test_the_task_rides_right_after_the_mode(self, workspace):
        key = self.multi(workspace)
        request = request_for(workspace, project=key, mode="simulate", task="mt-tuning")
        command = workspace._command(request, workspace.directory / "job")
        start = command.index("--mode")
        assert command[start : start + 4] == ["--mode", "simulate", "--task", "mt-tuning"]

    def test_no_task_asked_for_runs_the_default(self, workspace):
        key = self.multi(workspace)
        command = workspace._command(
            request_for(workspace, project=key, mode="simulate"), workspace.directory / "job"
        )
        assert command[command.index("--task") + 1] == "mib-search"

    def test_an_undeclared_task_is_refused_with_the_choices(self, workspace):
        key = self.multi(workspace)
        with pytest.raises(
            ValueError, match="declares no task 'nope'; choose one of mt-tuning, mib-search"
        ):
            workspace._command(
                request_for(workspace, project=key, mode="simulate", task="nope"),
                workspace.directory / "job",
            )

    def test_task_in_the_extras_is_refused_for_a_project_with_a_menu(self, workspace):
        key = self.multi(workspace)
        request = request_for(
            workspace, project=key, mode="simulate", extra_args="--task mt-tuning"
        )
        with pytest.raises(ValueError, match="--task is set from the dashboard controls"):
            workspace._command(request, workspace.directory / "job")

    def test_task_in_the_extras_still_passes_through_for_a_project_without_one(self, workspace):
        # An experiment that reads its own --task from argv (no tasks= table)
        # keeps getting it from the field, as before.
        request = request_for(workspace, mode="simulate", extra_args="--task mib-detect")
        command = workspace._command(request, workspace.directory / "job")
        assert command[-2:] == ["--task", "mib-detect"] and "--task" not in command[:-2]

    def test_a_task_for_a_single_task_project_is_refused(self, workspace):
        request = request_for(workspace, mode="simulate", task="mt-tuning")
        with pytest.raises(ValueError, match="declares one task, takes no task"):
            workspace._command(request, workspace.directory / "job")

    def test_a_table_that_cannot_be_read_refuses_the_launch_with_the_same_words(self, workspace):
        root = Path(workspace.projects[0]["path"])
        write_run_py(root, 'run_experiment(tasks={"a": (A, "x.yaml")})\n')
        described = workspace.describe(workspace.projects[0]["id"])
        assert "module-level dict literal" in described["tasks_error"]
        with pytest.raises(ValueError, match="module-level dict literal"):
            workspace._command(request_for(workspace, mode="simulate"), workspace.directory / "job")

    def test_a_launched_run_records_its_task_and_the_child_receives_it(self, workspace):
        key = self.multi(workspace)
        run = workspace.start(
            request_for(workspace, project=key, mode="simulate", task="mt-tuning")
        )
        workspace.worker.join(timeout=60)
        detail = workspace.detail(run["id"])
        assert detail["task"] == "mt-tuning" and detail["status"] == "completed"
        argv = json.loads(
            Path(detail["directory"], "console.log").read_text(encoding="utf-8").splitlines()[0]
        )
        assert argv[argv.index("--task") + 1] == "mt-tuning"
        assert (
            json.loads(Path(detail["directory"], "run.json").read_text(encoding="utf-8"))["task"]
            == "mt-tuning"
        )

    def test_a_single_task_run_records_no_task(self, workspace):
        run = workspace.start(request_for(workspace, mode="simulate"))
        workspace.worker.join(timeout=60)
        assert workspace.detail(run["id"])["task"] is None


class TestTheSchemaPerTask:
    def test_the_read_names_the_task_and_is_cached_per_task(self, workspace, monkeypatch):
        key = self.multi_id(workspace)
        spawned: list[list[str]] = []

        def fake_run(command, **kwargs):
            spawned.append(command)
            return subprocess.CompletedProcess(
                command, 0, stdout=json.dumps({"properties": {"n": len(spawned)}}), stderr=""
            )

        monkeypatch.setattr(subprocess, "run", fake_run)
        assert workspace.schema(key, "mt-tuning")["properties"]["n"] == 1
        assert workspace.schema(key, "mib-search")["properties"]["n"] == 2
        assert workspace.schema(key, "mt-tuning")["properties"]["n"] == 1
        assert workspace.schema(key)["properties"]["n"] == 3
        # The child is told which task; asked for none, it is told nothing
        # and answers with run.py's default.
        assert spawned[0][-1] == "mt-tuning" and spawned[1][-1] == "mib-search"
        assert spawned[2][-1].endswith("run.py")

    def multi_id(self, workspace):
        root = Path(workspace.projects[0]["path"])
        write_run_py(root, MULTI)
        return workspace.projects[0]["id"]

    def test_the_schema_of_each_declared_task_in_the_projects_interpreter(self, workspace):
        """A real child process, as the page's dropdowns get it: a run.py with
        two tasks answers with the named one's parameter schema."""
        root = Path(workspace.projects[0]["path"])
        write_run_py(
            root,
            "from pydantic import BaseModel\n"
            "class ParamsA(BaseModel):\n    n: int = 1\n"
            "class ParamsB(BaseModel):\n    m: int = 2\n"
            "class A:\n    params_model = ParamsA\n"
            "class B:\n    params_model = ParamsB\n"
            'TASKS = {"a": (A, "configs/a.yaml"), "b": (B, "configs/b.yaml")}\n'
            'if __name__ == "__main__":\n'
            '    raise RuntimeError("must not launch")\n'
            '    run_experiment(tasks=TASKS, default_task="b")\n',
        )
        key = workspace.projects[0]["id"]
        assert set(workspace.schema(key, "a")["properties"]) == {"n"}
        assert set(workspace.schema(key)["properties"]) == {"m"}, "no name: the table's default"
        with pytest.raises(ValueError, match="declares no task 'c'; it declares a, b"):
            workspace.schema(key, "c")

    def test_a_task_name_for_a_single_task_project_is_refused(self, workspace):
        root = Path(workspace.projects[0]["path"])
        write_run_py(
            root,
            "from pydantic import BaseModel\n"
            "class Params(BaseModel):\n    n: int = 1\n"
            "class One:\n    params_model = Params\n"
            'if __name__ == "__main__":\n'
            "    run_experiment(task_class=One)\n",
        )
        key = workspace.projects[0]["id"]
        assert set(workspace.schema(key)["properties"]) == {"n"}
        with pytest.raises(ValueError, match="declares one task"):
            workspace.schema(key, "other")


@pytest.mark.usefixtures("bench_rig")
class TestEveryLaunchNamesItsTask:
    """Every session names its task (the owner's rule, 2026-10-02), so every
    mode launch the workspace builds carries `--task` — the Task menu's
    choice for a project with several, the one task's own name for a project
    with one — and no session started here leaves run.py to fall back on a
    default, which alhazen 2.5 deprecates and 3.0 refuses."""

    ONE_TASK_SCHEMA = {"properties": {"n": {"type": "integer"}}, "x-alhazen-task": "the-one"}

    @staticmethod
    def on_alhazen(workspace, monkeypatch, version):
        """The registered project, recorded as running `version`."""
        monkeypatch.setitem(workspace.projects[0], "alhazen_version", version)
        return workspace.projects[0]["id"]

    @staticmethod
    def schema_reads(monkeypatch, schema=None, *, failing=False):
        """Replace the child that reads a task's schema; returns the list of
        commands it was asked to run, so a test can count the reads."""
        spawned: list[list[str]] = []

        def fake_run(command, **kwargs):
            spawned.append(command)
            if failing:
                return subprocess.CompletedProcess(command, 1, stdout="", stderr="ImportError: x")
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps(schema), stderr="")

        monkeypatch.setattr(subprocess, "run", fake_run)
        return spawned

    @staticmethod
    def mode_request(workspace, mode, **overrides):
        """A launch of `mode` the form would allow: run and test need a
        subject and initials; measure takes no parameters."""
        needs_subject = mode in {"run", "test"}
        return request_for(
            workspace,
            mode=mode,
            subject="s01" if needs_subject else "",
            initials="HD" if needs_subject else "",
            **overrides,
        )

    # Training's task is the ladder stage's, named by the stage itself rather
    # than --task (tests/unit/test_workspace_training.py).
    @pytest.mark.parametrize("mode", [m.value for m in Mode if m is not Mode.TRAINING])
    @pytest.mark.parametrize("asked", [None, "mt-tuning"], ids=["menu-default", "chosen"])
    def test_a_project_with_a_menu_is_sent_a_task_in_every_mode(self, workspace, mode, asked):
        root = Path(workspace.projects[0]["path"])
        write_run_py(root, MULTI)
        key = workspace.projects[0]["id"]
        request = self.mode_request(workspace, mode, project=key, task=asked)
        command = workspace._command(request, workspace.directory / "job")
        start = command.index("--mode")
        # Asked for none, it sends the one the menu opens on — run.py's
        # default_task= here — explicitly, never leaving it to run.py.
        assert command[start : start + 4] == ["--mode", mode, "--task", asked or "mib-search"]

    @pytest.mark.parametrize("mode", [m.value for m in Mode if m is not Mode.TRAINING])
    def test_a_one_task_project_on_2_5_is_sent_its_name_in_every_mode(
        self, workspace, monkeypatch, mode
    ):
        key = self.on_alhazen(workspace, monkeypatch, "2.5.0")
        self.schema_reads(monkeypatch, self.ONE_TASK_SCHEMA)
        request = self.mode_request(workspace, mode, project=key)
        command = workspace._command(request, workspace.directory / "job")
        start = command.index("--mode")
        assert command[start : start + 4] == ["--mode", mode, "--task", "the-one"]
        # And the launcher's arguments are ones run_experiment(task_class=)
        # accepts: its mode flags plus --task with the one name as choice.
        parser = argparse.ArgumentParser()
        add_mode_arguments(parser)
        parser.add_argument("--task", choices=["the-one"])
        assert parser.parse_args(command[3:]).task == "the-one"

    def test_the_name_is_read_once_and_then_cached(self, workspace, monkeypatch):
        key = self.on_alhazen(workspace, monkeypatch, "2.5.0")
        spawned = self.schema_reads(monkeypatch, self.ONE_TASK_SCHEMA)
        for _ in range(3):
            workspace._command(
                request_for(workspace, project=key, mode="simulate"), workspace.directory / "job"
            )
        assert len(spawned) == 1
        # The same read the page's parameter fields ask for: run.py's only task.
        assert spawned[0][-1].endswith("run.py")

    @pytest.mark.parametrize("version", ["1.9.0", "2.4.0"])
    def test_a_project_on_an_older_alhazen_is_sent_none(self, workspace, monkeypatch, version):
        """Its run_experiment(task_class=) has no --task, and would refuse
        the flag; the session warns instead, in the child's console, only if
        that alhazen is new enough to have the warning."""
        key = self.on_alhazen(workspace, monkeypatch, version)
        spawned = self.schema_reads(monkeypatch, self.ONE_TASK_SCHEMA)
        command = workspace._command(
            request_for(workspace, project=key, mode="simulate"), workspace.directory / "job"
        )
        assert "--task" not in command and spawned == []

    @pytest.mark.parametrize("typed", ["--task the-one", "--task=the-one"])
    def test_a_task_typed_in_the_extras_names_it_instead(self, workspace, monkeypatch, typed):
        """An experiment that reads its own --task (attention-clamp) is named
        from the extras, as before: one --task in the command, the typed one,
        and no schema read for a name nobody needs."""
        key = self.on_alhazen(workspace, monkeypatch, "2.5.0")
        spawned = self.schema_reads(monkeypatch, self.ONE_TASK_SCHEMA)
        request = request_for(workspace, project=key, mode="simulate", extra_args=typed)
        command = workspace._command(request, workspace.directory / "job")
        assert command[-len(typed.split()) :] == typed.split()
        assert sum(token.split("=")[0] == "--task" for token in command) == 1
        assert spawned == []

    def test_a_name_that_cannot_be_read_refuses_the_launch_saying_how(self, workspace, monkeypatch):
        key = self.on_alhazen(workspace, monkeypatch, "2.5.0")
        self.schema_reads(monkeypatch, failing=True)
        with pytest.raises(ValueError) as refused:
            workspace._command(
                request_for(workspace, project=key, mode="simulate"), workspace.directory / "job"
            )
        message = str(refused.value)
        assert "one task cannot be named for --task" in message
        assert "ImportError: x" in message, "the reason, not just the refusal"
        assert "type --task <its name> in the extra arguments" in message

    def test_a_schema_without_the_name_refuses_and_says_to_register_again(
        self, workspace, monkeypatch
    ):
        """A record saying 2.5 over an interpreter whose alhazen wrote no
        name: the registration is stale (alhazen reinstalled older since)."""
        key = self.on_alhazen(workspace, monkeypatch, "2.5.0")
        self.schema_reads(monkeypatch, {"properties": {}})
        with pytest.raises(ValueError, match="open Project settings and save, to register"):
            workspace._command(
                request_for(workspace, project=key, mode="simulate"), workspace.directory / "job"
            )

    def test_an_unreadable_table_is_still_refused_in_its_own_words(self, workspace, monkeypatch):
        """start() asks for a one-task name before anything else; a table it
        cannot read is not a one-task project, and the refusal the person
        sees is the table's shape, not a schema read's failure."""
        key = self.on_alhazen(workspace, monkeypatch, "2.5.0")
        spawned = self.schema_reads(monkeypatch, failing=True)
        root = Path(workspace.projects[0]["path"])
        write_run_py(root, 'run_experiment(tasks={"a": (A, "x.yaml")})\n')
        with pytest.raises(ValueError, match="module-level dict literal"):
            workspace.start(request_for(workspace, project=key, mode="simulate"))
        assert spawned == []

    def test_a_standalone_script_is_sent_no_task(self, workspace, monkeypatch):
        """A script is not a session of the task, and declares its own flags."""
        root = Path(workspace.projects[0]["path"])
        script = root / "src" / "demo_pkg" / "preview.py"
        script.parent.mkdir(parents=True)
        script.write_text(
            "import argparse\n"
            "parser = argparse.ArgumentParser()\n"
            "parser.add_argument('--out')\n"
            "if __name__ == '__main__':\n"
            "    parser.parse_args()\n",
            encoding="utf-8",
        )
        key = self.on_alhazen(workspace, monkeypatch, "2.5.0")
        spawned = self.schema_reads(monkeypatch, self.ONE_TASK_SCHEMA)
        command = workspace._command(
            request_for(workspace, project=key, mode="demo_pkg.preview"),
            workspace.directory / "job",
        )
        assert "--task" not in command and spawned == []

    def test_a_launched_run_hands_the_child_the_name(self, workspace, monkeypatch):
        """Through start(), as the page launches: the child's argv carries
        --task with the one task's name."""
        key = self.on_alhazen(workspace, monkeypatch, "2.5.0")
        spawned = self.schema_reads(monkeypatch, self.ONE_TASK_SCHEMA)
        run = workspace.start(request_for(workspace, project=key, mode="simulate"))
        workspace.worker.join(timeout=60)
        detail = workspace.detail(run["id"])
        argv = json.loads(
            Path(detail["directory"], "console.log").read_text(encoding="utf-8").splitlines()[0]
        )
        assert argv[argv.index("--task") + 1] == "the-one"
        assert len(spawned) == 1
        # The run record's task stays the Task menu's: none for a project
        # with one task, so its history reads as it always has.
        assert detail["task"] is None

    def test_a_bad_rig_is_still_refused_before_the_name_is_asked_for(self, workspace, monkeypatch):
        """A launch with two problems is refused for the one it always was:
        the rig is checked first, and its refusal is what the person sees."""
        key = self.on_alhazen(workspace, monkeypatch, "2.5.0")
        spawned = self.schema_reads(monkeypatch, failing=True)
        with pytest.raises(ValueError, match="Choose an existing rig YAML file"):
            workspace.start(
                request_for(workspace, project=key, mode="simulate", rig="configs/nope.yaml")
            )
        assert spawned == [] and workspace.runs == {}


class TestTheSchemaNamesItsTask:
    """The child that reads a task's parameter schema says which task it
    read, under `x-alhazen-task` — the only way the workspace can learn a
    one-task project's name, which run.py does not spell out."""

    def test_one_task_its_own_name(self, workspace):
        root = Path(workspace.projects[0]["path"])
        write_run_py(
            root,
            "from pydantic import BaseModel\n"
            "class Params(BaseModel):\n    n: int = 1\n"
            "class One:\n    name = 'the-one'\n    params_model = Params\n"
            'if __name__ == "__main__":\n'
            "    run_experiment(task_class=One)\n",
        )
        schema = workspace.schema(workspace.projects[0]["id"])
        assert schema["x-alhazen-task"] == "the-one"
        assert set(schema["properties"]) == {"n"}

    def test_several_the_table_key_read(self, workspace):
        root = Path(workspace.projects[0]["path"])
        write_run_py(
            root,
            "from pydantic import BaseModel\n"
            "class Params(BaseModel):\n    n: int = 1\n"
            "class A:\n    name = 'class-name'\n    params_model = Params\n"
            'TASKS = {"a": (A, None), "b": (A, None)}\n'
            'if __name__ == "__main__":\n'
            "    run_experiment(tasks=TASKS)\n",
        )
        key = workspace.projects[0]["id"]
        # The key --task takes, not the class's own name.
        assert workspace.schema(key, "b")["x-alhazen-task"] == "b"
        assert workspace.schema(key)["x-alhazen-task"] == "a", "no name: the first declared"


class TestTaskSettingsOfATaskThatIsNotTheDefault:
    """What Task settings is answered for a parameter set of a task other than
    run.py's default: that task's own schema (its reward block), and a save
    that writes that task's file and leaves the default task's alone."""

    RUN_PY = (
        "from pydantic import BaseModel, ConfigDict\n"
        "from alhazen.task.reward_policy import RewardPolicy\n"
        "class PlainParams(BaseModel):\n"
        "    model_config = ConfigDict(extra='forbid')\n"
        "    plain_only: int = 1\n"
        "class PaidParams(BaseModel):\n"
        "    model_config = ConfigDict(extra='forbid')\n"
        "    paid_only: int = 5\n"
        "    reward: RewardPolicy = RewardPolicy()\n"
        "class Plain:\n    params_model = PlainParams\n"
        "class Paid:\n    params_model = PaidParams\n"
        'TASKS = {"plain": (Plain, "configs/task-plain.yaml"), '
        '"paid": (Paid, "configs/task-paid.yaml")}\n'
        'if __name__ == "__main__":\n'
        '    run_experiment(tasks=TASKS, default_task="plain")\n'
    )

    def project(self, workspace) -> tuple[str, Path]:
        root = Path(workspace.projects[0]["path"])
        write_run_py(root, self.RUN_PY)
        (root / "configs/task-plain.yaml").write_text("plain_only: 3\n", encoding="utf-8")
        (root / "configs/task-paid.yaml").write_text("paid_only: 7\n", encoding="utf-8")
        return workspace.projects[0]["id"], root

    def test_the_named_tasks_schema_has_its_reward_and_the_default_does_not(self, workspace):
        key, _ = self.project(workspace)
        assert set(workspace.schema(key)["properties"]) == {"plain_only"}
        paid = workspace.schema(key, "paid")
        assert set(paid["properties"]) == {"paid_only", "reward"}
        assert "pay_recycled_once" in paid["$defs"]["RewardPolicy"]["properties"]

    def test_a_save_writes_its_own_file_and_leaves_the_default_tasks(self, workspace):
        key, root = self.project(workspace)
        described = workspace.describe(key)
        assert described["default_task"] == "plain"
        label = next(e["label"] for e in described["parameter_sets"] if e["task"] == "paid")
        before = (root / "configs/task-plain.yaml").read_bytes()
        workspace.task_settings(
            {
                "project": key,
                "action": "update",
                "selected": label,
                "values": {"paid_only": 9, "reward": {"pay_recycled_once": True}},
                "sha256": workspace.config(key, "configs/task-paid.yaml")["sha256"],
            }
        )
        assert (root / "configs/task-plain.yaml").read_bytes() == before
        saved = workspace.config(key, "configs/task-paid.yaml")["values"]
        assert saved == {"paid_only": 9, "reward": {"pay_recycled_once": True}}

    def test_the_default_tasks_fields_are_refused_in_the_other_tasks_file(self, workspace):
        """What the page sent before it read the chosen task's schema."""
        key, root = self.project(workspace)
        before = (root / "configs/task-paid.yaml").read_bytes()
        with pytest.raises(ValueError, match="plain_only"):
            workspace.task_settings(
                {
                    "project": key,
                    "action": "update",
                    "selected": "paid",
                    "values": {"plain_only": 1, "paid_only": 7},
                    "sha256": workspace.config(key, "configs/task-paid.yaml")["sha256"],
                }
            )
        assert (root / "configs/task-paid.yaml").read_bytes() == before
