"""Read a downstream task's parameter schema in its own Python process.

    python -m alhazen.cli.workspace_schema run.py [TASK]

Prints the JSON schema of the params model of the task ``run.py`` runs: the
class it passes to ``run_experiment(task_class=...)`` or, for an experiment
that declares several with ``run_experiment(tasks=...)``, the one named —
without a name, the table's default. The schema carries that task's name
under ``x-alhazen-task`` (``TASK_NAME_KEY``), and the events it declares under
``x-alhazen-events`` (``EVENTS_KEY``). The workspace runs this in the
project's own interpreter, where the task's imports resolve, never in its
own; every refusal names what run.py must say for the choices to be read.
"""

from __future__ import annotations

import ast
import contextlib
import json
import runpy
import sys
from pathlib import Path
from typing import Any

SHAPE = (
    "run.py must call run_experiment(task_class=YourTask) or "
    "run_experiment(tasks=TASKS) with TASKS a module-level name to expose parameter choices"
)

# The key of the schema's top level that names the task it describes
# (`task_schema`); the workspace reads it back under the same name.
TASK_NAME_KEY = "x-alhazen-task"
# The events the task declares, with the reserved ones every task has
# (``EventSchema.all_names``), sorted: the names a rig's sync lines and
# photodiode may name, which the workspace's Rig section offers.
EVENTS_KEY = "x-alhazen-events"
# The task's own events alone, without the reserved ones (``EventSchema.declared``).
TASK_EVENTS_KEY = "x-alhazen-task-events"


class TaskChoicesUnavailable(ValueError):
    """The task's binding cannot be resolved without launching run.py."""


def _run_experiment_call(tree: ast.AST) -> ast.Call | None:
    """The `run_experiment(...)` call in run.py, however the name is reached."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
        if name == "run_experiment":
            return node
    return None


def _value(node: ast.expr, namespace: dict[str, Any], what: str) -> Any:
    """A keyword's value: a module-level name looked up after run.py ran, or a
    literal. Anything else — a local variable, an expression — is refused by
    name, because reading it would mean guessing at code that did not run."""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        if node.id not in namespace:
            raise TaskChoicesUnavailable(f"run.py's {what}={node.id} is not a module-level name")
        return namespace[node.id]
    raise TaskChoicesUnavailable(
        f"run.py's {what}= must be a module-level name or a literal; {SHAPE}"
    )


def _task_class(
    path: Path, task: str | None, *, read_defaults: bool = False
) -> tuple[Any, str | None, str | Path | None]:
    # Use the class that run.py actually passes to run_experiment. Running the
    # module under a different name leaves its __main__ launch guard untouched.
    tree = ast.parse(path.read_text(encoding="utf-8"))
    namespace = runpy.run_path(str(path), run_name="_alhazen_schema")
    call = _run_experiment_call(tree)
    if call is None:
        raise TaskChoicesUnavailable(SHAPE)
    keywords = {keyword.arg: keyword.value for keyword in call.keywords if keyword.arg}
    params = None
    if "tasks" in keywords:
        table = _value(keywords["tasks"], namespace, "tasks")
        if not isinstance(table, dict) or not table:
            raise ValueError(
                "run.py's tasks= must be a non-empty dict of name -> (TaskClass, params)"
            )
        if task is None:
            default = keywords.get("default_task")
            task = (
                _value(default, namespace, "default_task")
                if default is not None
                else next(iter(table))
            )
        if task not in table:
            raise ValueError(
                f"run.py declares no task {task!r}; it declares {', '.join(map(str, table))}"
            )
        cls = table[task][0]
        if read_defaults:
            params = table[task][1]
        name = task
    elif "task_class" in keywords:
        if task is not None:
            raise ValueError(
                f"run.py declares one task (task_class=); it has no task {task!r} to choose"
            )
        cls = _value(keywords["task_class"], namespace, "task_class")
        if read_defaults and "default_params" in keywords:
            params = _default_path(keywords["default_params"], namespace)
        # The one task's name, worked out exactly as run_experiment works
        # out --task's only choice for task_class=, so the two cannot differ.
        name = getattr(cls, "name", getattr(cls, "__name__", None))
    else:
        raise TaskChoicesUnavailable(SHAPE)
    if not hasattr(cls, "params_model"):
        raise ValueError(f"{getattr(cls, '__name__', cls)!r} declares no params_model")
    return cls, name, params


def _default_path(node: ast.expr, namespace: dict[str, Any]) -> str | Path | None:
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        base = _default_path(node.left, namespace)
        return Path(base) / _value(node.right, namespace, "default_params") if base else None
    value = _value(node, namespace, "default_params")
    if value is None or isinstance(value, str | Path):
        return value
    raise ValueError("run.py's default_params= must name a path")


def task_schema(path: Path, task: str | None = None) -> dict[str, Any]:
    cls, name, _ = _task_class(path, task)
    schema: dict[str, Any] = cls.params_model.model_json_schema()
    # Which task this is the schema of, under an "x-" key, the prefix JSON
    # Schema leaves to annotations that validators ignore. The workspace
    # reads it to name a one-task project's task with --task: run.py holds
    # only the class, so the name cannot be read from the file alone.
    if isinstance(name, str):
        schema[TASK_NAME_KEY] = name
    events = getattr(getattr(cls, "events", None), "all_names", None)
    if events is not None:
        schema[EVENTS_KEY] = sorted(str(e) for e in events)
        own = getattr(cls.events, "declared", None)
        if own is not None:
            schema[TASK_EVENTS_KEY] = sorted(str(e) for e in own)
    return schema


def main() -> None:
    args = sys.argv[1:]
    if args[0] in {"--defaults", "--validate"}:
        path = Path(args[1])
        # Validation can run this script directly when the project's pinned
        # Alhazen predates the validation command. Keep run.py's import path.
        sys.path.insert(0, str(path.parent))
        with contextlib.redirect_stdout(sys.stderr):
            defaults = args[0] == "--defaults"
            try:
                cls, _, config = _task_class(
                    path, args[2] if len(args) > 2 else None, read_defaults=defaults
                )
            except TaskChoicesUnavailable:
                if defaults:
                    raise
                # The Workspace has already parsed the YAML mapping. Leave
                # model validation to the experiment's normal launch.
                return
            if not defaults:
                cls.params_model.model_validate(json.load(sys.stdin))
                return
            from alhazen.config.loader import read_mapping
            from alhazen.task.task import default_params_path

            config = config if config is not None else default_params_path(cls)
            values = read_mapping(config) if config is not None else None
        print(json.dumps({"values": values}, allow_nan=False))
        return
    with contextlib.redirect_stdout(sys.stderr):
        schema = task_schema(Path(args[0]), args[1] if len(args) > 1 else None)
    print(json.dumps(schema, allow_nan=False))


if __name__ == "__main__":
    main()
