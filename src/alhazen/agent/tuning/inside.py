"""The file that runs inside the sandbox: ``python -m alhazen.agent.tuning.inside REQUEST``.

``REQUEST`` is one JSON object. The working directory is the experiment (the sandbox's
``project`` folder); what this writes goes to ``tuning/`` beside it, for ``evidence`` to
read back as data.

- ``{"do": "list"}``: the sessions ``run.py`` declares, to ``listing.json``. ``run.py`` is
  executed without being the main program, and its ``TASKS`` and ``PARAMETERS`` are read
  as the values they are. A ``run.py`` with neither names its task by the one ``Task``
  class it imports.
- ``{"do": "session", "task", "parameters", "seed", "moving"}``: one full session, to
  ``record.jsonl``. This runs ``run.py`` itself as the main program, with the arguments of
  a whole rehearsal (run mode, every device simulated, the task's own autopilot), so the
  session is the one ``run.py`` builds, with every setting it gives it. The one thing
  replaced, in this process only, is the ``build_session`` the modes call: the same
  function, given the same arguments plus the simulated clock and the taps
  (``recording``). While ``run.py`` runs, ``time.monotonic`` and ``time.perf_counter``
  read that clock too, so a simulated subject that asks the time itself is on it.
- ``{"do": "render", ..., "trials", "max_changes"}``: the same session again with a real
  window in place of the simulated display (``render``), stopped once the trials asked for
  have been shown; pictures to ``pictures/``.
"""

from __future__ import annotations

import importlib.util
import json
import os
import runpy
import sys
import traceback
from pathlib import Path
from typing import Any

from alhazen.agent.tuning import recording

# A simulated rig written outside the project: no devices, no real data. The monitor is the
# one the draft check uses (``isolated.SIM_RIG``).
RIG = """monitor:
  {{width_px: 1920, height_px: 1080, width_cm: 53.0, distance_cm: 57.0, refresh_rate_hz: 60.0}}
display: {{backend: simulated}}
devices: {{}}
real_data: false
data_root: {data}
"""


def _relative(path: Any, project: Path) -> str | None:
    if path is None:
        return None
    try:
        return Path(path).resolve().relative_to(project).as_posix()
    except (ValueError, OSError, TypeError):
        return str(path)


def list_sessions(project: Path) -> dict[str, Any]:
    """The (task, parameter file) pairs of ``run.py``'s TASKS and PARAMETERS, each once."""
    from alhazen.task.task import Task

    declared = runpy.run_path(str(project / "run.py"), run_name="alhazen_tuning_listing")
    tasks = declared.get("TASKS")
    sessions: list[dict[str, Any]] = []

    def add(task: str, parameters: str | None, given: bool) -> None:
        if not any(s["task"] == task and s["parameters"] == parameters for s in sessions):
            sessions.append({"task": task, "parameters": parameters, "given": given})

    if isinstance(tasks, dict) and tasks:
        for name, entry in tasks.items():
            path = entry[1] if isinstance(entry, tuple | list) and len(entry) == 2 else None
            # The task's own file: run.py uses it when no --params is given.
            add(str(name), _relative(path, project), False)
        names = [str(name) for name in tasks]
    else:
        found = {
            v
            for v in declared.values()
            if isinstance(v, type) and issubclass(v, Task) and v is not Task
        }
        names = sorted(str(getattr(cls, "name", cls.__name__)) for cls in found)
        if len(names) != 1:
            return {
                "sessions": [],
                "problem": "run.py has no TASKS table and does not import exactly one Task "
                f"class (found {len(names)}), so its sessions cannot be listed",
            }
        add(names[0], None, False)
    parameters = declared.get("PARAMETERS")
    if isinstance(parameters, dict):
        for value in parameters.values():
            if isinstance(value, tuple | list) and len(value) == 2:
                task, path = str(value[0]), value[1]
            else:
                task, path = names[0], value
            if task in names:
                add(task, _relative(path, project), path is not None)
    return {"sessions": sessions, "problem": ""}


def arguments(request: dict[str, Any], rig: Path) -> list[str]:
    """``run.py``'s command line for one whole session: run mode with its full trial
    counts, every device simulated and the task's own autopilot as the subject."""
    argv = [
        "--task",
        str(request["task"]),
        "--mode",
        "run",
        "--simulate",
        "all",
        "--gaze",
        "autopilot",
        "--headless",
        "--rig",
        str(rig),
        "--sub",
        "sim",
        "--ses",
        "1",
        "--seed",
        str(int(request["seed"])),
    ]
    if request.get("parameters"):
        argv += ["--params", str(request["parameters"])]
    return argv


def run_session(request: dict[str, Any], project: Path, out: Path) -> None:
    import alhazen.session.builder as builder

    stream = recording.Stream(out / "record.jsonl")
    rig = out / "rig.yaml"
    rig.write_text(RIG.format(data=out / "data"), encoding="utf-8")
    seed = int(request["seed"])
    rendering = request["do"] == "render"
    server = None
    pictures = None
    displays: list[Any] = []
    taps = recording.Taps(stream, recording.Delays(seed, bool(request.get("moving"))))
    if rendering:
        from alhazen.agent.tuning import render
        from alhazen.config.loader import load_rig

        monitor = load_rig(rig).monitor
        if importlib.util.find_spec("psychopy") is None:
            version = ".".join(str(part) for part in sys.version_info[:2])
            reason = f"PsychoPy is not installed for this Python ({version}), so no window opens"
            stream.write("end", status="no_window", reason=reason)
            return
        try:
            server = render.start_x_server(monitor.width_px, monitor.height_px)
        except render.NoXServer as missing:
            stream.write("end", status="no_window", reason=str(missing))
            return
        render.use_system_fonts(out)
        try:
            importlib.import_module("psychopy.visual")
        except ImportError as error:
            # This Python's own lack, not something the experiment did.
            server.terminate()
            reason = f"PsychoPy could not be imported ({type(error).__name__}: {error})"
            stream.write("end", status="no_window", reason=f"{reason}, so no window opens")
            return
        (out / "pictures").mkdir()
        pictures = render.Pictures(
            stream,
            out / "pictures",
            frozenset(int(n) for n in request["trials"]),
            int(request["max_changes"]),
        )

        def before_build(n: int) -> None:
            pictures.begin(n, taps.clock.now())
            if pictures.done(n):
                raise KeyboardInterrupt  # a stop: the trials asked for have been shown
            if pictures.capturing and displays:
                displays[-1].clear()

        taps = recording.Taps(stream, recording.Delays(seed, False), before_build)
        builder.SimulatedDisplay = render.display_factory(  # type: ignore[assignment,misc]
            monitor, pictures, taps.clock.now, displays
        )

    real = builder.build_session

    def build_session(**arguments: Any) -> Any:
        runner = real(**taps.wire(arguments))
        taps.listen(runner)
        if pictures is not None:
            # A break between blocks draws its own screen: not a picture of the trial.
            taps.on("PAUSED", lambda: pictures.end(taps.clock.now()))
        return runner

    builder.build_session = build_session
    argv = arguments(request, rig)
    sys.argv = [str(project / "run.py"), *argv]
    status, reason = "finished", ""
    try:
        with recording.session_time(taps.clock):
            runpy.run_path(str(project / "run.py"), run_name="__main__")
    except SystemExit as stop:
        if stop.code not in (0, None):
            status, reason = "stopped", f"run.py ended with status {stop.code}"
    except recording.RecordFull as full:
        status, reason = "record_full", str(full)
    except KeyboardInterrupt:
        status, reason = "stopped", "the session was stopped"
    except BaseException as error:
        status = "crashed"
        last = traceback.format_exception_only(type(error), error)[-1].strip()
        reason = f"{last}\n{''.join(traceback.format_exc()[-1500:])}"
    finally:
        if pictures is not None:
            pictures.end(taps.clock.now())
            if pictures.done(taps.built + 1) and status == "stopped":
                status, reason = "shown", ""
        if server is not None:
            server.terminate()
    if not taps.wired and status == "finished":
        status, reason = "not_built", "run.py returned without building a session"
    stream.write("end", status=status, reason=reason, t=taps.clock.now(), built=taps.built)


def main(argv: list[str]) -> int:
    request = json.loads(argv[0])
    project = Path.cwd().resolve()
    out = project.parent / "tuning"
    out.mkdir(exist_ok=True)
    if request["do"] == "list":
        try:
            listing = list_sessions(project)
        except BaseException as error:
            last = traceback.format_exception_only(type(error), error)[-1].strip()
            listing = {"sessions": [], "problem": f"run.py could not be read: {last}"}
        (out / "listing.json").write_text(json.dumps(listing), encoding="utf-8")
        return 0
    run_session(request, project, out)
    sys.stdout.flush()
    # The experiment's threads and windows are not waited for.
    os._exit(0)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
