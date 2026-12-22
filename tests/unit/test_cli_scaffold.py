"""`alhazen new`, `alhazen run` and `alhazen calibrate`."""

from __future__ import annotations

import csv
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import yaml

from alhazen._scaffold import scaffold, task_class_name, task_name
from alhazen.cli.calibrate import (
    fit_gamma,
    gamma_path,
    read_measurements,
    ruler_report,
    write_gamma,
)
from alhazen.cli.main import main
from alhazen.cli.tasks import load_task_class
from alhazen.config.models import DisplayConfig, RigConfig
from alhazen.errors import ConfigError
from alhazen.modes import Mode
from alhazen.modes.session import next_run
from support import MONITOR


def import_scaffolded_task(root: Path, package: str):
    """Import a scaffolded package's ``task.py`` as a real module."""
    import importlib.util

    name = f"scaffolded_{package}_task"
    spec = importlib.util.spec_from_file_location(name, root / "src" / package / "task.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def scrubbed_env(python_path: list, home) -> dict[str, str]:
    """A near-empty environment for a subprocess, portable enough to boot.

    "Near-empty" is the point: these tests prove a scaffolded package works
    from its own files rather than from whatever the developer happens to
    have exported. A handful of variables still have to survive the scrub —
    Windows cannot seed hash randomisation without ``SystemRoot``, and a child
    that dies there reports a fatal interpreter error that says nothing about
    the test that started it.
    """
    environment = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        # `os.pathsep`, not ":" — the separator is ";" on Windows, and a
        # PYTHONPATH joined with the wrong one names one directory nobody has.
        "PYTHONPATH": os.pathsep.join(str(part) for part in python_path if str(part)),
        "HOME": str(home),
    }
    for name in ("SystemRoot", "SYSTEMROOT", "COMSPEC", "TEMP", "TMP"):
        if name in os.environ:
            environment[name] = os.environ[name]
    return environment


class TestScaffold:
    def test_it_writes_a_package_that_looks_like_one(self, tmp_path):
        root = scaffold("saccade_bias", tmp_path)
        expected = {
            "pyproject.toml",
            "README.md",
            "run.py",
            ".gitignore",
            "src/saccade_bias/__init__.py",
            "src/saccade_bias/task.py",
            "configs/rig-mac.yaml",
            "configs/rig-lab.yaml",
            "configs/task.yaml",
            "tests/test_task.py",
        }
        # Posix separators both sides: the expected set is written with
        # forward slashes, and `str()` on a Windows path is not.
        written = {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}
        assert expected <= written

    def test_the_placeholders_are_all_filled_and_the_files_are_python(self, tmp_path):
        root = scaffold("saccade_bias", tmp_path)
        for path in root.rglob("*.py"):
            text = path.read_text()
            # A leftover $placeholder would be a syntax error a user meets
            # instead of a working example.
            assert "$" not in text, f"{path.name} still holds a placeholder"
            # And what renders must at least parse — run.py is only executed
            # by the slow acceptance test, which is deselected while
            # iterating, so a syntax error would otherwise hide there.
            compile(text, str(path), "exec")

    def test_every_rendered_config_loads_through_its_real_loader(self, tmp_path):
        """Not "the file exists" — "the file works". The scaffolded
        `rig-lab.yaml` shipped for a whole phase with `devices:` followed only
        by comments, which is YAML for `devices: null`, which the non-Optional
        field rejects. A test that only checked existence could not see it."""
        from alhazen.config.loader import load_params, load_rig

        root = scaffold("saccade_bias", tmp_path)
        # Imported as a module rather than exec'd into a bare namespace: the
        # params model has forward references pydantic can only resolve
        # against a real module's globals.
        module = import_scaffolded_task(root, "saccade_bias")
        params_model = getattr(module, task_class_name("saccade_bias")).params_model

        for name in ("rig-mac.yaml", "rig-lab.yaml"):
            rig = load_rig(root / "configs" / name)
            assert rig.monitor.width_px > 0, name
        load_params(root / "configs" / "task.yaml", params_model)

    def test_there_is_one_rig_file_per_machine_and_none_per_purpose(self, tmp_path):
        """A rig file describes a machine. What you are about to do on it is
        the mode's business, so the scaffold ships two machines — the laptop
        and the rig — and nothing named after a mode."""
        root = scaffold("saccade_bias", tmp_path)

        rigs = sorted(path.name for path in (root / "configs").glob("rig-*.yaml"))

        assert rigs == ["rig-lab.yaml", "rig-mac.yaml"]

    def test_every_mode_takes_both_rig_files(self, tmp_path):
        """The property the two-file scaffold rests on: each of the six modes
        can drive each machine, so nobody needs a third file. (Run mode then
        refuses the Mac before driving it, because it is a development rig —
        the next test's subject — which is a reason to name the lab rig, not
        to write a third file.)"""
        from alhazen.config.loader import load_rig
        from alhazen.modes.session import rig_for_mode

        root = scaffold("saccade_bias", tmp_path)
        for name in ("rig-mac.yaml", "rig-lab.yaml"):
            rig = load_rig(root / "configs" / name)
            for mode in Mode:
                rig_for_mode(mode, rig)

    def test_the_laptop_is_a_development_rig_and_the_lab_rig_collects(self, tmp_path):
        """docs/rigs.md §5: a new experiment's Mac says it collects no real
        data, so run mode refuses it, and its lab rig says it does — both
        written out, so the line to change for a deliberate pilot is there to
        be read."""
        import yaml

        from alhazen.config.loader import load_rig
        from alhazen.modes import real_data_refusal

        root = scaffold("saccade_bias", tmp_path)
        for name, collects in (("rig-mac.yaml", False), ("rig-lab.yaml", True)):
            path = root / "configs" / name
            assert yaml.safe_load(path.read_text(encoding="utf-8"))["real_data"] is collects
            rig = load_rig(path)
            assert rig.real_data is collects, name
            # Run mode refuses the Mac and takes the lab rig; every other mode
            # takes both.
            # (Training, 2.13, drives a real subject as run does.)
            for mode in Mode:
                refused = real_data_refusal(mode, rig) is not None
                assert refused is (mode.drives_subject and not collects), (name, mode)

    def test_the_laptop_rig_has_no_devices_and_the_mode_supplies_them(self, tmp_path):
        """A laptop has no tracker, and the file no longer pretends it does
        with a mouse_sim block: test mode substitutes the mouse and simulate
        brings its own gaze, each saying so."""
        from alhazen.config.loader import load_rig
        from alhazen.modes.session import rig_for_mode

        root = scaffold("saccade_bias", tmp_path)
        mac = load_rig(root / "configs" / "rig-mac.yaml")
        assert mac.devices.eyetracker is None

        tested, notes = rig_for_mode(Mode.TEST, mac)
        assert tested.devices.eyetracker.backend == "mouse_sim"
        assert any("mouse cursor" in note for note in notes)

    def test_rehearsal_data_stays_out_of_the_subject_tree(self, tmp_path):
        """Both machines write real data under data/; test and simulate
        redirect to data-rehearsal/ themselves, so no rig file has to carry a
        second data root for the purpose."""
        from pathlib import PurePath

        from alhazen.config.loader import load_rig
        from alhazen.modes.rehearsal import rehearsal_root

        root = scaffold("saccade_bias", tmp_path)
        for name in ("rig-mac.yaml", "rig-lab.yaml"):
            rig = load_rig(root / "configs" / name)
            assert rig.data_root == PurePath("data"), name
            assert rehearsal_root(rig.data_root) == PurePath("data-rehearsal"), name

    def test_the_template_task_answers_every_advertised_mode(self, tmp_path):
        """`alhazen new`'s closing message, run.py's docstring and the rig
        headers all print `--mode demo`, `--mode movie` and `--mode simulate`
        commands verbatim. The template task must answer them: a scaffold
        whose own printed commands exit with 'implement X to use this' is a
        worse first impression than one that prints fewer commands."""
        import numpy as np

        from alhazen.display.screen import Screen
        from alhazen.modes.movie import MovieSetup
        from alhazen.task.task import Task as BaseTask

        root = scaffold("saccade_bias", tmp_path)
        module = import_scaffolded_task(root, "saccade_bias")
        task_class = getattr(module, task_class_name("saccade_bias"))
        task = task_class(task_class.params_model())

        # simulate: a subject in the chair, not the base class's None.
        simulation = task.simulation(seed=0)
        assert simulation is not None and not simulation.is_empty()

        # movie: real frames of the rig's screen, one per flip of the hold.
        setup = MovieSetup(
            screen=Screen(width_px=32, height_px=24, px_per_deg=8.0),
            hz=30.0,
            params=task.params,
            rng=np.random.default_rng(0),
        )
        clips = task.movie_clips(setup)
        frames = list(clips[0].frames())
        assert frames and frames[0].shape == (24, 32)
        assert len(frames) == round(task.params.hold_duration.seconds(30.0) * 30.0)

        # demo: needs a real window to build its stimulus, so what can be
        # checked headless is that the hook is genuinely overridden.
        assert type(task).demo_views is not BaseTask.demo_views

    def test_the_template_task_names_its_params_file_and_says_what_the_subject_reads(
        self, tmp_path
    ):
        """What the scaffold's run.py used to be handed and `alhazen run`
        never was: the params file and the instructions. On the task, both
        entry points get them — so a new experiment starts with the two
        agreeing, rather than inheriting the gap."""
        from alhazen.config.loader import load_params
        from alhazen.task.task import (
            declared_params_hook,
            declares_instructions,
            default_params_path,
            task_instructions,
        )

        root = scaffold("saccade_bias", tmp_path)
        module = import_scaffolded_task(root, "saccade_bias")
        task_class = getattr(module, task_class_name("saccade_bias"))

        # The rendered configs/task.yaml, found from the task's own file.
        declared = default_params_path(task_class)
        assert declared == (root / "configs" / "task.yaml").resolve()
        load_params(declared, task_class.params_model)

        # Text, declared: a run-mode session has nothing to warn about.
        assert declares_instructions(task_class)
        assert task_instructions(task_class(task_class.params_model())).strip()

        # Nothing to derive from the invocation, so no hook to run.
        assert declared_params_hook(task_class) is None

    def test_the_template_runner_leaves_the_params_file_to_the_task(self, tmp_path):
        """One place names the file, so the two entry points cannot drift
        apart; and the runner no longer claims `alhazen run` "does the same
        job" — it says what is the same and what is not (the rig)."""
        root = scaffold("saccade_bias", tmp_path)
        runner = (root / "run.py").read_text(encoding="utf-8")

        assert "default_params" not in runner.split('if __name__ == "__main__":')[1]
        assert "does the same job" not in runner
        assert "--rig" in runner

    def test_the_template_runner_starts_on_the_rig_named_laptop(self, tmp_path):
        """The owner's default (2026-10-04): a command with no --rig runs on
        the rig NAMED laptop — the experiment's own configs/rig-laptop.yaml
        if it adds one, else alhazen's shared laptop — as the lab's five
        experiments do, and no longer on the scaffolded Mac file's path.
        Read out of the source, since run.py runs a session when executed;
        the acceptance test below runs one."""
        import ast

        root = scaffold("saccade_bias", tmp_path)
        tree = ast.parse((root / "run.py").read_text(encoding="utf-8"))
        (call,) = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "run_experiment"
        ]
        (default_rig,) = [kw.value for kw in call.keywords if kw.arg == "default_rig"]
        assert isinstance(default_rig, ast.Constant) and default_rig.value == "laptop"

    def test_the_generated_task_is_importable_and_declares_itself(self, tmp_path):
        root = scaffold("saccade_bias", tmp_path)
        namespace: dict = {}
        source = (root / "src" / "saccade_bias" / "task.py").read_text()
        exec(compile(source, "task.py", "exec"), namespace)  # noqa: S102 - the file we just wrote
        task_class = namespace[task_class_name("saccade_bias")]
        assert task_class.name == "saccade-bias"
        assert task_class.params_model is not None
        # And it builds a trial from library phases, which is the example
        # the scaffold is meant to set.
        assert hasattr(task_class, "build_trial")

    def test_the_entry_point_names_the_task(self, tmp_path):
        root = scaffold("saccade_bias", tmp_path)
        pyproject = (root / "pyproject.toml").read_text()
        assert 'saccade-bias = "saccade_bias.task:SaccadeBiasTask"' in pyproject

    def test_every_command_it_shows_names_the_task(self, tmp_path):
        """Every session names its task (alhazen 2.5; 3.0 refuses a command
        without --task), so every `python run.py` command the scaffold writes
        — run.py's docstring, the README, the rig headers, the pyproject's
        comment — passes --task with the task's own name, the one its entry
        point registers and its run folders are named after."""
        root = scaffold("saccade_bias", tmp_path)
        assert task_name("saccade_bias") == "saccade-bias"
        commands = [
            line
            for path in (
                "run.py",
                "README.md",
                "pyproject.toml",
                "configs/rig-lab.yaml",
                "configs/rig-mac.yaml",
            )
            for line in (root / path).read_text(encoding="utf-8").splitlines()
            if re.search(r"python run\.py\s+--", line)
        ]
        # 6 in run.py's docstring plus one in its prose, 5 in the README, 1
        # in the pyproject, 10 in the two rig headers.
        assert len(commands) == 23, commands
        assert all(re.search(r"python run\.py --task saccade-bias\s", c) for c in commands)

    def test_a_name_that_is_not_a_package_is_refused(self, tmp_path):
        with pytest.raises(ConfigError, match="cannot be a package name"):
            scaffold("My Task", tmp_path)
        with pytest.raises(ConfigError, match="cannot be a package name"):
            scaffold("2fast", tmp_path)

    def test_hyphens_become_underscores_in_the_package(self, tmp_path):
        root = scaffold("saccade-bias", tmp_path)
        assert (root / "src" / "saccade_bias" / "task.py").exists()

    def test_it_will_not_overwrite_someones_work(self, tmp_path):
        root = scaffold("demo", tmp_path)
        (root / "notes.md").write_text("weeks of work")
        with pytest.raises(ConfigError, match="already exists and is not empty"):
            scaffold("demo", tmp_path)
        scaffold("demo", tmp_path, force=True)  # unless told to
        assert (root / "notes.md").exists()


class TestScaffoldCli:
    def test_it_reports_what_to_do_next(self, tmp_path, capsys):
        assert main(["new", "demo_task", "--into", str(tmp_path)]) == 0
        out = capsys.readouterr().out
        assert "created" in out and "pytest" in out and "run.py" in out

    def test_the_commands_it_prints_name_the_task(self, tmp_path, capsys):
        assert main(["new", "demo_task", "--into", str(tmp_path)]) == 0
        commands = [line for line in capsys.readouterr().out.splitlines() if "run.py" in line]
        assert len(commands) == 2
        assert all("python run.py --task demo-task --mode" in line for line in commands)

    def test_a_bad_name_exits_nonzero(self, tmp_path, capsys):
        assert main(["new", "Bad Name", "--into", str(tmp_path)]) == 1
        assert "CANNOT SCAFFOLD" in capsys.readouterr().err


@pytest.mark.slow
class TestScaffoldedPackageWorks:
    """The acceptance claim: scaffold, INSTALL, test, run — with nothing else.

    Installed, not merely on the path (spec 8.1). Injecting `src/` into
    `PYTHONPATH` — which is what this used to do — exercises none of the
    packaging: not that the wheel carries the scaffold's own files, not that
    `[project.entry-points."alhazen.tasks"]` registers, not that a fresh
    environment can resolve the dependency on alhazen. Those are exactly the
    things that break between a working checkout and a rig.
    """

    def install(self, root: Path, tmp_path: Path) -> dict[str, str]:
        """`pip --target` both packages into one directory, and hand back the
        environment that finds them.

        A --target install runs the real build backend and writes real
        dist-info, so entry points are registered the way an installed
        package registers them. It is minutes faster than a venv and asks
        nothing of the network beyond what is already in this environment.
        """
        target = tmp_path / "site"
        alhazen_root = Path(__file__).parents[2]
        install = subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--no-index",
                "--no-deps",
                "--no-build-isolation",
                "--target",
                str(target),
                str(alhazen_root),
                str(root),
            ],
            capture_output=True,
            text=True,
            timeout=600,
        )
        # A failure here is a failure of the acceptance claim, not a reason to
        # skip it: an environment without pip (a uv-made one before the dev
        # group carried it) once made this test skip itself silently, and the
        # packaging it checks went unchecked.
        assert install.returncode == 0, (
            f"pip could not install the scaffolded package into a target directory "
            f"(exit {install.returncode}); the test environment needs pip and setuptools "
            f"(the dev extra carries setuptools; uv's dev group adds pip):\n{install.stderr}"
        )
        # The target holds only the two packages; alhazen's own dependencies
        # come from the environment running the tests.
        return scrubbed_env([target, os.environ.get("PYTHONPATH", "")], tmp_path)

    def test_it_installs_registers_tests_and_runs(self, tmp_path):
        root = scaffold("acceptance_demo", tmp_path)
        environment = self.install(root, tmp_path)

        # The shared rigs are package data: a wheel built without them
        # installs fine and then cannot find `--rig lab`. They are installed
        # with the package, and a name finds the installed copy.
        installed_rigs = tmp_path / "site" / "alhazen" / "rigs"
        assert sorted(p.name for p in installed_rigs.glob("rig-*.yaml")) == [
            "rig-lab-rehearsal.yaml",
            "rig-lab.yaml",
            "rig-laptop.yaml",
            "rig-mac.yaml",
            "rig-vpixx.yaml",
        ]
        rigs = subprocess.run(
            [sys.executable, "-m", "alhazen.cli.main", "validate", "--rig", "alhazen/lab"],
            capture_output=True,
            text=True,
            cwd=tmp_path,
            env=environment,
            timeout=300,
        )
        assert rigs.returncode == 0, rigs.stdout + rigs.stderr
        assert str(installed_rigs / "rig-lab.yaml") in rigs.stdout

        # The entry point is registered by the INSTALL, which is the claim
        # `alhazen run --task` rests on.
        listed = subprocess.run(
            [sys.executable, "-m", "alhazen.cli.main", "run", "--list"],
            capture_output=True,
            text=True,
            cwd=tmp_path,
            env=environment,
            timeout=300,
        )
        assert listed.returncode == 0, listed.stdout + listed.stderr
        assert "acceptance-demo" in listed.stdout

        tests = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", str(root / "tests")],
            capture_output=True,
            text=True,
            cwd=root,
            env=environment,
            timeout=600,
        )
        assert tests.returncode == 0, tests.stdout + tests.stderr

        # A whole session on the RIG's config, with no window and nobody in
        # the chair: simulate stands the rig's devices down and --headless
        # takes the panel away, so the lab's own file runs on a CI box.
        # --trials-per-condition asks for the full design back, so the row
        # count is the template's paradigm block and not simulate's default.
        session = subprocess.run(
            [
                sys.executable,
                "-m",
                "alhazen.cli.main",
                "run",
                "--task",
                "acceptance-demo",
                "--mode",
                "simulate",
                "--headless",
                "--rig",
                str(root / "configs" / "rig-lab.yaml"),
                "--params",
                str(root / "configs" / "task.yaml"),
                "--sub",
                "s01",
                "--ses",
                "1",
                "--trials-per-condition",
                "10",
            ],
            capture_output=True,
            text=True,
            cwd=root,
            env=environment,
            timeout=600,
        )
        assert session.returncode == 0, session.stdout + session.stderr
        assert "display: none (--headless)" in session.stdout
        run_dir = next((root / "data-rehearsal").glob("v0.1.0/sub-s01/ses-001/run-*"))
        with next(run_dir.glob("*_trials.csv")).open() as handle:
            rows = list(csv.DictReader(handle))
        assert len(rows) == 10  # the template's paradigm block
        assert all(row["outcome"] in {"FIXATED", "NO_FIXATION", "FIX_BREAK"} for row in rows)
        # The rehearsal root has the real root's layout: the run under the
        # project's version, the registry and the database above it.
        assert (root / "data-rehearsal" / "participants.tsv").is_file()
        assert (root / "data-rehearsal" / "experiment.sqlite3").is_file()
        # And nothing landed where the analysis looks for subjects.
        assert not (root / "data").exists()

    def test_the_bundled_runner_works_without_installing_anything(self, tmp_path):
        """`run.py` exists so a session can be started before the package is
        installed at all; that promise is on the template's own README."""
        root = scaffold("bundled_demo", tmp_path)
        environment = scrubbed_env([root / "src", Path(__file__).parents[2] / "src"], tmp_path)

        # The scaffold's own printed commands must not be the first thing a
        # new user sees fail. This is the README's quick start, verbatim:
        # simulate names its subject and reduces its own trial counts, and
        # --headless is what lets the rig's file run with no panel attached.
        # (Changed in 2.5: the quick start names the task, as every command
        # must, and so does this; it is checked to run without a warning.)
        simulate = subprocess.run(
            [
                sys.executable,
                str(root / "run.py"),
                "--task",
                "bundled-demo",
                "--mode",
                "simulate",
                "--rig",
                str(root / "configs" / "rig-lab.yaml"),
                "--headless",
            ],
            capture_output=True,
            text=True,
            cwd=root,
            env=environment,
            timeout=600,
        )
        assert simulate.returncode == 0, simulate.stdout + simulate.stderr
        assert "Warning" not in simulate.stderr, simulate.stderr
        assert next((root / "data-rehearsal").glob("v0.1.0/sub-sim/**/run-*"), None) is not None
        # run.py names no params file of its own: the one that ran is the
        # file the task declares, found from the task's own location.
        assert f"params: {(root / 'configs' / 'task.yaml').resolve()}" in simulate.stdout

        # Movie needs no window at all, so it takes the rig's file as it is.
        recorded = subprocess.run(
            [
                sys.executable,
                str(root / "run.py"),
                "--task",
                "bundled-demo",
                "--mode",
                "movie",
                "--rig",
                str(root / "configs" / "rig-lab.yaml"),
                "--out",
                str(root / "movies"),
            ],
            capture_output=True,
            text=True,
            cwd=root,
            env=environment,
            timeout=600,
        )
        assert recorded.returncode == 0, recorded.stdout + recorded.stderr
        assert "Warning" not in recorded.stderr, recorded.stderr
        assert (root / "movies" / "fixation-hold.mp4").exists()

        # No --rig: run.py's default, the rig named laptop. The scaffold
        # writes no configs/rig-laptop.yaml, so it is alhazen's shared one,
        # and the run's identity card says so.
        runs_before = set((root / "data-rehearsal").glob("v0.1.0/sub-sim/ses-*/run-*"))
        default = subprocess.run(
            [
                sys.executable,
                str(root / "run.py"),
                "--task",
                "bundled-demo",
                "--mode",
                "simulate",
                "--headless",
            ],
            capture_output=True,
            text=True,
            cwd=root,
            env=environment,
            timeout=600,
        )
        assert default.returncode == 0, default.stdout + default.stderr
        assert "Warning" not in default.stderr, default.stderr
        (new_run,) = set((root / "data-rehearsal").glob("v0.1.0/sub-sim/ses-*/run-*")) - runs_before
        card = json.loads((new_run / "session.json").read_text(encoding="utf-8"))
        assert (card["rig"]["name"], card["rig"]["source"]) == ("laptop", "alhazen")
        assert Path(card["rig"]["file"]).name == "rig-laptop.yaml"

        # And a command from before 2.5, naming no task, is refused with a
        # usage error naming the --task to pass (changed in 3.0: from 2.5 it
        # ran the same session with a FutureWarning), and starts no session.
        runs_before = set((root / "data-rehearsal").glob("v0.1.0/sub-sim/ses-*/run-*"))
        unnamed = subprocess.run(
            [
                sys.executable,
                str(root / "run.py"),
                "--mode",
                "simulate",
                "--rig",
                str(root / "configs" / "rig-lab.yaml"),
                "--headless",
            ],
            capture_output=True,
            text=True,
            cwd=root,
            env=environment,
            timeout=600,
        )
        assert unnamed.returncode == 2, unnamed.stdout + unnamed.stderr
        assert (
            "run.py (bundled-demo): error: every session names its task; pass --task "
            "bundled-demo" in unnamed.stderr
        )
        assert "running bundled-demo" not in unnamed.stdout
        assert set((root / "data-rehearsal").glob("v0.1.0/sub-sim/ses-*/run-*")) == runs_before


class TestNextRunNumber:
    """`next_run` decides where a session's data goes. Nothing tested it.

    These pinned a private copy of it in cli/main.py that nothing called;
    they now pin the one `build_mode_session` actually uses — which, since
    2.0, counts inside the experiment's version folder (the scaffolded
    project's pyproject says 0.1.0)."""

    def session_dir(self, tmp_path, *runs: str) -> Path:
        directory = tmp_path / "v0.1.0" / "sub-s01" / "ses-001"
        directory.mkdir(parents=True)
        for name in runs:
            (directory / name).mkdir()
        return tmp_path

    def test_an_empty_data_root_starts_at_one(self, tmp_path):
        assert next_run(tmp_path, "s01", 1, experiment_version="0.1.0") == 1

    def test_a_session_with_no_runs_yet_starts_at_one(self, tmp_path):
        root = self.session_dir(tmp_path)
        assert next_run(root, "s01", 1, experiment_version="0.1.0") == 1

    def test_it_counts_the_directories_that_exist(self, tmp_path):
        root = self.session_dir(tmp_path, "run-01_task-demo", "run-02_task-demo")
        assert next_run(root, "s01", 1, experiment_version="0.1.0") == 3

    def test_a_gap_does_not_reuse_a_number(self, tmp_path):
        """One past the HIGHEST, not the first hole. Filling a gap would
        write into a numbering an experimenter's notes already refer to."""
        root = self.session_dir(tmp_path, "run-01_task-demo", "run-04_task-demo")
        assert next_run(root, "s01", 1, experiment_version="0.1.0") == 5

    def test_a_directory_that_is_not_a_run_is_ignored(self, tmp_path):
        root = self.session_dir(tmp_path, "run-01_task-demo", "run-notes", "run-")
        assert next_run(root, "s01", 1, experiment_version="0.1.0") == 2

    def test_each_session_numbers_independently(self, tmp_path):
        root = self.session_dir(tmp_path, "run-01_task-demo", "run-02_task-demo")
        assert next_run(root, "s01", 2, experiment_version="0.1.0") == 1
        assert next_run(root, "s02", 1, experiment_version="0.1.0") == 1


@pytest.mark.usefixtures("bench_rig")
class TestRunCommand:
    """The happy path through `alhazen run`, and the prompts it falls back to."""

    def registered(self, monkeypatch, tmp_path):
        """Register the scaffolded task the way an installed package would."""
        root = scaffold("run_demo", tmp_path / "pkg")
        module = import_scaffolded_task(root, "run_demo")
        task_class = getattr(module, task_class_name("run_demo"))
        monkeypatch.setattr(
            "alhazen.cli.tasks.installed_tasks",
            lambda: {"run-demo": SimpleNamespace(name="run-demo", load=lambda: task_class)},
        )
        rig = tmp_path / "rig.yaml"
        rig.write_text(
            yaml.safe_dump(
                {
                    "monitor": MONITOR.model_dump(),
                    "display": {"backend": "simulated"},
                    "data_root": str(tmp_path / "data"),
                }
            )
        )
        # A one-trial, few-frame version of the template's own config: the
        # point here is the command's plumbing, not the template's timing.
        self.params = tmp_path / "task.yaml"
        self.params.write_text(
            yaml.safe_dump(
                {
                    "acquire_timeout": {"frames": 2},
                    "hold_duration": {"frames": 1},
                    "iti": {"ms": 0},
                    "paradigm": {"kind": "sequence", "n_per_condition": 1},
                }
            )
        )
        return rig

    def run_args(self, rig, *extra: str) -> list[str]:
        return [
            "run",
            "--task",
            "run-demo",
            "--rig",
            str(rig),
            "--params",
            str(self.params),
            *extra,
        ]

    def test_a_simulated_session_runs_through_the_entry_point(self, monkeypatch, tmp_path, capsys):
        rig = self.registered(monkeypatch, tmp_path)

        code = main(self.run_args(rig, "--sub", "s01", "--ses", "1", "--initials", "SO"))

        assert code == 0
        out = capsys.readouterr().out
        assert "sub-s01 ses-001 run-01" in out
        assert "session complete" in out
        run_dir = next((tmp_path / "data").glob("v0.1.0/sub-s01/ses-001/run-*"))
        with next(run_dir.glob("*_trials.csv")).open() as handle:
            assert list(csv.DictReader(handle))

    def test_the_subject_and_session_are_prompted_when_omitted(self, monkeypatch, tmp_path, capsys):
        rig = self.registered(monkeypatch, tmp_path)
        # Subject, session and — for run mode, which names a real subject —
        # initials, each prompted in turn.
        answers = iter(["s02", "3", "st"])
        monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
        # The prompt only fires at a terminal; this test stands in for one.
        monkeypatch.setattr("sys.stdin", type("Tty", (), {"isatty": lambda self: True})())

        assert main(self.run_args(rig)) == 0

        assert "sub-s02 ses-003 run-01" in capsys.readouterr().out

    def test_the_run_number_defaults_to_the_next_free_one(self, monkeypatch, tmp_path, capsys):
        rig = self.registered(monkeypatch, tmp_path)
        main(self.run_args(rig, "--sub", "s01", "--ses", "1", "--initials", "SO"))
        capsys.readouterr()

        main(self.run_args(rig, "--sub", "s01", "--ses", "1", "--initials", "SO"))

        assert "run-02" in capsys.readouterr().out

    def test_without_params_it_runs_the_packages_own_file_and_its_wording(
        self, monkeypatch, tmp_path, capsys
    ):
        """The scaffolded task names configs/task.yaml and its own
        instructions, so `alhazen run` with no --params runs the design in
        that file — not the params model's defaults — and shows the subject
        the task's wording: the session the package's run.py starts."""
        rig = self.registered(monkeypatch, tmp_path)
        package_file = (tmp_path / "pkg" / "run_demo" / "configs" / "task.yaml").resolve()

        code = main(
            ["run", "--task", "run-demo", "--rig", str(rig), "--mode", "test"]
            # No window on this rig: the autopilot sits the test session.
            + ["--simulate", "tracker", "--gaze", "autopilot"]
            + ["--sub", "s01", "--ses", "1", "--initials", "SO"]
        )

        assert code == 0
        assert f"params: {package_file}" in capsys.readouterr().out
        run_dir = next((tmp_path / "data-rehearsal").glob("v0.1.0/sub-s01/ses-001/run-*"))
        snapshot = yaml.safe_load((run_dir / "config_snapshot.yaml").read_text(encoding="utf-8"))
        assert snapshot["config"]["sources"]["task"] == str(package_file)
        log = (run_dir / "session.log").read_text(encoding="utf-8")
        assert "Look at the dot in the middle of the screen" in log

    def test_an_unknown_task_exits_nonzero_and_lists_what_is_installed(self, tmp_path, capsys):
        rig = tmp_path / "rig.yaml"
        rig.write_text(
            yaml.safe_dump(
                {
                    "monitor": MONITOR.model_dump(),
                    "display": {"backend": "simulated"},
                    "data_root": str(tmp_path / "data"),
                }
            )
        )

        assert main(["run", "--task", "nope", "--rig", str(rig), "--sub", "s", "--ses", "1"]) == 1

        assert "Installed tasks" in capsys.readouterr().err

    def test_a_missing_rig_file_exits_nonzero(self, monkeypatch, tmp_path, capsys):
        self.registered(monkeypatch, tmp_path)

        code = main(
            [
                "run",
                "--task",
                "run-demo",
                "--rig",
                str(tmp_path / "nope.yaml"),
                "--sub",
                "s",
                "--ses",
                "1",
            ]
        )

        assert code == 1
        assert "INVALID" in capsys.readouterr().err

    def test_a_flag_the_mode_cannot_honour_is_refused_before_anything_loads(
        self, monkeypatch, tmp_path, capsys
    ):
        """--headless on test mode, --mouse on simulate: a usage error, said
        with the mode's own reason, and exit 2 like every other usage error
        — not a session that quietly opened a window anyway."""
        rig = self.registered(monkeypatch, tmp_path)

        code = main(self.run_args(rig, "--mode", "test", "--headless", "--sub", "s", "--ses", "1"))
        assert code == 2
        err = capsys.readouterr().err
        assert "CANNOT RUN: --headless: a session runs without a window only with" in err
        assert "test mode is for a person to sit through" in err
        assert not (tmp_path / "data").exists()

        code = main(self.run_args(rig, "--mode", "simulate", "--mouse"))
        assert code == 2
        assert "CANNOT RUN: --mouse: only test mode" in capsys.readouterr().err

    def test_headless_simulate_runs_a_rig_that_has_a_real_display(
        self, monkeypatch, tmp_path, capsys
    ):
        """The rig file says psychopy; --headless is what makes it runnable
        where there is no panel, and the session says so before trial one."""
        rig = self.registered(monkeypatch, tmp_path)
        rig.write_text(
            yaml.safe_dump(
                {
                    "monitor": MONITOR.model_dump(),
                    "display": {"backend": "psychopy"},
                    "devices": {"eyetracker": {"backend": "eyelink"}},
                    "data_root": str(tmp_path / "data"),
                }
            )
        )

        code = main(self.run_args(rig, "--mode", "simulate", "--headless", "--no-live-monitor"))

        assert code == 0
        out = capsys.readouterr().out
        assert "display: none (--headless)" in out
        assert "eyetracker: eyelink stands down" in out
        assert next((tmp_path / "data-rehearsal").glob("v0.1.0/sub-sim/ses-001/run-*")).is_dir()
        assert not (tmp_path / "data").exists()

    def test_the_command_line_applies_and_records_the_rigs_gamma(self, monkeypatch, tmp_path):
        """`alhazen run` loads the rig before the builder sees it, and that
        launch used to skip the gamma file beside it (review 3.1)."""
        import hashlib
        import json

        rig = self.registered(monkeypatch, tmp_path)
        written = write_gamma(rig, {"gamma": 2.31})

        assert (
            main(self.run_args(rig, "--mode", "simulate", "--headless", "--no-live-monitor")) == 0
        )

        run_dir = next((tmp_path / "data-rehearsal").glob("v0.1.0/sub-sim/ses-001/run-*"))
        record = json.loads((run_dir / "session.json").read_text(encoding="utf-8"))
        gamma = record["display"]["gamma"]
        assert gamma["applied"] is True and gamma["exponent"] == [2.31, 2.31, 2.31]
        assert gamma["file"] == written.name
        assert gamma["sha256"] == hashlib.sha256(written.read_bytes()).hexdigest()


class TestGammaReachesTheDisplay:
    """`calibrate gamma` wrote a file that nothing ever read. A measurement
    made and not applied is worse than none: it costs an afternoon with a
    photometer and leaves every "50% contrast" at 50% of code value."""

    def rig_file(self, tmp_path) -> Path:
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

    def build(self, tmp_path, rig_path):
        from alhazen.core.events import EventSchema
        from alhazen.paradigms.base import Condition, SimpleSequence
        from alhazen.session.builder import build_session
        from alhazen.task.plan import TrialPlan
        from support import COMPLETED, RunForFrames

        return build_session(
            rig=rig_path,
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
            # Wired from parts, so no task class to read a version from.
            experiment_version="0.1.0",
        )

    def test_a_stored_fit_is_applied_when_the_display_opens(self, tmp_path):
        rig_path = self.rig_file(tmp_path)
        write_gamma(rig_path, {"gamma": 2.27, "min_luminance": 0.1, "max_luminance": 100.0})

        runner = self.build(tmp_path, rig_path)

        assert runner._display.gamma == pytest.approx(2.27)

    def test_no_stored_fit_leaves_the_display_alone(self, tmp_path):
        runner = self.build(tmp_path, self.rig_file(tmp_path))

        assert runner._display.gamma is None

    def test_the_calibrate_command_writes_where_the_builder_looks(self, tmp_path):
        rig_path = self.rig_file(tmp_path)
        measurements = tmp_path / "readings.csv"
        levels = np.linspace(0.0, 1.0, 12)
        rows = ["level,luminance"]
        rows += [f"{level},{0.1 + 99.9 * level**2.2}" for level in levels]
        measurements.write_text("\n".join(rows) + "\n")

        assert (
            main(
                ["calibrate", "gamma", "--rig", str(rig_path), "--measurements", str(measurements)]
            )
            == 0
        )

        runner = self.build(tmp_path, rig_path)
        assert runner._display.gamma == pytest.approx(2.2, abs=0.05)

    def test_the_public_fake_satisfies_the_display_protocol(self):
        """A fake missing a protocol method makes the session that calls it
        untestable — which is how this went unnoticed."""
        from alhazen.display.backend import DisplayBackend
        from alhazen.testing import FakeClock, FakeDisplay

        display = FakeDisplay(FakeClock())
        assert isinstance(display, DisplayBackend)
        display.set_gamma(1.8)
        assert display.gamma == 1.8


class TestTaskDiscovery:
    def test_an_unknown_task_lists_what_is_installed(self):
        # On a rig, "no such task" with nothing else is a dead end, and the
        # answer is almost always that the package was never installed here.
        with pytest.raises(ConfigError, match="Installed tasks"):
            load_task_class("no-such-task")

    def test_run_without_a_task_says_what_it_needs(self, capsys):
        assert main(["run", "--rig", "x.yaml"]) == 2
        assert "--task" in capsys.readouterr().err

    def test_listing_tasks_never_fails(self, capsys):
        assert main(["run", "--list"]) == 0


class TestCalibrateRuler:
    def rig(self, tmp_path) -> RigConfig:
        return RigConfig(
            monitor=MONITOR, display=DisplayConfig(backend="simulated"), data_root=tmp_path
        )

    def test_it_reports_a_measurable_length(self, tmp_path):
        report = ruler_report(self.rig(tmp_path), size_dva=10.0)
        assert "cm on the panel" in report
        assert "px per degree" in report

    def test_the_two_ways_of_computing_it_agree_at_small_angles(self, tmp_path):
        # The linear model and exact trigonometry must not disagree
        # meaningfully over the range experiments use — if they did, the
        # ruler would be checking the wrong thing.
        report = ruler_report(self.rig(tmp_path), size_dva=10.0)
        linear = float(report.split("cm on the panel")[0].split("\n")[-1].strip())
        exact = float(report.split("cm by exact trigonometry")[0].split("\n")[-1].strip())
        assert abs(linear - exact) / exact < 0.01


class TestCalibrateGamma:
    def measurements(self, tmp_path, gamma=2.2, n=12) -> Path:
        path = tmp_path / "photometer.csv"
        levels = np.linspace(0.0, 1.0, n)
        luminance = 0.5 + 99.5 * levels**gamma
        with path.open("w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["level", "luminance"])
            writer.writerows(zip(levels, luminance, strict=True))
        return path

    def test_a_planted_gamma_is_recovered(self, tmp_path):
        levels, luminances = read_measurements(self.measurements(tmp_path, gamma=2.2))
        fit = fit_gamma(levels, luminances)
        assert fit["gamma"] == pytest.approx(2.2, abs=0.05)
        assert fit["residual_rms"] < 0.01

    def test_levels_given_in_0_255_work_too(self, tmp_path):
        path = tmp_path / "photometer.csv"
        levels = np.linspace(0, 255, 10)
        luminance = 0.5 + 99.5 * (levels / 255) ** 2.0
        with path.open("w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["level", "luminance"])
            writer.writerows(zip(levels, luminance, strict=True))
        levels_read, luminances = read_measurements(path)
        assert levels_read.max() <= 1.0
        assert fit_gamma(levels_read, luminances)["gamma"] == pytest.approx(2.0, abs=0.05)

    def test_a_file_without_the_columns_says_which(self, tmp_path):
        path = tmp_path / "wrong.csv"
        path.write_text("brightness,cd\n1,2\n3,4\n5,6\n")
        with pytest.raises(ConfigError, match="'level' and 'luminance'"):
            read_measurements(path)

    def test_too_few_measurements_is_refused(self, tmp_path):
        path = tmp_path / "sparse.csv"
        path.write_text("level,luminance\n0,1\n1,100\n")
        with pytest.raises(ConfigError, match="at least 3"):
            read_measurements(path)

    def test_a_flat_response_says_to_check_the_meter(self, tmp_path):
        with pytest.raises(ConfigError, match="do not increase"):
            fit_gamma(np.linspace(0, 1, 5), np.full(5, 10.0))

    def test_the_fit_is_stored_beside_its_own_rig(self, tmp_path):
        # A gamma table belongs to one physical monitor; following the wrong
        # one is worse than having none.
        rig_path = tmp_path / "rig-lab.yaml"
        rig_path.write_text("monitor: {}\n")
        fit = {
            "gamma": 2.2,
            "min_luminance": 0.5,
            "max_luminance": 100.0,
            "n_measurements": 12,
            "residual_rms": 0.001,
        }
        written = write_gamma(rig_path, fit)
        assert written == gamma_path(rig_path) == tmp_path / "rig-lab_gamma.yaml"
        assert yaml.safe_load(written.read_text())["gamma"] == 2.2


class TestCalibrateCli:
    def rig_file(self, tmp_path) -> Path:
        path = tmp_path / "rig.yaml"
        path.write_text(
            yaml.safe_dump(
                {
                    "monitor": {
                        "width_px": 1920,
                        "height_px": 1080,
                        "width_cm": 60,
                        "distance_cm": 60,
                        "refresh_rate_hz": 60,
                    },
                    "display": {"backend": "simulated"},
                    "data_root": str(tmp_path / "data"),
                }
            )
        )
        return path

    def test_ruler_prints_a_length(self, tmp_path, capsys):
        assert main(["calibrate", "ruler", "--rig", str(self.rig_file(tmp_path))]) == 0
        assert "cm on the panel" in capsys.readouterr().out

    def test_gamma_fits_and_writes(self, tmp_path, capsys):
        rig_path = self.rig_file(tmp_path)
        measurements = TestCalibrateGamma().measurements(tmp_path)
        assert (
            main(
                ["calibrate", "gamma", "--rig", str(rig_path), "--measurements", str(measurements)]
            )
            == 0
        )
        out = capsys.readouterr().out
        assert "gamma 2.2" in out
        assert gamma_path(rig_path).exists()

    def test_a_missing_measurements_file_exits_nonzero(self, tmp_path, capsys):
        assert (
            main(
                [
                    "calibrate",
                    "gamma",
                    "--rig",
                    str(self.rig_file(tmp_path)),
                    "--measurements",
                    str(tmp_path / "nope.csv"),
                ]
            )
            == 1
        )
        assert "CANNOT CALIBRATE" in capsys.readouterr().err


class TestGammaOnTheDisplay:
    def test_a_simulated_display_records_what_it_would_have_applied(self):
        from alhazen.display.simulated import SimulatedDisplay

        display = SimulatedDisplay(60.0, frame_period_s=0.0)
        assert display.gamma is None  # "none measured" is not "gamma 1.0"
        display.set_gamma(2.2)
        assert display.gamma == 2.2
