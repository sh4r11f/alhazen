"""Local experiment registry and supervised subprocesses for the launcher.

Discovery reads files, never imports experiment code into the web server.
Each launch uses the experiment's own entry point and interpreter, with a
private params snapshot and media directory. Session data still belongs to
its rig: the launcher must not redefine where real/rehearsal data goes.
"""

from __future__ import annotations

import ast
import contextlib
import copy
import hashlib
import json
import logging
import os
import re
import shlex
import signal
import sqlite3
import subprocess
import sys
import threading
import uuid
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from typing import Any, Literal, cast
from urllib.parse import quote, unquote

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - Python 3.10
    import tomli as tomllib

import yaml
from pydantic import BaseModel, ConfigDict, Field

from alhazen.cli import machine_rig as mr
from alhazen.cli.launch_failure import launch_failure
from alhazen.cli.machine_rig_sync import rig_sync_view
from alhazen.cli.monitor_proxy import can_adapt as monitor_adapts
from alhazen.cli.people import Conflict as PeopleConflict
from alhazen.cli.people import PeopleError, PeopleRegistry
from alhazen.cli.rig_measurements import ANSWERS as MEASURE_ANSWERS
from alhazen.cli.rig_measurements import (
    RigMeasurementStore,
    RigMeasureRuns,
    answer_prompt,
    applied_by_run,
    check_inputs,
    companion_state,
    config_stamp,
    hear_the_interrupt,
    report_of,
)
from alhazen.cli.stop_fold import stop_report
from alhazen.cli.viewer_report import viewer_report
from alhazen.cli.workspace_schema import EVENTS_KEY, TASK_EVENTS_KEY, TASK_NAME_KEY
from alhazen.config.calibration_images import NAME_PATTERN
from alhazen.config.calibration_presets import (
    PRESET_FILE,
    CalibrationPreset,
    CalibrationPresets,
    PresetName,
    load_preset,
    preset_file,
)
from alhazen.config.experiment import experiment_stimuli, experiment_title
from alhazen.config.loader import read_utf8, validate_rig
from alhazen.config.models import (
    EYELINK_CALIBRATION_TYPES,
    MOUSE_SIM_CALIBRATION_TYPES,
    SELF_DRIVEN_CALIBRATION_TYPES,
    CalibrationTargetConfig,
    RigConfig,
    backend_ignored_fields,
    normalize_age,
    normalize_initials,
    normalize_sex,
    with_calibration_target,
)
from alhazen.config.reward_calibration import load_reward_calibration
from alhazen.config.rigs import (
    SHARED_PREFIX,
    MergedRig,
    RigRef,
    collecting_rigs,
    experiment_rig_files,
    file_rig_name,
    list_rigs,
    rig_extends,
    rig_mapping,
    shared_rig_files,
)
from alhazen.config.site import Site
from alhazen.data.atomic import replace_atomically
from alhazen.data.participants import check_participant
from alhazen.devices.stand_ins import device_identities, stand_in_refusal
from alhazen.display.drawing_size import display_check, drawing_sizes, unchecked_reason
from alhazen.errors import AlhazenError, ConfigError
from alhazen.modes import Mode, flag_refusal, real_data_refusal, window_refusal
from alhazen.modes.rehearsal import rehearsal_root

log = logging.getLogger(__name__)

MEDIA_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
}
ACTIVE = {"running", "stopping"}
# How long a stopped run gets to tear down before it is killed. Teardown is
# real work — the recorder writes trials.csv, the manifest hashes every file,
# an EyeLink transfers its EDF over the link — and on a rig it routinely
# outlasts the ten seconds this used to be. Killing early is exactly what
# loses that data, so the grace is generous; a run that has still not exited
# is then killed, and its record says so (`_force_kill`).
STOP_GRACE_S = 30


# How long a project's interpreter gets to answer a one-off question (import
# alhazen, print a schema). A cold conda env importing numpy and pydantic takes
# a few seconds; one that hangs this long is not going to answer.
CHILD_TIMEOUT_S = 20
# What `add()` asks the project's interpreter, as a single -c program: which
# alhazen it can import, which Python it is, which shared rigs that alhazen
# ships (name and absolute file), and which PsychoPy it has. JSON on the last
# line so the answer survives anything the import itself prints.
#
# The shared rigs are asked of the PROJECT's alhazen, not read from the
# workspace's own: the two may be different versions, and `--rig alhazen/lab`
# in a launched run means the lab the project's alhazen ships. An alhazen from
# before shared rigs has no module to list them, which is "none", not a
# failure; a module that is there but fails to import is a broken
# installation, and raises like any other import here.
#
# PsychoPy is looked for, never imported: importing it takes seconds and
# starts things (its preferences, audio and window libraries), and all the
# page needs is whether a launch that opens a window can find it. find_spec
# locates the package without running it; its version comes from the
# installed distribution's metadata (the distribution and the import are both
# named psychopy, so no look-alike can answer). null: not importable here.
# "unknown": a psychopy package with no installed metadata (a bare source
# tree on the path) — present, but of no known version. The probe uses
# importlib itself rather than alhazen.version because it runs under the
# project's alhazen, which may be older than any helper this one has.
INTERPRETER_PROBE = """\
import importlib.util, json, sys
from importlib.metadata import PackageNotFoundError, version
import alhazen
if importlib.util.find_spec("alhazen.config.rigs") is None:
    shared = []
else:
    from alhazen.config.rigs import shared_rig_files
    shared = [{"name": n, "path": str(p.resolve())} for n, p in shared_rig_files().items()]
psychopy = None
if importlib.util.find_spec("psychopy") is not None:
    try:
        psychopy = version("psychopy")
    except PackageNotFoundError:
        psychopy = "unknown"
calibration = None
if importlib.util.find_spec("alhazen.config.calibration_images") is not None:
    from alhazen.config.calibration_images import IMAGE_DIR, image_names
    from alhazen.config.models import CalibrationTargetConfig
    calibration = {"dir": str(IMAGE_DIR.resolve()), "images": list(image_names()),
                   "defaults": CalibrationTargetConfig().model_dump(mode="json"),
                   "presets": importlib.util.find_spec("alhazen.config.calibration_presets")
                              is not None}
capabilities = None
if importlib.util.find_spec("alhazen.cli.capabilities") is not None:
    from alhazen.cli.capabilities import CAPABILITIES
    capabilities = sorted(CAPABILITIES)
measurements = None
if importlib.util.find_spec("alhazen.modes.measure_jobs") is not None:
    try:
        from alhazen.modes.measure_jobs import catalog, installed_jobs
        measurements = {"jobs": catalog(installed_jobs())}
    except Exception as error:
        measurements = {"error": f"{type(error).__name__}: {error}"}
print(json.dumps({"alhazen": alhazen.__version__, "python": sys.version, "shared_rigs": shared,
                  "psychopy": psychopy, "calibration_targets": calibration,
                  "measurements": measurements, "capabilities": capabilities}))
"""
# Said wherever a project registered before the probe asked for shared rigs
# is missing them: its record has no list, which is not the same as an empty
# one, and re-registering is what fills it in.
REGISTER_AGAIN = (
    "This project was registered before the workspace listed alhazen's shared rigs, so "
    "none are offered for it: open Project settings and save, to register it again"
)


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load_record(path: Path, kind: type) -> Any:
    """Read one of the workspace's JSON files, naming it when it cannot be read.

    A corrupt projects.json or run.json used to surface as a raw
    JSONDecodeError ("Expecting value: line 1 column 1") with no file name in
    it — and a workspace has one registry plus a run.json per run to choose
    from. The person at the rig needs the path to fix or move.
    """
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:  # JSONDecodeError and UnicodeDecodeError both are
        raise ValueError(
            f"Cannot read {path}: {exc}. Fix or move the file, then start the dashboard again."
        ) from exc
    if not isinstance(value, kind):
        raise ValueError(f"Cannot read {path}: expected a JSON {kind.__name__}")
    return value


def _child_env(project: dict[str, Any]) -> dict[str, str]:
    """The environment a project's interpreter runs in: its own paths, then ours.

    The project's ``src/`` and root come first so a src-layout checkout works
    without an editable install. The launcher's own checkout is deliberately
    NOT added. From an installed wheel that directory is the launcher's whole
    site-packages, and putting it first on the path of the *project's*
    interpreter — possibly another env or another Python version — shadowed
    the project's pinned alhazen and every package beside it (a numpy built
    for another interpreter fails to import). The project's interpreter must
    have alhazen installed itself; ``probe_interpreter`` checks that when the
    project is registered, which is the moment the message can still be acted on.
    """
    env = os.environ.copy()
    root = Path(project["path"])
    inherited = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join(
        [str(root / "src"), str(root)] + ([inherited] if inherited else [])
    )
    # What the child prints is read here as UTF-8 (its answers, its errors,
    # the console log of a run). Left alone, a Python on Windows writes a
    # pipe or a file in the ANSI code page: an "é" in a path, or the dash in
    # a message, then arrives as a byte that is not UTF-8.
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def probe_interpreter(python: str, project_path: str) -> dict[str, Any]:
    """Which alhazen and which Python does this interpreter have, which
    shared rigs does that alhazen ship, and which PsychoPy is installed
    beside it? Refuse if it has no alhazen; a missing PsychoPy is recorded,
    not refused (a project may only ever simulate or record movies).

    Run in the same environment a launch gets, so what is checked is what a
    run would import. Every failure is a ValueError that names the
    interpreter and says what to install, because the alternative is a
    registration that looks fine and a launch that dies on ``import alhazen``.
    """
    env = _child_env({"path": project_path})
    try:
        result = subprocess.run(
            [python, "-c", INTERPRETER_PROBE],
            cwd=project_path,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=CHILD_TIMEOUT_S,
        )
    except OSError as exc:
        raise ValueError(f"Cannot run the Python interpreter {python}: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ValueError(
            f"The Python interpreter {python} did not answer within {CHILD_TIMEOUT_S} s; "
            "check that it starts from a terminal"
        ) from exc
    if result.returncode:
        raise ValueError(
            f"The Python interpreter {python} cannot import alhazen: "
            f"{result.stderr.strip()[-2000:]}\n"
            "Install alhazen-vision in that environment (pip install alhazen-vision), "
            "or choose the interpreter that has it in Project settings."
        )
    lines = result.stdout.strip().splitlines()
    unexpected = f"Unexpected reply from {python} while checking alhazen: {result.stdout[-500:]!r}"
    try:
        report = json.loads(lines[-1])
        shared = [{"name": str(r["name"]), "path": str(r["path"])} for r in report["shared_rigs"]]
        return {
            "alhazen_version": report["alhazen"],
            "python_version": report["python"],
            # Name and absolute file of each shared rig the project's alhazen
            # ships. Kept in the project record: the page lists them, a launch
            # checks against them, and the workspace merges a rig that
            # `extends` one over exactly that file (_shared_rigs).
            "shared_rigs": shared,
            # The interpreter's PsychoPy version, or None when it has none.
            # The page warns before a launch that would open a PsychoPy
            # window without it (workspace.js). A record without the key was
            # registered before the probe asked, which is "unknown" there, not
            # "not installed".
            "psychopy_version": None if report["psychopy"] is None else str(report["psychopy"]),
            # The calibration-target choice the project's alhazen offers: its
            # pictures' folder and names, and the setting's defaults; None for
            # an alhazen from before the choice (and for a record registered
            # before the probe asked), which the page then does not offer.
            "calibration_targets": _calibration_offer(report.get("calibration_targets")),
            # What the project's command line can be asked to record
            # (alhazen.cli.capabilities): [] for an alhazen from before the
            # list, which records no experimenter in its session folders.
            "capabilities": _capabilities(report.get("capabilities")),
            # The measurements its alhazen and installed packages offer for
            # Measure rig, in run order; None for an alhazen from before they
            # were selectable (the page then shows the fixed list it runs).
            # A provider that failed to load is recorded, not fatal: the
            # project can still run everything else.
            **_measurement_offer(report.get("measurements")),
        }
    except (IndexError, ValueError, KeyError, TypeError) as exc:
        raise ValueError(unexpected) from exc


def _capabilities(reported: Any) -> list[str]:
    """The probe's capability names, checked to be plain names."""
    if reported is None:
        return []
    if not isinstance(reported, list) or not all(
        isinstance(name, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,40}", name) for name in reported
    ):
        raise ValueError(f"unexpected capabilities {reported!r}")
    return sorted(reported)


def records_experimenter(project: dict[str, Any]) -> bool | None:
    """Whether the project's alhazen records an experimenter in its session
    folders: True, False, or None when its registration predates the
    question (Project settings → save asks again)."""
    capabilities = project.get("capabilities")
    if capabilities is None:
        return None
    return "experimenter" in capabilities


def trains(project: dict[str, Any]) -> bool:
    """Whether the project's alhazen runs training-ladder stages
    (``--mode training``): its probe reported the "training-mode"
    capability. False when unknown (a registration made before probes)."""
    capabilities = project.get("capabilities") or []
    return "training-mode" in capabilities


def records_demographics(project: dict[str, Any]) -> bool | None:
    """Whether the project's alhazen records the subject's age and sex in its
    session folders (``--age``, ``--sex``): True, False, or None when its
    registration predates the question (Project settings → save asks again)."""
    capabilities = project.get("capabilities")
    if capabilities is None:
        return None
    return "subject-demographics" in capabilities


def takes_site(project: dict[str, Any]) -> bool | None:
    """Whether the project's alhazen takes a session's recording site
    (``--site-*``, the "session-site" capability): True, False, or None when
    its registration predates the question."""
    capabilities = project.get("capabilities")
    if capabilities is None:
        return None
    return "session-site" in capabilities


def launch_site(project: dict[str, Any], request: Launch) -> Site | None:
    """The recording site a launch names, checked, or None for none. Refused
    for a launch that runs no trials, and for a project whose alhazen would
    drop it: a site the session does not record is not a site it ran at."""
    if request.site is None:
        return None
    if request.mode not in {m.value for m in Mode} or not Mode(request.mode).runs_trials:
        raise ValueError("A recording site is for a mode that runs trials")
    if not takes_site(project):
        raise ValueError(
            f"{project.get('name') or 'This experiment'}’s alhazen "
            f"({project.get('alhazen_version') or 'version unknown'}) does not take a "
            f"recording site. Update its alhazen, or clear the Site fields"
        )
    try:
        return Site.from_json({**request.site, "source": "operator"})
    except ValueError as exc:
        raise ValueError(f"The recording site is not valid: {exc}") from exc


def takes_rig_origin(project: dict[str, Any]) -> bool:
    """Whether the project's alhazen records where a session's rig came from
    (``--rig-origin``, the "rig-origin" capability). An older one runs the
    session's rig file just the same; its session.json then says nothing of
    the machine, and the workspace's run record still does."""
    return "rig-origin" in _capabilities(project.get("capabilities"))


def takes_live_streams(project: dict[str, Any]) -> bool:
    """Whether the project's alhazen can start the live monitor with its gaze
    traces or eye camera off (``--gaze-traces``/``--eye-camera``): its probe
    reported the "live-streams" capability. False when unknown."""
    return "live-streams" in (project.get("capabilities") or [])


def _calibration_offer(reported: Any) -> dict[str, Any] | None:
    """The probe's calibration-target answer, checked: a folder, picture
    names that can never be paths, and the defaults; None when the project's
    alhazen has no such choice. Anything else is an unexpected reply."""
    if reported is None:
        return None
    names = [str(name) for name in reported["images"]]
    if not all(NAME_PATTERN.fullmatch(name) for name in names):
        raise ValueError(f"unexpected calibration picture names {names!r}")
    return {
        "dir": str(reported["dir"]),
        "images": names,
        "defaults": dict(reported["defaults"]),
        "presets": reported.get("presets") is True,
    }


# What a measurement key may be (alhazen.modes.measure_jobs.KEY_CHARS): it
# becomes a command-line value, so nothing else from a reply gets through.
MEASUREMENT_KEY = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)+")
# A selection longer than this is not a selection anyone made by hand.
MAX_MEASUREMENTS = 64


def _measurement_offer(reported: Any) -> dict[str, Any]:
    """The probe's measurement catalog, checked: plain keys, groups and
    titles as text, prerequisites that name listed keys. ``measurements`` is
    None for an alhazen without selectable measurements; a provider that
    could not load is kept as ``measurements_error`` beside an empty list."""
    if reported is None:
        return {"measurements": None, "measurements_error": None}
    if "error" in reported:
        return {"measurements": [], "measurements_error": str(reported["error"])}
    jobs: list[dict[str, Any]] = []
    for entry in reported["jobs"]:
        key = str(entry["key"])
        if not MEASUREMENT_KEY.fullmatch(key):
            raise ValueError(f"unexpected measurement key {key!r}")
        jobs.append(
            {
                "key": key,
                "group": str(entry["group"]),
                "title": str(entry["title"]),
                "description": str(entry.get("description", "")),
                "order": int(entry["order"]),
                "needs": [str(n) for n in entry.get("needs", [])],
                "requires": [str(r) for r in entry.get("requires", [])],
                "provider": str(entry.get("provider", "alhazen")),
                "inputs": [str(i) for i in entry.get("inputs", [])],
                # The inputs read during the run (a beaker's volume), never offered as
                # parameters to give in advance (an older catalog: not said).
                "results": [str(r) for r in entry.get("results", [])],
                # "required" / "optional" / "none": whether the measurement is
                # of a person or animal in the chair (an older catalog: none).
                "subject": str(entry.get("subject", "none")),
                # What in the rig its result bears on (an older catalog: not said).
                "affects": [str(a) for a in entry.get("affects", [])][:8],
            }
        )
    keys = {job["key"] for job in jobs}
    for job in jobs:
        if set(job["requires"]) - keys:
            raise ValueError(f"measurement {job['key']} requires one that is not listed")
    return {"measurements": jobs, "measurements_error": None}


def check_measurements(project: dict[str, Any], mode: str, selected: list[str] | None) -> None:
    """Refuse a measurement selection the project's run.py would refuse,
    before a run record exists — the server's check, whatever the page sent.

    Only Measure rig takes measurements. A project whose alhazen offers them
    must name at least one: an empty selection is not "everything". Each
    must be one its alhazen listed, once, with its prerequisites selected
    too. A project whose alhazen predates them takes none.
    """
    offered = project.get("measurements")
    if mode != Mode.MEASURE.value:
        if selected:
            raise ValueError("Only Measure rig takes a selection of measurements")
        return
    if offered is None:
        if selected:
            raise ValueError(
                f"{project['name']}'s alhazen runs Measure rig's fixed list and cannot choose "
                "measurements; update its alhazen, then open Project settings and save"
            )
        return
    if not selected:
        raise ValueError("Choose at least one measurement for Measure rig")
    if len(selected) > MAX_MEASUREMENTS:
        raise ValueError("Too many measurements selected")
    by_key = {job["key"]: job for job in offered}
    seen: set[str] = set()
    for key in selected:
        if key in seen:
            raise ValueError(f"The measurement {key} is selected twice")
        if key not in by_key:
            raise ValueError(f"{key} is not a measurement {project['name']}'s alhazen offers")
        seen.add(key)
    for key in selected:
        missing = [need for need in by_key[key]["requires"] if need not in seen]
        if missing:
            titles = ", ".join(by_key[need]["title"] for need in missing)
            raise ValueError(f"{by_key[key]['title']} needs {titles} in the same run")


def check_measure_options(project: dict[str, Any], request: Launch) -> None:
    """Refuse Measure rig parameters or dashboard answers the project's alhazen cannot
    take, or parameters its selected measurements do not list (rig_measurements
    .check_inputs, the Rigs page's check)."""
    wants = bool(request.measure_inputs) or request.measure_answers != "rig"
    if request.measure_answers not in {"rig", "dashboard"}:
        raise ValueError("Say where the prompts are answered: at the rig or on the dashboard")
    if not wants:
        return
    if request.mode != Mode.MEASURE.value or not request.measurements:
        raise ValueError("Only Measure rig takes measurement parameters and answers")
    if "measure-answers" not in (project.get("capabilities") or []):
        raise ValueError(
            f"{project['name']}'s alhazen asks at the rig and takes no parameters in advance; "
            "update its alhazen, then open Project settings and save"
        )
    check_inputs(
        project.get("measurements") or [], list(request.measurements), request.measure_inputs
    )


def measurement_subject(project: dict[str, Any], request: Launch) -> str | None:
    """The subject ID a Measure rig launch passes on (--sub), or None.

    Only measurements of the person or animal in the chair take one (the
    tracker's calibration and accuracy, a vergence check): those are refused
    without it, since a gaze measurement nobody can attribute is not one.
    Every other measurement is of the machine and takes no subject, even
    when the form holds one."""
    if request.mode != Mode.MEASURE.value or not request.measurements:
        return None
    by_key = {job["key"]: job for job in project.get("measurements") or []}
    needs = [
        by_key[k]["title"]
        for k in request.measurements
        if by_key.get(k, {}).get("subject") == "required"
    ]
    wants = needs or [
        by_key[k]["title"]
        for k in request.measurements
        if by_key.get(k, {}).get("subject") == "optional"
    ]
    subject = request.subject.strip()
    if needs and not subject:
        raise ValueError(f"{', '.join(needs)} measure the subject in the chair: give a subject ID")
    return subject if wants and subject else None


def measurement_status(run_dir: Path) -> dict[str, Any] | None:
    """A Measure rig run's queue, as its child last wrote it; None when there
    is none (yet), or the file is not one this can read."""
    path = run_dir / "measure-status.json"
    try:
        if not path.is_file() or path.stat().st_size > 1_000_000:
            return None
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def calibration_picture(project: dict[str, Any], name: str) -> Path:
    """The file of one of a project's calibration pictures, for the page's
    preview: only a name the project's alhazen listed when it was registered,
    from the folder it named — never a path the request spells out."""
    offer = project.get("calibration_targets")
    if not offer:
        raise FileNotFoundError(f"{project['name']}'s alhazen ships no calibration pictures")
    if not NAME_PATTERN.fullmatch(name) or name not in offer["images"]:
        raise FileNotFoundError(f"{name!r} is not one of the calibration pictures")
    folder = Path(offer["dir"])
    target = path_inside(folder, f"{name}.png")
    if not target.is_file():
        raise FileNotFoundError(
            f"calibration picture {name!r} is missing from {folder}; the project's alhazen "
            "has been reinstalled or moved — open Project settings and save, to register it again"
        )
    return target


class CalibrationChoice(BaseModel):
    """The calibration target a launch asks for, over the rig's own setting:
    run.py's --calibration-target, --calibration-images, --calibration-motion.
    Each None leaves the rig's choice."""

    model_config = ConfigDict(extra="forbid")
    appearance: Literal["standard", "images", "random_images"] | None = None
    images: list[str] | None = None
    motion: Literal["still", "pulse", "ring_shrink", "ring_knock"] | None = None


def _calibration_arguments(
    choice: CalibrationChoice | None, preset: str | None = None
) -> list[str]:
    """The run.py flags for a launch's calibration-target choice."""
    if preset is not None:
        if choice is not None:
            raise ValueError("choose a calibration preset or a calibration target override")
        return ["--calibration-preset", preset]
    if choice is None:
        return []
    args: list[str] = []
    if choice.appearance is not None:
        args += ["--calibration-target", choice.appearance]
    if choice.images is not None:
        args += ["--calibration-images", ",".join(choice.images)]
    if choice.motion is not None:
        args += ["--calibration-motion", choice.motion]
    return args


def _shared_rigs(project: dict[str, Any]) -> dict[str, Path] | None:
    """The shared rigs the project's alhazen ships, name to file, as its
    registration recorded them; None for a project registered before the
    record had them (REGISTER_AGAIN), which is not the same as having none."""
    recorded = project.get("shared_rigs")
    if recorded is None:
        return None
    return {entry["name"]: Path(entry["path"]) for entry in recorded}


def _read_schema(project: dict[str, Any], task: str | None = None) -> dict[str, Any]:
    """One read of a task's parameter schema, in the project's own interpreter:
    the task named, or run.py's only or default one."""
    try:
        result = subprocess.run(
            [
                project["python"],
                "-m",
                "alhazen.cli.workspace_schema",
                str(Path(project["path"]) / "run.py"),
                *([task] if task is not None else []),
            ],
            cwd=project["path"],
            env=_child_env(project),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=CHILD_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("Reading the task's parameter choices timed out") from exc
    if result.returncode:
        raise ValueError(f"Cannot read task parameter choices: {result.stderr[-2000:]}")
    return json.loads(result.stdout)


def path_inside(root: Path, relative: str) -> Path:
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError("Path must stay inside its project or run directory")
    return path


def parse_parameters(text: str) -> dict[str, Any]:
    try:
        value = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid parameter YAML: {exc}") from exc
    if not isinstance(value, dict) or any(not isinstance(k, str) for k in value):
        raise ValueError("Parameters must be a YAML mapping with string keys")
    # Reject YAML-specific objects (dates, sets, cycles) before handing to the browser.
    try:
        json.dumps(value, allow_nan=False)
    except (ValueError, TypeError) as exc:
        raise ValueError(
            "Parameters must contain finite numbers and JSON-compatible values"
        ) from exc
    return value


TASK_PRESET_DIR = "configs/task-presets"


def _setup_name(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _-]{0,63}", value):
        raise ValueError(
            "Enter a name of up to 64 letters, numbers, spaces, hyphens or underscores"
        )
    return value.strip()


# The last exception of a child's traceback when it is one of alhazen's own
# (alhazen.errors), with its message to the end of the output.
_ALHAZEN_ERROR = re.compile(r"^alhazen\.errors\.\w+: (?![\s\S]*^Traceback )([\s\S]+)\Z", re.M)


def _config_stamp(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


TASK_TABLE_SHAPE = (
    "run.py's tasks= must name a module-level dict literal, "
    'TASKS = {"name": (TaskClass, "configs/params.yaml"), ...}, passed as '
    "run_experiment(tasks=TASKS), for the workspace to list the tasks without importing "
    "the experiment"
)


def _called_name(call: ast.Call) -> str | None:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    return getattr(func, "attr", None)


def _module_assignment(tree: ast.Module, name: str) -> ast.expr | None:
    """The value bound to `name` at run.py's top level, or None."""
    for node in tree.body:
        if isinstance(node, ast.Assign):
            if any(isinstance(target, ast.Name) and target.id == name for target in node.targets):
                return node.value
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == name
        ):
            return node.value
    return None


def _params_path(tree: ast.Module, node: ast.expr) -> str | None:
    """A task table entry's params file, relative to the project, when the
    file alone says what it is; otherwise None.

    Two forms are read. A string, as written: relative to the directory the
    session is started from, which the launcher sets to the project. And the
    form amodal-averaging's run.py uses for its own defaults, ``HERE /
    "configs" / "task.yaml"``: a chain of ``/`` whose left end is a
    module-level name bound from ``__file__`` (``HERE = Path(__file__).parent``)
    and whose other operands are strings — relative to run.py's folder, which
    is the project, and so found wherever the command is typed. A left end
    bound to anything else (a data root, a home directory) is not the
    project's folder and is not guessed at.
    """
    parts: list[str] = []
    while isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        if not (isinstance(node.right, ast.Constant) and isinstance(node.right.value, str)):
            return None
        parts.insert(0, node.right.value)
        node = node.left
    if isinstance(node, ast.Constant) and isinstance(node.value, str) and not parts:
        text = node.value
    elif isinstance(node, ast.Name) and parts:
        bound = _module_assignment(tree, node.id)
        if bound is None or not any(
            isinstance(inner, ast.Name) and inner.id == "__file__" for inner in ast.walk(bound)
        ):
            return None
        text = "/".join(parts)
    else:
        return None
    # Posix form on every OS, like the rigs and presets it is matched against.
    # `Path.as_posix()` alone would not do it: on macOS and Linux a backslash
    # is a filename character, so a table written on Windows as
    # "configs\\x.yaml" would keep its backslash there and never match the
    # preset menu.
    return PureWindowsPath(text).as_posix()


def project_tasks(root: Path) -> dict[str, Any]:
    """The tasks a project's run.py declares, read from the file without running it.

    An experiment that ships several tasks writes them as a module-level dict
    literal and hands it to alhazen: ``TASKS = {"mt-tuning": (MTTuningTask,
    "configs/task-tuning.yaml"), ...}`` then ``run_experiment(tasks=TASKS)``.
    Reading the literal — the way rigs and scripts are
    found, by looking at files — is what lets the page list the tasks and each
    one's params file without starting the project's interpreter on every
    poll. A ``tasks=`` this cannot read is reported in ``error`` with what
    run.py must look like, never shown as "one task": a launch of such a
    project is refused with the same words (`Workspace._task_for`).

    Returns ``{"tasks": [{"name", "params"}, ...], "default": name, "error":
    None}``; a run.py declaring one task (``task_class=``) gives an empty
    list and no default. ``default`` is the task the Task menu opens on:
    run.py's ``default_task=``, else the first declared. ``default_task=`` was
    deprecated in run_experiment in alhazen 2.5 and removed in 3.0, but the
    project runs on its own pinned alhazen: a project on 2.x may still pass
    it, and there it is still that experiment's own answer to which task to
    offer first, so it is still read and checked here. (On 3.0 the run.py
    itself refuses it, and the launch says so.) It only preselects: every launch sends the
    task chosen in the menu as ``--task`` (`Workspace._task_for`), so no
    session started here relies on run.py's default.

    ``params`` is the task's params file relative to the project, in posix
    form: a string as written, or run.py's own-folder form ``HERE /
    "configs" / "x.yaml"`` (`_params_path`). It is None when the table gives
    none or gives it as an expression the file alone cannot evaluate.
    """
    empty: dict[str, Any] = {"tasks": [], "default": None, "error": None}
    run_py = root / "run.py"
    if not run_py.is_file():
        return empty
    try:
        tree = ast.parse(run_py.read_text(encoding="utf-8"))
    except (SyntaxError, UnicodeDecodeError) as exc:
        return {**empty, "error": f"run.py cannot be read for its tasks: {exc}"}
    call = next(
        (
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and _called_name(node) == "run_experiment"
        ),
        None,
    )
    keywords = {kw.arg: kw.value for kw in call.keywords if kw.arg} if call is not None else {}
    table_node = keywords.get("tasks")
    if table_node is None:
        return empty
    if not isinstance(table_node, ast.Name):
        return {**empty, "error": TASK_TABLE_SHAPE}
    table = _module_assignment(tree, table_node.id)
    if not isinstance(table, ast.Dict):
        return {**empty, "error": TASK_TABLE_SHAPE}
    tasks: list[dict[str, Any]] = []
    for key, value in zip(table.keys, table.values, strict=True):
        if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
            return {**empty, "error": TASK_TABLE_SHAPE}
        params = None
        if isinstance(value, ast.Tuple | ast.List) and len(value.elts) >= 2:
            params = _params_path(tree, value.elts[1])
        tasks.append({"name": key.value, "params": params})
    if not tasks:
        return {**empty, "error": "run.py's tasks= table is empty; name at least one task"}
    names = [task["name"] for task in tasks]
    default_node = keywords.get("default_task")
    default = names[0]
    if default_node is not None:
        if isinstance(default_node, ast.Name):
            default_node = _module_assignment(tree, default_node.id)
        if not (isinstance(default_node, ast.Constant) and isinstance(default_node.value, str)):
            return {
                **empty,
                "error": "run.py's default_task= must be a string literal, or a module-level "
                "name bound to one",
            }
        default = default_node.value
        if default not in names:
            return {
                **empty,
                "error": f"run.py's default_task {default!r} is not one of its tasks: "
                f"{', '.join(names)}",
            }
    return {"tasks": tasks, "default": default, "error": None}


PARAMETERS_SHAPE = (
    "run.py's PARAMETERS must be a module-level dict literal naming each entry of the Task "
    'parameters menu: {"Main": ("task-name", HERE / "configs" / "task.yaml"), ...}, or '
    '{"Main": "configs/task.yaml"} for a run.py with one task; None for a path means the '
    "task's own defaults"
)


def _short_parameter_name(path: str) -> str:
    """A parameter file's name without configs/, its task- or params- prefix
    and its .yaml/.yml ending: configs/task-pilot.yaml is "pilot". A file in
    a subfolder keeps the subfolder (configs/presets/task-x.yaml is
    "presets/x")."""
    inside = path.removeprefix("configs/")
    folder, _, file = inside.rpartition("/")
    file = re.sub(r"\.ya?ml$", "", file)
    file = re.sub(r"^(task|params)-", "", file)
    return f"{folder}/{file}" if folder else file


def _derived_parameter_sets(configs: list[str], declared: dict[str, Any]) -> list[dict[str, Any]]:
    """The Task parameters menu for a run.py that declares no PARAMETERS.

    Nothing is guessed. With a task table, each task is offered on its own
    file (by the task's name; on no file when its entry names none, or names
    one the project lacks), and every other file is offered once per task as
    "<task> · <file>", because the file alone does not say which task it is
    for. Without one, every file is offered by its short name.
    """
    shorts = [_short_parameter_name(path) for path in configs]
    labels = {
        path: (path if shorts.count(short) > 1 else short)
        for path, short in zip(configs, shorts, strict=True)
    }
    tasks = declared["tasks"]
    if not tasks:
        return [{"label": labels[path], "task": None, "params": path} for path in configs]
    own = {task["params"] for task in tasks if task["params"] in configs}
    sets: list[dict[str, Any]] = []
    for task in tasks:
        entry: dict[str, Any] = {
            "label": task["name"],
            "task": task["name"],
            "params": task["params"] if task["params"] in configs else None,
        }
        if task["params"] and task["params"] not in configs:
            entry["missing"] = task["params"]
        sets.append(entry)
    for path in configs:
        if path in own:
            continue
        for task in tasks:
            sets.append(
                {"label": f"{task['name']} · {labels[path]}", "task": task["name"], "params": path}
            )
    return sets


LADDERS_SHAPE = (
    "run.py's LADDERS must be a module-level dict literal naming each training ladder's "
    'file, like LADDERS = {"Pursuit (monkey)": HERE / "configs" / "training-pursuit.yaml"}'
)


def project_ladders(root: Path, declared: dict[str, Any]) -> dict[str, Any]:
    """The experiment's training ladders (alhazen.training.ladder), read from
    run.py's ``LADDERS`` without running it, each file loaded with this
    alhazen's ladder model.

    Returns ``{"ladders": [{"label", "file", "name", "title", "description",
    "stages": [...]}], "error": None}``; ``error`` says what to fix when the
    table or a file cannot be read (the ladders that can be read are still
    offered). Whether a stage's overrides suit its task is the project's own
    alhazen's to say, when the launch (or its estimate) resolves the stage.
    """
    from alhazen.training.ladder import load_ladder

    run_py = root / "run.py"
    if declared.get("error") or not run_py.is_file():
        return {"ladders": [], "error": None}
    try:
        tree = ast.parse(run_py.read_text(encoding="utf-8"))
    except (SyntaxError, UnicodeDecodeError):
        return {"ladders": [], "error": None}  # project_tasks reports it already
    node = _module_assignment(tree, "LADDERS")
    if node is None:
        return {"ladders": [], "error": None}
    if not isinstance(node, ast.Dict) or not node.keys:
        return {"ladders": [], "error": LADDERS_SHAPE}
    names = [task["name"] for task in declared.get("tasks", [])]
    ladders: list[dict[str, Any]] = []
    problems: list[str] = []
    for key, value in zip(node.keys, node.values, strict=True):
        if not (isinstance(key, ast.Constant) and isinstance(key.value, str) and key.value.strip()):
            problems.append(LADDERS_SHAPE)
            continue
        label = key.value.strip()
        relative = _params_path(tree, value)
        if relative is None:
            problems.append(
                f"run.py's LADDERS[{label!r}] gives its file in a form that cannot "
                f"be read without running run.py; {LADDERS_SHAPE}"
            )
            continue
        path = path_inside(root, relative)
        try:
            ladder = load_ladder(path)
        except ConfigError as exc:
            problems.append(f"LADDERS[{label!r}]: {exc}")
            continue
        stages = []
        for index, stage in enumerate(ladder.stages):
            task = stage.task or ladder.task
            # A training task named by import path ("package.module:Class")
            # is not one of TASKS, on purpose; the project's alhazen imports
            # it when the stage runs.
            if names and task is not None and ":" not in task and task not in names:
                problems.append(
                    f"LADDERS[{label!r}] stage {stage.id!r} runs task {task!r}, which is not one "
                    f"of TASKS ({', '.join(names)})"
                )
            stages.append(
                {
                    "id": stage.id,
                    "number": index + 1,
                    "title": stage.title,
                    "description": stage.description,
                    "task": task,
                    "params": stage.params or ladder.params,
                    "overrides": stage.overrides,
                    "success": stage.success,
                    "reward": stage.reward.model_dump(mode="json", exclude_unset=True),
                    "criterion": (
                        stage.criterion.model_dump(mode="json")
                        if stage.criterion is not None
                        else None
                    ),
                }
            )
        ladders.append(
            {
                "label": label,
                "file": relative,
                "name": ladder.name,
                "title": ladder.title,
                "description": ladder.description,
                "stages": stages,
            }
        )
    return {"ladders": ladders, "error": "; ".join(problems) or None}


def project_parameter_sets(
    root: Path, configs: list[str], declared: dict[str, Any]
) -> dict[str, Any]:
    """The Task parameters menu: every parameter set the page offers, each
    with the task it runs, read from run.py without running it.

    An experiment names its menu in run.py, beside TASKS, as a module-level
    dict literal ``PARAMETERS = {"Main": ("amodal-averaging", HERE / "configs"
    / "task.yaml"), "Main (less trials)": ("amodal-averaging", HERE /
    "configs" / "task-light.yaml"), ...}``: the label shown, the task it runs
    (one of TASKS) and its parameter file, in either of TASKS' path forms
    (`_params_path`), or None for the task's own defaults. A run.py with one
    task writes the path alone. Choosing an entry chooses its task, which is
    why the page has no separate Task menu: the file and the task cannot be
    paired wrongly.

    Returns ``{"sets": [{"label", "task", "params"}, ...], "default": label,
    "error": None}``. ``default`` is the entry the menu opens on: the one
    pairing the default task with that task's own file, else the first entry
    for the default task, else (no table) task.yaml's, else the first. When
    run.py has no PARAMETERS the sets are derived from TASKS and configs/
    (`_derived_parameter_sets`); when it has one that cannot be read the
    derived sets are offered and ``error`` says what to fix, so a typo there
    never stops a session from being launched.
    """
    sets = _derived_parameter_sets(configs, declared)
    error = None
    run_py = root / "run.py"
    if not declared["error"] and run_py.is_file():
        try:
            tree = ast.parse(run_py.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            tree = None  # project_tasks reports it already
        node = _module_assignment(tree, "PARAMETERS") if tree is not None else None
        if tree is not None and node is not None:
            try:
                sets = _declared_parameter_sets(tree, node, configs, declared)
            except ValueError as exc:
                error = str(exc)
    # Files saved by the Workspace encode the task and label in their path.
    # This keeps a named copy portable without modifying an experiment's run.py.
    if not sets:
        sets = [{"label": "Task defaults", "task": declared["default"], "params": None}]
    default = _default_parameter_set(sets, declared)
    task_names = {task["name"] for task in declared["tasks"]} or {None}
    known = {entry["label"].casefold() for entry in sets}
    for path in sorted((root / TASK_PRESET_DIR).glob("task-*/preset-*.yaml")):
        if not path.is_file() or not path.resolve().is_relative_to(root):
            continue
        task = unquote(path.parent.name.removeprefix("task-")) or None
        label = unquote(path.stem.removeprefix("preset-"))
        if task in task_names and label.casefold() not in known:
            sets.append({"label": label, "task": task, "params": path.relative_to(root).as_posix()})
            known.add(label.casefold())
    return {"sets": sets, "default": default, "error": error}


def _declared_parameter_sets(
    tree: ast.Module, node: ast.expr, configs: list[str], declared: dict[str, Any]
) -> list[dict[str, Any]]:
    """run.py's PARAMETERS, checked: every label a non-empty string literal
    given once, every task one of TASKS, every path one of the project's
    parameter files. Raises ValueError naming the first entry that is not."""
    if not isinstance(node, ast.Dict) or not node.keys:
        raise ValueError(PARAMETERS_SHAPE)
    names = [task["name"] for task in declared["tasks"]]
    sets: list[dict[str, Any]] = []
    for key, value in zip(node.keys, node.values, strict=True):
        if not (isinstance(key, ast.Constant) and isinstance(key.value, str) and key.value.strip()):
            raise ValueError(PARAMETERS_SHAPE)
        label = key.value.strip()
        if any(entry["label"] == label for entry in sets):
            raise ValueError(f"run.py's PARAMETERS names {label!r} twice")
        task: str | None = None
        if names:
            if not (isinstance(value, ast.Tuple | ast.List) and len(value.elts) == 2):
                raise ValueError(
                    f"run.py's PARAMETERS[{label!r}] must be (task, params file); "
                    f"{PARAMETERS_SHAPE}"
                )
            first, value = value.elts
            if not (isinstance(first, ast.Constant) and first.value in names):
                raise ValueError(
                    f"run.py's PARAMETERS[{label!r}] names a task that is not one of TASKS "
                    f"({', '.join(names)})"
                )
            task = str(first.value)
        if isinstance(value, ast.Constant) and value.value is None:
            params = None
        else:
            params = _params_path(tree, value)
            if params is None:
                raise ValueError(
                    f"run.py's PARAMETERS[{label!r}] gives its file in a form that cannot be "
                    f"read without running run.py; {PARAMETERS_SHAPE}"
                )
            if params not in configs:
                raise ValueError(
                    f"run.py's PARAMETERS[{label!r}] names {params}, which is not one of the "
                    f"project's parameter files (configs/task*.yaml, configs/params*.yaml)"
                )
        sets.append({"label": label, "task": task, "params": params})
    return sets


def _default_parameter_set(sets: list[dict[str, Any]], declared: dict[str, Any]) -> str | None:
    """The label the Task parameters menu opens on (see project_parameter_sets)."""
    if not sets:
        return None
    if declared["tasks"]:
        default = declared["default"]
        own = next((t["params"] for t in declared["tasks"] if t["name"] == default), None)
        for entry in sets:
            if entry["task"] == default and entry["params"] == own:
                return str(entry["label"])
        for entry in sets:
            if entry["task"] == default:
                return str(entry["label"])
        return str(sets[0]["label"])
    for entry in sets:
        if entry["params"] and entry["params"].endswith("/task.yaml"):
            return str(entry["label"])
    return str(sets[0]["label"])


# The id of the Preview images action an experiment gets by declaring its
# stimuli: alhazen's own command rather than a module of the experiment's, so
# it can never be mistaken for one (theirs are "<package>.preview").
STIMULUS_PREVIEW = "alhazen.preview"


def script_actions(root: Path) -> list[dict[str, Any]]:
    """Recognise a runnable preview module by its literal argparse flags.

    A preview.py without a CLI (kde-vergence's viewer helper, for example)
    is not an image generator. Requiring --out and a __main__ guard avoids
    offering a button which runs successfully but produces nothing.

    Only preview.py is looked for. A movie.py with a command line used to
    get a **Movie script** button beside the Record movies mode, and the two
    wrote the same clips by different routes. Movies are the mode's alone
    now: it records the task's ``movie_clips``, with the form's own
    controls for scale, sheet and clip selection.

    An experiment that declares its stimuli (``[tool.alhazen] stimuli``, read
    from its pyproject.toml without importing anything) gets **Preview
    images** from alhazen instead: ``alhazen preview``, which draws every
    declared stimulus with no task and no parameter file, because neither
    changes what an experiment shows. That button replaces the one its own
    preview.py would have had. The declaration is the experiment's explicit
    statement of what to draw, and two buttons of one name would leave the
    reader guessing which draws what. A declaration that cannot be used still
    gets the button, carrying the reason as ``error``, which a launch raises:
    a missing button would read as "nothing declared" when the truth is
    "declared wrongly".
    """
    declaration = experiment_stimuli(root)
    declared = declaration.target is not None or declaration.error is not None
    actions: list[dict[str, Any]] = []
    if declared:
        actions.append(
            {
                "id": STIMULUS_PREVIEW,
                "label": "Preview images",
                "module": "alhazen",
                "params_flag": None,
                "rig_flag": True,
                "flags": ["--out", "--project", "--rig"],
                # The page hides the Task menu for it: whichever task is
                # chosen, the same images are drawn.
                "task_free": True,
                "error": declaration.error,
            }
        )
    # The experiment's own preview.py, unless the declaration above replaced it.
    sources = [] if declared else sorted((root / "src").glob("*/preview.py"))
    for source in sources:
        text = source.read_text(encoding="utf-8")
        try:
            tree = ast.parse(text)
        except SyntaxError as exc:
            # No button for a script that cannot parse — but said out loud,
            # or the missing button reads as "not a generator" when the truth
            # is "broken". The others are still offered.
            log.warning(
                "%s is not offered as a script: it does not parse (line %s: %s)",
                source,
                exc.lineno,
                exc.msg,
            )
            continue
        flags = {
            arg.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "add_argument"
            for arg in node.args
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
        }
        if "--out" not in flags or "__main__" not in text:
            continue
        module = f"{source.parent.name}.{source.stem}"
        params_flag = next((f for f in ("--params", "--task-config") if f in flags), None)
        actions.append(
            {
                "id": module,
                "label": "Preview images",
                "module": module,
                "params_flag": params_flag,
                "rig_flag": "--rig" in flags,
                "flags": sorted(flags),
                # The experiment's own script may read the task's parameter
                # file (--params / --task-config), so the Task menu, which
                # picks that file, stays.
                "task_free": False,
                "error": None,
            }
        )
    return actions


class LiveStreams(BaseModel):
    """How the live monitor's two switchable streams start for one launch:
    the Trial view's gaze traces and the eye camera image (the rig's
    ``live_monitor.gaze_traces`` and ``.camera``, which the Run page's Live
    monitor switches start from). The operator can still switch either on
    the monitor itself during the session."""

    model_config = ConfigDict(extra="forbid")
    gaze_traces: bool = True
    camera: bool = True


# The modes whose session opens a live monitor, and so take the switches.
LIVE_STREAM_MODES = frozenset({"run", "test", "simulate", "training", "measure"})

# Where the workspace remembers each rig's last Live monitor choice, in its own
# state folder (never in an experiment's files): {"<project>|<rig>": {...}}.
LIVE_STREAMS_FILE = "live-streams.json"


class Launch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project: str
    mode: str
    # Empty (the Run page, always): this machine's rig (cli/machine_rig.py),
    # changed for this session by ``rig_values``. A rig named here — an
    # experiment rig's project-relative path, or ``alhazen/<name>`` — is how
    # the workspace launched before it kept a machine rig, and still works
    # for a client that sends one; the page no longer offers the choice.
    rig: str = ""
    # The session's rig settings, complete, as the Run page's Rig section
    # left them: this machine's rig with the session's changes and its event
    # lines. None runs the machine's rig with the event lines carried from
    # the last session of the same experiment and task (``prefill``). Only
    # with ``rig`` empty.
    rig_values: dict[str, Any] | None = None
    # Which of this machine's rig configs the session runs on, by id or name (the Run
    # page's chooser); empty: the machine's default config.
    rig_config: str = ""
    parameters_yaml: str | None = None
    parameters: dict[str, Any] | None = None
    subject: str = ""
    # The subject's initials, beside the subject ID: required, like it, for
    # run and test (`_launch_initials`), and sent to run.py as --initials,
    # which records them and never puts them in a file name.
    initials: str = ""
    # A typed subject's age (years) and sex (a SUBJECT_SEXES code), both
    # optional; empty for a registered subject, whose record supplies them.
    # Sent as --age / --sex to an alhazen that records them.
    age: str = ""
    sex: str = ""
    session: int = Field(default=1, ge=1)
    # The session seed to pass as --seed, or None to pass none, so the
    # session draws a fresh one and records it (session.log, the snapshot):
    # what the command line does when no seed is typed. It used to default to
    # 0 and always be sent, so every session started here had the same trial
    # order and jitters. A typed seed is still sent, to repeat a session.
    seed: int | None = Field(default=None, ge=0)
    trials: int = Field(default=1, ge=1)
    headless: bool = False
    mouse: bool = False
    windowed: bool = False
    scale: float = Field(default=0.5, gt=0, le=1)
    sheet: bool = False
    columns: int | None = Field(default=None, ge=1)
    clips: list[str] = Field(default_factory=list)
    # Free-form arguments for the entry point, split like a shell line and
    # appended after the launcher's own flags — for a mode as much as for a
    # standalone script. An experiment that ships several tasks reads its own
    # `--task <name>` from argv before run_experiment sees the rest, and
    # cannot be launched without it; `--curriculum <path>` and `--run <n>` are
    # the runner's flags the form has no control for. What the form does
    # control may not be contradicted here (`_extra_arguments`).
    extra_args: str = ""
    # Which of the experiment's tasks to run, for a run.py that declares
    # several (`run_experiment(tasks=...)`, read by `project_tasks`); None
    # means the task the Task menu opens on, which is then sent as --task
    # like any other choice (`Workspace._task_for`). A project declaring one
    # task takes no task here — the launcher names that one itself
    # (`Workspace._one_task`) — and neither does a standalone script.
    task: str | None = None
    # The Task parameters menu entry the launch was made from, by its label
    # (`project_parameter_sets`), for the history and run.json: the run's
    # task and folder keep the task's own name, so changing a label never
    # renames anything already recorded. None from a client that sends no
    # label, and for a launch that takes no parameters.
    parameter_set: str | None = None
    # A training launch (mode "training"): the ladder, by run.py's LADDERS
    # label, and the stage, by its id (project_ladders). `rehearse` runs the
    # stage in simulate mode instead, filed under the training root's
    # rehearsal sibling: a dry run of the stage with nobody in the chair, in
    # a window unless `headless` says otherwise. None/False for every other
    # launch.
    ladder: str | None = None
    stage: str | None = None
    rehearse: bool = False
    # The calibration target for this run, when the page's choice differs
    # from the rig's (CalibrationChoice); None runs the rig's own.
    calibration_target: CalibrationChoice | None = None
    calibration_preset: PresetName | None = None
    # The measurements Measure rig runs, by key (check_measurements); None
    # for every other mode, and for a project whose alhazen predates them.
    measurements: list[str] | None = None
    # Measure rig: values declared in advance for the selected measurements'
    # parameters, "<key>.<name>" -> value (sent as --measure-input; an empty one
    # is asked during the run), and where its prompts are answered: "rig" (the
    # rig's window, as always) or "dashboard" (--measure-answers). Both only to a
    # project whose alhazen has the "measure-answers" capability.
    measure_inputs: dict[str, str] | None = None
    measure_answers: str = "rig"
    # The subject and the experimenter by their people-registry record ids
    # (cli/people.py), as the Run page selects them. The server resolves the
    # subject's ID and initials from the record — `subject` and `initials`
    # above must then be empty or the same — and records a snapshot of both
    # records with the run (`Workspace._identity`). None: a launch that
    # names no record, as every client before the registry did (typed
    # subject and initials, no experimenter).
    subject_record: str | None = None
    experimenter: str | None = None
    # The session's recording site, from the Run page's Site fields:
    # {rf_center_dva: [x, y], rf_size_dva, area, note} (alhazen.config.site),
    # sent as --site-* to a project whose alhazen takes one. None: no site.
    site: dict[str, Any] | None = None
    # How the live monitor's gaze traces and eye camera start (LiveStreams),
    # from the Run page's Live monitor switches; None from a client without
    # them, and the rig's own setting then holds.
    live_streams: LiveStreams | None = None


# Every flag `_mode_command` can emit, whichever mode. An extra argument
# naming one of these is refused: the form's controls are what the run record
# and its history show, and a `--seed 5` typed behind a seed field saying 0
# would make the record lie about the run. The runner's other flags — `--run`,
# `--curriculum`, `--live-monitor`, measure's `--skip` — are not the form's and
# pass through. `--task` is the Task menu's for a project whose run.py declares
# several tasks (`project_tasks`) and is reserved for those launches only; an
# experiment that reads its own `--task` from argv still gets it from here.
# TestCommandContract pins this set to what `_mode_command` actually emits, so
# a flag added there without joining it fails a test.
MODE_FLAGS = frozenset(
    {
        "--mode",
        "--rig",
        "--params",
        "--seed",
        "--no-live-monitor-browser",
        # The same flag as alhazen spelled it before 1.9: emitted only for a
        # project whose interpreter runs an alhazen that old (no_browser_flag).
        # alhazen 2.0 itself no longer accepts it, but the child is not this
        # alhazen, so the workspace keeps speaking its language.
        "--no-dashboard-browser",
        "--ses",
        "--sub",
        "--initials",
        "--trials-per-condition",
        "--headless",
        "--mouse",
        "--windowed",
        "--out",
        "--scale",
        "--sheet",
        "--columns",
        "--clip",
        "--screenshots",
        "--calibration-target",
        "--calibration-images",
        "--calibration-motion",
        "--calibration-preset",
        # Sent for a registry experimenter, to a project whose alhazen
        # records one (records_experimenter).
        "--experimenter",
        "--experimenter-id",
        # Sent with a subject's age and sex, to a project whose alhazen
        # records them (records_demographics).
        "--age",
        "--sex",
        # Sent with the Run page's recording site, to a project whose
        # alhazen takes one (takes_site).
        "--site-rf-center",
        "--site-rf-size",
        "--site-area",
        "--site-note",
        "--measure",
        "--measure-status",
        # Measure rig's parameters given in advance and its prompts answered on
        # the dashboard, to a project whose alhazen takes them (measure-answers).
        "--measure-input",
        "--measure-answers",
        # Sent for a training launch (--mode training, or its rehearsal):
        # the ladder and the stage the Training panel chose.
        "--ladder",
        "--stage",
        # Sent beside --params, to a project whose alhazen takes it
        # (params-source capability): the file as chosen in Task parameters.
        "--params-source",
        # Sent with the Live monitor switches, to a project whose alhazen
        # takes them (live-streams capability).
        "--gaze-traces",
        "--no-gaze-traces",
        "--eye-camera",
        "--no-eye-camera",
        # Sent with a session on this machine's rig, to a project whose
        # alhazen takes it (rig-origin capability): the JSON file saying
        # where the rig came from and what the session changed, recorded in
        # session.json's rig.origin.
        "--rig-origin",
    }
)
# The same for a standalone preview module: the flags `_script_command`
# passes it, which are what makes the run reproducible from its directory.
SCRIPT_FLAGS = frozenset({"--out", "--rig", "--params", "--task-config"})


def _simulates_the_tracker(extra_args: str) -> bool:
    """Whether a launch's extra arguments stand in for the rig's eye tracker
    (``--simulate tracker``, ``--simulate all``).

    Such a launch calibrates nothing, and run.py refuses a calibration-target
    flag beside it. The page always sends its Calibration menu's preset — the
    menu has no "none" — so with these extras every launch was refused for a
    flag the operator never chose and could not take away; the launcher
    leaves the preset out instead. A ``--simulate`` it cannot read is left to
    run.py, which says what is wrong with it.
    """
    try:
        tokens = _extra_arguments(extra_args, frozenset())
    except ValueError:
        return False
    named = None
    for at, token in enumerate(tokens):
        if token == "--simulate" and at + 1 < len(tokens):
            named = tokens[at + 1]
        elif token.startswith("--simulate="):
            named = token.split("=", 1)[1]
    names = {name.strip().lower() for name in (named or "").split(",")}
    return bool(names & {"tracker", "all"})


def _autopilot_supplies_gaze(extra_args: str) -> bool:
    """Whether a launch's extra arguments put the task's autopilot in the
    chair (``--gaze autopilot``): the one test session a rig with no window
    can run. Extras that cannot be read are left to run.py, as above."""
    try:
        tokens = _extra_arguments(extra_args, frozenset())
    except ValueError:
        return False
    gaze = None
    for at, token in enumerate(tokens):
        if token == "--gaze" and at + 1 < len(tokens):
            gaze = tokens[at + 1]
        elif token.startswith("--gaze="):
            gaze = token.split("=", 1)[1]
    return gaze == "autopilot" and _simulates_the_tracker(extra_args)


def _extra_arguments(text: str, reserved: frozenset[str]) -> list[str]:
    """The free-form arguments as argv, with any flag the launcher owns refused by name.

    A reserved flag is caught in both spellings, `--seed 5` and `--seed=5`,
    and the refusal names it, because "not allowed" alone sends the person
    at the screen back to guess which of their tokens it meant. Quoting
    errors are named too: shlex's own "No closing quotation" does not say
    which field it is talking about.
    """
    try:
        extra = shlex.split(text)
    except ValueError as exc:
        raise ValueError(f"Cannot read the extra arguments ({exc}); check their quoting") from exc
    for token in extra:
        flag = token.split("=", 1)[0]
        if flag in reserved:
            raise ValueError(
                f"{flag} is set from the dashboard controls; change it there rather than in "
                "the extra arguments"
            )
    return extra


def _alhazen_release(alhazen_version: str | None) -> tuple[int, int]:
    """The (MAJOR, MINOR) of the alhazen a project's interpreter runs, as
    registration recorded it. A version this cannot read means the record is
    not one registration wrote, so it is refused rather than guessed: either
    guess would speak to the child in a language it may not know."""
    match = re.match(r"(\d+)\.(\d+)", alhazen_version or "")
    if match is None:
        raise ValueError(
            f"Cannot tell which alhazen this project runs ({alhazen_version!r}); "
            "remove the project and register it again"
        )
    return int(match.group(1)), int(match.group(2))


# The first alhazen whose run_experiment(task_class=...) takes --task, with
# the one task's name as its only choice. A project on it or later is sent
# --task for its one task, as a project with a Task menu always is; one on an
# older alhazen is not, because its run.py would refuse the flag.
ONE_TASK_FLAG_SINCE = (2, 5)


def no_browser_flag(alhazen_version: str | None) -> str:
    """The flag that keeps a launched session from opening its own browser
    tab (the page embeds the monitor instead), spelled the way the project's
    alhazen understands it. It is `--no-live-monitor-browser` since 1.9; an
    alhazen before 1.9 knows only `--no-dashboard-browser`. 1.9 and 1.10
    accept both, and a 2.0 child refuses the old spelling, so only a child
    older than 1.9 is given it. Registration records the version, so a launch
    never dies on argparse in the child's console.
    """
    recent = _alhazen_release(alhazen_version) >= (1, 9)
    return "--no-live-monitor-browser" if recent else "--no-dashboard-browser"


def _as_the_project_reads_it(merged: MergedRig, alhazen_version: str | None) -> MergedRig:
    """A project's rig settings as the project's own alhazen will read them,
    for the workspace's check before a launch.

    The check validates with the workspace's loader, which is alhazen 2.0's,
    and 2.0 refuses a rig's `dashboard:` section: 1.9 renamed it to
    `live_monitor:`. But the child reads the rig with the project's alhazen.
    Before 1.9 that alhazen knows only `dashboard:`, and 1.9 and 1.10 still
    read it, so for a project on any of them the section is moved to its
    new name before checking — otherwise this workspace would refuse to launch
    rigs their own sessions run correctly. Only the check sees the moved
    section; the child is handed the file as written, and validates it itself.
    A project on 2.0 or later gets the settings unchanged, and 2.0's refusal,
    which names the new key. So does a rig that has both sections: every
    alhazen refuses that one, each in its own words.
    """
    values = merged.values
    if "dashboard" not in values or "live_monitor" in values:
        return merged
    if _alhazen_release(alhazen_version) >= (2, 0):
        return merged
    moved = {key: value for key, value in values.items() if key != "dashboard"}
    moved["live_monitor"] = values["dashboard"]
    return merged._replace(values=moved)


def _launch_initials(request: Launch, mode: Mode) -> str | None:
    """The subject's initials a launch passes on, as run.py records them, or
    None when it passes none.

    Only for the modes that run trials, which are the ones the page shows the
    field for; any other mode ignores what the form holds. Required for run
    and test, the modes that name a real subject — the same rule the command
    line applies, refused here first so the refusal comes before anything is
    written — and held to the same rule, in the same words
    (config.models.normalize_initials), whenever given.
    """
    if not mode.runs_trials:
        return None
    text = request.initials.strip()
    if not text:
        if mode in {Mode.RUN, Mode.TEST}:
            raise ValueError("Subject initials are required for run and test modes")
        if mode is Mode.TRAINING:
            raise ValueError("Subject initials are required for training mode")
        return None
    return normalize_initials(text)


def _run_identity(request: Launch) -> dict[str, Any]:
    """Who a launch is for, for its run record and the history ("sub-01 ·
    HD"): the subject, session and initials of a mode that runs trials, and
    nothing for any other launch. Called once the command has been built, so
    the initials have already passed their check."""
    if request.mode not in {m.value for m in Mode}:
        return {}
    mode = Mode(request.mode)
    if not mode.runs_trials:
        return {}
    if mode is Mode.TRAINING and request.rehearse:
        # A rehearsed stage is launched as simulate mode, which needs no
        # initials; held to training's rule here, it was refused for none.
        mode = Mode.SIMULATE
    return {
        "subject": request.subject.strip() or None,
        "session": request.session,
        "initials": _launch_initials(request, mode),
    }


# The line a session that runs trials prints before trial one, naming the seed
# it runs with (cli/main.py _seed_line): "seed: 2718281828 (drawn for this
# run; ...)". An empty seed field sends no --seed, so the session draws its
# own, and this line is how the workspace learns which, as it learns the live
# monitor's address from the same console. A child whose alhazen predates the
# line prints none, and the history then says "new".
SEED_LINE = re.compile(r"^seed: ([0-9]+)\b", re.MULTILINE)
# How much of the start of a console is searched for it. The line comes
# before trial one, after a few lines of summary, so it is in the first few
# kilobytes; the cap keeps a long console that never printed it from being
# read whole on every poll while its run is active.
SEED_SEARCH_BYTES = 65536
# The modes whose session draws a seed when it is given none, and prints it.
# Demo and movie take 0 when given none (the command line's own default) and
# measure takes none, so none of the three prints the line.
SEED_DRAWING_MODES = frozenset(
    {Mode.RUN.value, Mode.TEST.value, Mode.SIMULATE.value, Mode.TRAINING.value}
)


def console_seed(console: Path) -> int | None:
    """The seed a launched session printed on its console (``SEED_LINE``), or
    None when it has printed none: not yet, or never (an alhazen from before
    the line, or a console that is not there)."""
    if not console.is_file():
        return None
    with console.open("rb") as stream:
        head = stream.read(SEED_SEARCH_BYTES).decode("utf-8", errors="replace")
    match = SEED_LINE.search(head)
    return int(match.group(1)) if match else None


def seed_argument(command: list[str]) -> int | None:
    """The seed a launch's command line passed with ``--seed N``, or None when
    it passed none.

    What a run record keeps as its ``seed`` at launch, read off the command
    rather than the request so the record says what the child was actually
    told. Also how a record written before the workspace kept the field is
    read: the form then always sent a seed, 0 unless one was typed, so the
    history can show every one of those sessions ran with the same seed.
    """
    # Each token beside the one after it; the last token has no value, which
    # is what strict=False lets the shorter list end on.
    for flag, value in zip(command, command[1:], strict=False):
        if flag == "--seed" and re.fullmatch(r"[0-9]+", value):
            return int(value)
    return None


def _mode_command(
    mode: Mode,
    request: Launch,
    root: Path,
    rig: str,
    run_dir: Path,
    no_browser: str = "--no-live-monitor-browser",
    task: str | None = None,
    reserved: frozenset[str] = MODE_FLAGS,
    measure_subject: str | None = None,
    experimenter: dict[str, Any] | None = None,
    demographics: dict[str, Any] | None = None,
    training: tuple[str, str] | None = None,
    params_source: str | None = None,
    live_streams: LiveStreams | None = None,
    rig_origin: Path | None = None,
    site: Site | None = None,
) -> list[str]:
    """run.py's arguments for one of the modes: the launcher's flags, then the extras.

    ``site`` is the session's recording site (``launch_site``), sent as
    ``--site-rf-center X Y --site-rf-size D`` with its area and note when it
    has them; None sends nothing.

    ``rig_origin`` is the run folder's rig-origin.json for a session on this
    machine's rig, sent as ``--rig-origin``; None sends nothing (a rig named
    by its file, or an alhazen that does not take the flag).

    ``live_streams`` is how the live monitor's gaze traces and eye camera
    start, sent as ``--[no-]gaze-traces`` and ``--[no-]eye-camera`` for a mode
    that opens one; None sends nothing (the rig's setting holds).

    ``training`` is ``(ladder, stage)`` for a training launch — training mode,
    or simulate mode rehearsing the stage — sent as ``--ladder``/``--stage``;
    such a launch sends no ``--params`` (the stage names its own).

    ``params_source`` is the parameters as the operator chose them
    (``Workspace._params_source``), sent as ``--params-source`` beside the
    run folder's copy, so the session's messages name the file that was
    chosen and not the copy; None sends nothing (no parameters, or an
    alhazen that does not take the flag).

    Refusals come first, before anything is written to the run directory,
    in the words the person at the screen needs. TestCommandContract parses
    the launcher's part of the result with the runner's own parser, so a
    flag renamed there fails here rather than in a child's console; the
    extras ride behind it, untouched, for the experiment's run.py to read.
    """
    if request.calibration_preset is not None and _simulates_the_tracker(request.extra_args):
        request = request.model_copy(update={"calibration_preset": None})
    refusal = flag_refusal(
        mode,
        headless=request.headless,
        mouse=request.mouse,
        calibration=bool(
            _calibration_arguments(request.calibration_target, request.calibration_preset)
        ),
    )
    if refusal:
        raise ValueError(refusal)
    has_parameters = request.parameters is not None or request.parameters_yaml is not None
    if mode is Mode.MEASURE and has_parameters:
        raise ValueError("Measure rig does not use task parameters")
    extra = _extra_arguments(request.extra_args, reserved)
    if mode is Mode.TRAINING and training is None:
        raise ValueError("Training runs one stage of a ladder: choose the stage")
    if training is not None and has_parameters:
        raise ValueError(
            "A training stage names its own parameters (the ladder file); this launch sends none"
        )
    if mode in {Mode.RUN, Mode.TEST} and not request.subject.strip():
        raise ValueError("A subject ID is required for run and test modes")
    if mode is Mode.TRAINING and not request.subject.strip():
        raise ValueError("A subject ID is required for training mode")
    initials = _launch_initials(request, mode)
    output = run_dir / "media"
    command = [str(root / "run.py"), "--mode", mode.value]
    # The task right after the mode, where run_experiment's own --task reads
    # it: the Task menu's, or a one-task project's own name; none only for a
    # project on an alhazen too old to take it, or one whose extra arguments
    # name it (`Workspace._one_task`).
    if task is not None:
        command += ["--task", task]
    command += ["--rig", rig]
    if rig_origin is not None:
        command += ["--rig-origin", str(rig_origin)]
    if training is not None:
        command += ["--ladder", training[0], "--stage", training[1]]
    # No seed typed, no --seed: the session draws its own and records it,
    # and prints it on the console, where the history reads it (console_seed).
    if request.seed is not None:
        command += ["--seed", str(request.seed)]
    command += [no_browser]
    if has_parameters:
        command += ["--params", str(run_dir / "params.yaml")]
        if params_source is not None:
            command += ["--params-source", params_source]
    if mode.runs_trials:
        command += ["--ses", str(request.session)]
        if request.subject.strip():
            command += ["--sub", request.subject.strip()]
        if initials is not None:
            command += ["--initials", initials]
        # Who runs it — the registry record's name and id — for a session
        # that records it in session.json; None for any other launch.
        if experimenter is not None:
            command += ["--experimenter", experimenter["name"]]
            command += ["--experimenter-id", experimenter["record_id"]]
        # The subject's age and sex, each when recorded, for a session that
        # records them in session.json; None for any other launch.
        if demographics is not None:
            if demographics.get("age") is not None:
                command += ["--age", demographics["age"]]
            if demographics.get("sex") is not None:
                command += ["--sex", demographics["sex"]]
        if site is not None:
            x, y = site.rf_center_dva
            command += ["--site-rf-center", repr(float(x)), repr(float(y))]
            command += ["--site-rf-size", repr(float(site.rf_size_dva))]
            if site.area:
                command += ["--site-area", site.area]
            if site.note:
                command += ["--site-note", site.note]
    if mode in {Mode.TEST, Mode.SIMULATE}:
        command += ["--trials-per-condition", str(request.trials)]
    for flag in ("headless", "mouse", "windowed"):
        if getattr(request, flag):
            command += ["--" + flag]
    if mode is Mode.MOVIE:
        command += ["--out", str(output), "--scale", str(request.scale)]
        if request.sheet:
            command += ["--sheet", str(output / "all-clips.mp4")]
        if request.columns:
            command += ["--columns", str(request.columns)]
        for clip in request.clips:
            command += ["--clip", clip]
    if mode is Mode.DEMO:
        command += ["--screenshots", str(output)]
    if mode is Mode.MEASURE and request.measurements:
        for key in request.measurements:
            command += ["--measure", key]
        for name, value in sorted((request.measure_inputs or {}).items()):
            if str(value).strip():
                command += ["--measure-input", f"{name}={str(value).strip()}"]
        command += ["--measure-status", str(run_dir / "measure-status.json")]
        if request.measure_answers == "dashboard":
            command += ["--measure-answers", str(run_dir / MEASURE_ANSWERS)]
        if measure_subject is not None:
            command += ["--sub", measure_subject]
    command += _calibration_arguments(request.calibration_target, request.calibration_preset)
    if live_streams is not None and mode.value in LIVE_STREAM_MODES:
        command += ["--gaze-traces" if live_streams.gaze_traces else "--no-gaze-traces"]
        command += ["--eye-camera" if live_streams.camera else "--no-eye-camera"]
    # Last, after every flag of the launcher's own, where a typed command
    # puts them: run.py takes what is its own (a run.py that reads its own
    # `--task` before run_experiment does) and hands the rest on.
    return command + extra


def _script_command(request: Launch, root: Path, rig_path: Path, run_dir: Path) -> list[str]:
    """A standalone preview module's arguments, from the flags it declares.

    The rig, parameters and output directory are the launcher's to set (they
    are what makes the run reproducible from its directory), so the free-form
    arguments may not name them (SCRIPT_FLAGS).
    """
    action = next((s for s in script_actions(root) if s["id"] == request.mode), None)
    if action is None:
        raise ValueError("Unknown experiment mode or script")
    if action["id"] == STIMULUS_PREVIEW:
        return _stimulus_preview_command(action, request, root, rig_path, run_dir)
    command = ["-m", action["module"], "--out", str(run_dir / "media")]
    if action["rig_flag"]:
        command += ["--rig", str(rig_path)]
    if request.parameters is not None or request.parameters_yaml is not None:
        if not action["params_flag"]:
            raise ValueError("This script has no parameter-file option; use its own arguments")
        command += [action["params_flag"], str(run_dir / "params.yaml")]
    return command + _extra_arguments(request.extra_args, SCRIPT_FLAGS)


def _stimulus_preview_command(
    action: dict[str, Any], request: Launch, root: Path, rig_path: Path, run_dir: Path
) -> list[str]:
    """``alhazen preview`` for an experiment that declares its stimuli, in
    the project's own interpreter: every declared stimulus, at the chosen
    rig's scale, into the run's media folder.

    The project's own alhazen must have the command (the first release after
    2.8.0). An older one refuses it in the run's console, as ``invalid
    choice: 'preview'``. The workspace does not decide from the version it
    recorded at registration, which goes stale whenever the project
    upgrades and would refuse a development checkout that has the command.
    """
    if action["error"] is not None:
        raise ValueError(action["error"])
    if request.parameters is not None or request.parameters_yaml is not None:
        raise ValueError(
            "Preview images draws every stimulus the experiment declares, whatever the task "
            "and its parameters, so it takes no parameter file"
        )
    command = [
        "-m",
        "alhazen",
        "preview",
        "--project",
        str(root),
        "--rig",
        str(rig_path),
        "--out",
        str(run_dir / "media"),
    ]
    return command + _extra_arguments(request.extra_args, SCRIPT_FLAGS | {"--project"})


# The ``rig`` a run record carries for a session on this machine's rig, and
# its ``rig_source`` (beside "experiment" and "alhazen" for a rig named by
# an older client).
MACHINE_SPEC = "machine"


def machine_spec(machine: mr.Machine) -> str:
    """The key a rig config's remembered Live monitor switches are kept under: "machine"
    for the first config (as 3.5.0 kept them), "machine:<id>" for the others."""
    return MACHINE_SPEC if machine.legacy else f"{MACHINE_SPEC}:{machine.id}"


@dataclass
class LaunchRig:
    """The rig one launch runs on, resolved: what ``--rig`` is given, the
    settings it will run with, and, for this machine's rig, what the session
    changed and where its event lines came from.

    ``source`` is "machine" for this machine's rig, else the named rig's
    ("experiment" or "alhazen"). ``path`` is the file the child reads: the
    session's own copy in the run folder (written by `write`), the machine's
    file itself for Measure rig (which keeps what it measures beside it), or
    a named rig's file. ``spec`` is what ``--rig`` gets."""

    name: str
    source: str
    spec: str
    path: Path
    merged: MergedRig
    ref: RigRef
    machine: mr.Machine | None = None
    changes: list[dict[str, Any]] | None = None
    carried: dict[str, Any] | None = None
    events_source: dict[str, Any] | None = None
    # True when the session's copy is to be written into the run folder.
    session_copy: bool = False

    @property
    def values(self) -> dict[str, Any]:
        return self.merged.values

    def origin(self, run_id: str) -> dict[str, Any] | None:
        """session.json's ``rig.origin`` (``--rig-origin``): where the rig came
        from and what this session changed; None for a named rig."""
        if self.machine is None:
            return None
        found_lines, lines = mr.get_path(self.values, mr.EVENT_LINES)
        found_diode, diode = mr.get_path(self.values, mr.PHOTODIODE_EVENTS)
        return {
            "kind": "machine",
            "machine": self.machine.name,
            "config": self.machine.id,
            "file": str(self.machine.path),
            "sha256": self.machine.sha256,
            "changes": self.changes or [],
            "events": {
                "source": self.events_source,
                "event_lines": dict(lines) if found_lines and lines else {},
                "photodiode_events": list(diode) if found_diode and diode else [],
            },
            "workspace_run": run_id,
        }


def _machine_real_data_refusal(mode: Mode, rig: RigConfig, launch_rig: LaunchRig) -> str | None:
    """`real_data_refusal` for a session on this machine's rig: the same rule
    and the same opening words, with remedies that name the machine's rig
    rather than an experiment's files (docs/rigs.md §5, docs/workspace.md)."""
    if not mode.drives_subject or rig.real_data:
        return None
    return machine_real_data_refusal_text(mode, launch_rig.name)


def machine_real_data_refusal_text(mode: Mode, name: str) -> str:
    """The words `_machine_real_data_refusal` refuses in, for the machine's rig
    config called ``name``. The one place they are written: a launch and the
    estimate raise them, and the page is sent training's with each rig config
    (`Workspace.machine_status`), so its launch row says the same before either
    has answered."""
    what = "records real data" if mode is Mode.RUN else "drives a real subject"
    instead = (
        "To try the stage on this machine, tick Rehearse, or use Test or Simulate; their data "
        "goes to the rehearsal root."
        if mode is Mode.TRAINING
        else "To try the session on this machine, use Test or Simulate; their data goes to the "
        "rehearsal root."
    )
    lines = [
        f"{mode.value} mode {what}, and this machine's rig ({name}) is a development "
        "rig: its settings say `real_data: false`. Nothing was started and nothing was written.",
        instead,
        "If this machine is one subjects are recorded on, set `real_data: true` in this "
        "machine's rig config (Settings, Rigs, its Edit…), with a comment "
        "saying why. A session cannot change it.",
    ]
    return "\n  ".join(lines)


def _template_facts(path: Path, shared: dict[str, Path] | None) -> dict[str, Any]:
    """What the set-up form says about a rig it offers as this machine's
    starting point: the shared rig it extends, whether it collects real data,
    and its screen and tracker in a few words; ``error`` when it cannot be
    read (it is still listed, so the person sees why it cannot be chosen)."""
    try:
        merged = rig_mapping(path, shared=shared)
        rig = validate_rig(merged, path)
    except ConfigError as exc:
        return {
            "extends": None,
            "real_data": None,
            "summary": None,
            "events": [],
            "error": str(exc),
        }
    m = rig.monitor
    tracker = rig.devices.eyetracker.backend if rig.devices.eyetracker else "no eye tracker"
    summary = f"{m.width_px} × {m.height_px} px · {m.refresh_rate_hz:g} Hz · {tracker}"
    return {
        "extends": merged.extends,
        "real_data": rig.real_data,
        "summary": summary,
        "events": mr.event_names(merged.values),
        "error": None,
    }


def _describe_rigs(root: Path, shared: dict[str, Path] | None) -> list[dict[str, Any]]:
    """The Rig menu's entries: the experiment's own rigs, then the shared rigs
    its alhazen ships, each ``{name, source, path, shadowed, extends}``.

    Found by the same ``list_rigs`` the command line uses, so the menu offers
    exactly the names ``--rig`` takes, in the same order. An experiment rig's
    ``path`` is relative to the project, in posix form (see ``describe``); a
    file that resolves outside the project — a symlink out of it — is not
    offered, since a launch refuses it (``path_inside``). A shared rig's
    ``path`` is the absolute file the probe recorded. ``extends`` is the
    shared rig an experiment rig builds on; a file that cannot be read for it
    carries ``error`` instead, which the page shows, and a launch of it fails
    with the same words.
    """
    entries: list[dict[str, Any]] = []
    for ref in list_rigs(root, shared=shared or {}):
        entry: dict[str, Any] = {
            "name": ref.name,
            "source": ref.source,
            "shadowed": ref.shadowed,
            "extends": None,
        }
        if ref.source == "alhazen":
            entry["path"] = str(ref.path)
        else:
            if not ref.path.resolve().is_relative_to(root.resolve()):
                continue
            entry["path"] = ref.path.relative_to(root).as_posix()
            try:
                entry["extends"] = rig_extends(ref.path)
            except ConfigError as exc:
                entry["error"] = str(exc)
        entries.append(entry)
    return entries


def _real_data_instead(
    root: Path, shared: dict[str, Path] | None, *, windowless: bool = False
) -> list[str]:
    """What to choose instead of a Run launch refused on a development rig,
    in the page's words: the lines ``real_data_refusal`` puts between its
    first sentence and the deliberate exception.

    The rigs offered are the Rig menu's that collect real data
    (``config.rigs.collecting_rigs``, over the project's shared rigs), by the
    qualified names the menu shows; a rig file that cannot be read is named
    as left out. Called only for a refused launch.
    """
    slug = experiment_title(root).slug
    collecting, unreadable = collecting_rigs(root, shared=shared or {})
    if collecting:
        names = ", ".join(ref.qualified(slug) for ref in collecting)
        line = (
            f"To record a subject, choose a rig that collects real data in the Rig menu: {names}."
        )
    else:
        line = (
            "To record a subject, choose its machine's rig; no rig in the Rig menu collects "
            "real data."
        )
    if unreadable:
        files = ", ".join(str(ref.path) for ref in unreadable)
        line += f" Not considered, because they cannot be read: {files}."
    if windowless:
        # Test session is a person at a window, and this rig has none.
        return [
            line,
            "To try the session on this rig, choose Simulate: its display is simulated, so "
            "nobody can sit a test session at it.",
        ]
    return [line, "To try the session on this machine, choose Test session or Simulate."]


# launch.json's shape (Workspace.start); bumped only on an incompatible change.
LAUNCH_SCHEMA_VERSION = 1


def _experimenter_destination(
    project: dict[str, Any], request: Launch, identity: dict[str, Any]
) -> str | None:
    """Where a launch's experimenter is recorded: in the session folder's
    session.json when the session records one (a mode that runs trials, on
    an alhazen that takes --experimenter), else only in the workspace's own
    run records ("workspace"); None when no experimenter was chosen."""
    if identity.get("experimenter") is None:
        return None
    is_session = request.mode in {m.value for m in Mode} and Mode(request.mode).runs_trials
    if is_session and records_experimenter(project):
        return "session.json"
    return "workspace"


def _typed_demographics(request: Launch) -> dict[str, str | None]:
    """A typed subject's ``{age, sex}`` as recorded (config.models rules),
    each None when the field is empty; a ValueError in the rule's words for
    a value that breaks it."""
    age, sex = request.age.strip(), request.sex.strip()
    return {
        "age": normalize_age(age) if age else None,
        "sex": normalize_sex(sex) if sex else None,
    }


def _demographics(identity: dict[str, Any]) -> dict[str, Any] | None:
    """The launch's subject's ``{age, sex}`` from its identity snapshot, or
    None when it names no subject or records neither."""
    subject = identity.get("subject")
    if not isinstance(subject, dict):
        return None
    given = {"age": subject.get("age"), "sex": subject.get("sex")}
    return given if given["age"] is not None or given["sex"] is not None else None


def _demographics_destination(
    project: dict[str, Any], request: Launch, identity: dict[str, Any]
) -> str | None:
    """Where a launch's subject age and sex are recorded: in the session
    folder's session.json when the session records them (a mode that runs
    trials, on an alhazen that takes --age/--sex), else only in the
    workspace's own run records ("workspace"); None when neither is known."""
    if _demographics(identity) is None:
        return None
    is_session = request.mode in {m.value for m in Mode} and Mode(request.mode).runs_trials
    if is_session and records_demographics(project):
        return "session.json"
    return "workspace"


def _experiment_version(root: Path) -> dict[str, Any]:
    """``{version, version_error}`` from the experiment's pyproject.toml, read
    as text (never by importing the experiment)."""
    path = root / "pyproject.toml"
    if not path.is_file():
        return {"version": None, "version_error": "no pyproject.toml"}
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        return {"version": None, "version_error": f"cannot read {path}: {exc}"}
    version = (document.get("project") or {}).get("version")
    if not isinstance(version, str) or not version:
        return {"version": None, "version_error": "pyproject.toml gives no [project] version"}
    return {"version": version, "version_error": None}


def _merged_rig_text(launched: str, merged: MergedRig) -> str:
    """A run folder's rig.yaml for a rig that extends a shared one: the merged
    settings as YAML, headed by where each half came from. What ran is then
    readable from the run folder alone, without the shared file of whichever
    alhazen was installed that day."""
    header = (
        f"# The rig this run was launched with ({launched}): the experiment's file,\n"
        f"# merged over alhazen's shared rig '{merged.extends}' ({merged.base}).\n"
        "# The experiment's file as written is rig-source.yaml, beside this one.\n"
    )
    return header + yaml.safe_dump(merged.values, sort_keys=False, allow_unicode=True)


# Fields of a project record that are the workspace's own, not the probe's:
# kept when the experiment is registered again (`Workspace.add`).
MANAGED_FIELDS = ("meta", "archived", "registered")


def _reward_calibration_summary(rig_path: Path) -> dict[str, Any] | str | None:
    """The rig's reward calibration for the Rig summary: each measured width
    with its µL per pulse, line, voltage and date. Read-only."""
    try:
        calibration = load_reward_calibration(rig_path)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        return f"cannot be read: {exc}"
    if not calibration:
        return None
    return {
        str(width): {
            key: entry.get(key) for key in ("ul_per_pulse", "line", "voltage", "measured_at")
        }
        for width, entry in sorted(calibration["widths"].items())
    }


def path_as_sent(text: str) -> str:
    """The path a request names. The dashboard sends a path exactly as its
    chooser returned it, and a folder's name can end in a space, so the text
    is used as it is when something is there; only when nothing is does the
    space around it go (a caller that sent stray whitespace)."""
    stripped = text.strip()
    if text == stripped:
        return text
    try:
        there = Path(text).expanduser().exists()
    except (OSError, RuntimeError, ValueError):
        there = False
    return text if there else stripped


class Workspace:
    def __init__(self, directory: Path):
        self.directory = directory.expanduser().resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        (self.directory / "runs").mkdir(exist_ok=True)
        self.lock = threading.RLock()
        self.process: subprocess.Popen | None = None
        self.worker: threading.Thread | None = None
        self.active: str | None = None
        registry = self.directory / "projects.json"
        self.projects: list[dict[str, Any]] = (
            _load_record(registry, list) if registry.exists() else []
        )
        # This machine's rig: the one every session here runs on (machine_rig.py).
        self.machine = mr.MachineRigs(self.directory)
        # The sync of this machine's rig configs with the platform (machine_rig_sync); the
        # dashboard sets it when it serves the pages, None for a workspace used on its own.
        self.rig_sync: Any = None
        # Measure rig on the Rigs page: a config measured with no experiment, its reports
        # kept with the config (cli/rig_measurements.py). It shares this lock, so it and a
        # session never start together; each refuses while the other runs.
        self.rig_measure = RigMeasureRuns(
            self.directory,
            self.machine,
            lock=self.lock,
            busy=self._rig_busy,
            on_recorded=lambda _cid: self._changed_rigs(),
        )
        # A config a measurement or a session uses keeps its name until it is free (its
        # files are open under it); every rename asks, the platform sync's too.
        self.machine.in_use = self._config_in_use
        self.runs: dict[str, dict[str, Any]] = {}
        for path in sorted((self.directory / "runs").glob("*/run.json")):
            run = _load_record(path, dict)
            try:
                if "seed" not in run:
                    # A record from before the workspace kept the seed: its
                    # command says which one the form sent (seed_argument).
                    run["seed"] = seed_argument(run["command"])
                if run["status"] in ACTIVE:
                    run.update(status="interrupted", finished=now())
                    # Its session may have printed the seed it drew before
                    # the server went away; _finish never ran to keep it.
                    self._keep_drawn_seed(run)
                    replace_atomically(path, json.dumps(run, indent=2))
                self.runs[run["id"]] = run
            except KeyError as exc:
                raise ValueError(f"Cannot read {path}: the record has no {exc} field") from exc
        # Task schemas by project id, with the (run.py mtime, interpreter) they
        # were read under. Reading one imports the task in a child interpreter,
        # seconds each time, and the UI asks on every project switch; editing
        # run.py or choosing another interpreter can change the choices, so
        # either invalidates. The lock makes concurrent requests read once.
        self._schemas: dict[tuple[str, str | None], tuple[tuple[int, str], dict[str, Any]]] = {}
        self._schema_lock = threading.Lock()
        # The people registry (cli/people.py): the subjects and experimenters
        # the General page manages and the Run page selects. A registry this
        # alhazen cannot read leaves the rest of the workspace working and
        # says why wherever a record would be used (`people_error`); the
        # file is never moved or replaced to make it readable.
        self.people: PeopleRegistry | None = None
        self.people_error: str | None = None
        try:
            self.people = PeopleRegistry(self.directory)
        except (PeopleError, sqlite3.Error, OSError) as exc:
            self.people_error = f"The people registry cannot be opened: {exc}"
            log.error("%s", self.people_error)
        else:
            # CSV copies a crash or a full disk left behind the database.
            self.people.export_csv(raise_errors=False)

    def _save_projects(self) -> None:
        replace_atomically(self.directory / "projects.json", json.dumps(self.projects, indent=2))

    def project(self, key: str) -> dict[str, Any]:
        for project in self.projects:
            if project["id"] == key:
                return project
        raise ValueError("Experiment is not registered")

    def add(self, path: str, python: str = "", registered: str = "") -> dict[str, Any]:
        """Register the experiment in `path`, or with `registered` (its id) read a
        registered one again. A registered experiment's stored path is its
        identity: it is used exactly as recorded, never as the text of a new
        request is (see path_as_sent), and a folder that is gone refuses."""
        if registered:
            with self.lock:
                stored = dict(self.project(registered))
            root = Path(stored["path"])
            if not root.is_dir():
                raise ValueError(f"The folder {root} is no longer there")
            if python != stored.get("python"):
                python = path_as_sent(python)
        else:
            path, python = path_as_sent(path), path_as_sent(python)
            root = Path(path).expanduser().resolve()
        if not (root / "run.py").is_file():
            raise ValueError(f"No run.py in {root}. Choose an Alhazen experiment folder.")
        key = hashlib.sha256(str(root).encode()).hexdigest()[:16]
        if python:
            interpreter = Path(python).expanduser().absolute()
            if not interpreter.is_file():
                raise ValueError(f"Python interpreter does not exist: {interpreter}")
        else:
            interpreter = self._find_interpreter(root, key)
        project = {
            "id": key,
            "name": root.name,
            "path": str(root),
            "python": str(interpreter),
            # Refuses here, with the reason, rather than at the first launch:
            # the wrong interpreter is a registration mistake, and this is the
            # moment the person who made it is looking at the screen.
            **probe_interpreter(str(interpreter), str(root)),
        }
        with self.lock:
            if self.active and self.runs[self.active]["project"] == project["id"]:
                raise ValueError(
                    "Wait for this experiment's run to finish before changing its interpreter"
                )
            # What the workspace keeps about the experiment beyond its
            # registration (its General page's notes, whether it is
            # archived) survives registering it again.
            previous = next((p for p in self.projects if p["id"] == project["id"]), None)
            for kept in MANAGED_FIELDS:
                if previous is not None and kept in previous:
                    project[kept] = previous[kept]
            if previous is None:
                project["registered"] = now()
            self.projects = [p for p in self.projects if p["id"] != project["id"]] + [project]
            self._save_projects()
        # Registering again is how an updated folder is read again (a newer
        # alhazen pin, other tasks): what was read of its tasks before goes.
        self._forget_schemas(project["id"])
        return self.describe(project["id"])

    def _find_interpreter(self, root: Path, key: str) -> Path:
        """The interpreter for a folder registered without one named: the one
        its record already names (an interpreter chosen in Project settings is
        kept when the folder is registered again), else the folder's own
        environment, else the dashboard's. A recorded interpreter that is gone,
        or that was only the dashboard's fallback, gives way to the folder's
        environment, so an experiment updated since gets its new .venv."""
        candidates = [root / ".venv/bin/python", root / ".venv/Scripts/python.exe"]
        own = next((p for p in candidates if p.is_file()), None)
        with self.lock:
            previous = next((p for p in self.projects if p["id"] == key), None)
        recorded = Path(previous["python"]) if previous and previous.get("python") else None
        if (
            recorded is not None
            and recorded.is_file()
            and (own is None or recorded != Path(sys.executable))
        ):
            return recorded
        return own or Path(sys.executable)

    def _forget_schemas(self, key: str) -> None:
        with self._schema_lock:
            for cached in [entry for entry in self._schemas if entry[0] == key]:
                del self._schemas[cached]

    def recheck_psychopy(self) -> list[str]:
        """Ask again, of each project recorded with no PsychoPy, whether its
        interpreter has one now; the ids of the records that changed.

        The probe runs when a project is registered, and its answer used to
        stand until someone saved Project settings again: an environment
        updated afterwards (PsychoPy comes with alhazen from 3.8.15, so
        `uv sync --locked` after pulling a repinned experiment installs it)
        kept the launch footer's "has no PsychoPy" warning. The dashboard
        calls this when it starts, in the background (a probe imports
        alhazen in a child, seconds each). A probe that fails leaves the
        record as it was; a project re-registered or given another
        interpreter meanwhile keeps its newer record.
        """
        with self.lock:
            stale = [
                (p["id"], p["python"], p["path"])
                for p in self.projects
                if "psychopy_version" in p and p["psychopy_version"] is None
            ]
        changed: list[str] = []
        for key, python, path in stale:
            try:
                report = probe_interpreter(python, path)
            except ValueError as exc:
                log.info("Could not check %s for PsychoPy again: %s", python, exc)
                continue
            if report["psychopy_version"] is None:
                continue
            with self.lock:
                current = next((p for p in self.projects if p["id"] == key), None)
                if current is None or current.get("python") != python:
                    continue
                if current.get("psychopy_version") is not None:
                    continue
                current.update(report)
                self._save_projects()
            changed.append(key)
        return changed

    def register(self, path: str, python: str = "", project: str = "") -> dict[str, Any]:
        """Register an experiment from the Experiments page or the Overview.
        A folder that is registered already is registered again: that reads it
        afresh (its alhazen and PsychoPy versions, its tasks), which is what
        is wanted after the folder was updated to a newer version. Its notes,
        whether it is archived and its interpreter (unless another is named
        here) are kept; a run of it that is active refuses, as add() does.
        With `project` (Reload from disk, Project settings) it is that
        experiment's recorded folder that is read, exactly."""
        return self.add(path, python, project)

    def check_folder(self, path: str, python: str = "") -> dict[str, Any]:
        """What registering `path` would find, without registering it or
        starting its interpreter: the registration dialog asks as the folder
        is typed. `problem` is why it cannot be registered (None when it
        can); `nearby` names the folders directly inside that are Alhazen
        experiments, for a path that stops one level short."""
        text, python = path_as_sent(path), path_as_sent(python)
        if not text:
            return {"path": "", "ok": False, "problem": None}
        root = Path(text).expanduser().resolve()
        answer: dict[str, Any] = {
            "path": str(root),
            "run_py": (root / "run.py").is_file(),
            "registered": None,
            "python": None,
            "python_source": None,
            "nearby": [],
            "problem": None,
        }
        key = hashlib.sha256(str(root).encode()).hexdigest()[:16]
        with self.lock:
            existing = next((p for p in self.projects if p["id"] == key), None)
        if existing is not None:
            answer["registered"] = {"id": existing["id"], "name": existing["name"]}
            answer["note"] = (
                f"Already registered as {existing['name']}: registering it again reads it "
                "afresh (its version, tasks and environment) and keeps its notes and records"
            )
        if not root.is_dir():
            answer["problem"] = "No such folder"
        elif not answer["run_py"]:
            answer["problem"] = "No run.py in this folder"
            try:
                children = sorted(c for c in root.iterdir() if (c / "run.py").is_file())
            except OSError:
                children = []
            with self.lock:
                known = {p["path"] for p in self.projects}
            answer["nearby"] = [str(c) for c in children if str(c) not in known][:5]
        if python:
            interpreter = Path(python).expanduser().absolute()
            answer["python"], answer["python_source"] = str(interpreter), "given"
            if not interpreter.is_file() and answer["problem"] is None:
                answer["problem"] = "The Python interpreter does not exist"
        elif answer["run_py"]:
            found = self._find_interpreter(root, key)
            candidates = [root / ".venv/bin/python", root / ".venv/Scripts/python.exe"]
            answer["python"] = str(found)
            answer["python_source"] = (
                "venv"
                if found in candidates
                else "registered"
                if existing is not None and found != Path(sys.executable)
                else "dashboard"
            )
        answer["ok"] = answer["problem"] is None
        return answer

    def update_meta(self, key: str, fields: Any) -> dict[str, Any]:
        """The experiment's own notes on the General page: a description and
        free notes, plain text. Written to projects.json (atomically); the
        experiment's folder is never touched."""
        if not isinstance(fields, dict) or set(fields) - {"description", "notes"}:
            raise ValueError("Only the description and notes can be changed here")
        clean: dict[str, str] = {}
        for name, value in fields.items():
            if not isinstance(value, str) or len(value) > 4000:
                raise ValueError(f"The {name} must be text of at most 4000 characters")
            if any(ord(ch) < 32 and ch not in "\n\t" for ch in value):
                raise ValueError(f"The {name} may not contain control characters")
            clean[name] = value.strip()
        with self.lock:
            project = self.project(key)
            project["meta"] = {**project.get("meta", {}), **clean}
            self._save_projects()
        return self.describe(key)

    def set_archived(self, key: str, archived: Any) -> dict[str, Any]:
        """Archive an experiment: kept registered, with its records and runs,
        but listed apart on the Experiments page and left out of the sidebar."""
        if not isinstance(archived, bool):
            raise ValueError("archived must be true or false")
        with self.lock:
            project = self.project(key)
            if archived and self.active and self.runs[self.active]["project"] == key:
                raise ValueError("Wait for this experiment's run to finish before archiving it")
            project["archived"] = archived
            self._save_projects()
        return self.describe(key)

    def remove(self, key: str) -> None:
        with self.lock:
            self.project(key)
            if self.active and self.runs[self.active]["project"] == key:
                raise ValueError("Stop this experiment's run before removing it")
            self.projects = [p for p in self.projects if p["id"] != key]
            self._save_projects()
        # Every task's cached schema goes with the project.
        self._forget_schemas(key)

    def describe(self, key: str) -> dict[str, Any]:
        project = self.project(key)
        root = Path(project["path"])
        params = []
        for path in sorted((root / "configs").rglob("*")):
            if path.suffix not in {".yaml", ".yml"} or not path.resolve().is_relative_to(root):
                continue
            # Posix form on every OS: these strings go into the registry, the
            # browser and run.json, and a record written on a Windows rig must
            # read the same elsewhere. Path accepts '/' back on Windows.
            if not path.is_relative_to(root / TASK_PRESET_DIR) and path.stem.startswith(
                ("task", "params")
            ):
                params.append(path.relative_to(root).as_posix())
        declared = project_tasks(root)
        menu = project_parameter_sets(root, params, declared)
        params.extend(
            e["params"]
            for e in menu["sets"]
            if (e["params"] or "").startswith(TASK_PRESET_DIR + "/")
        )
        ladders = project_ladders(root, declared)
        shared = _shared_rigs(project)
        # The experiment's names, read from its pyproject.toml on every
        # describe (like its rigs and tasks) so an edit shows on the next
        # poll. `name` stays the folder's name the registry recorded: run
        # records made before titles existed carry it, and keep working.
        naming = experiment_title(root)
        return {
            **project,
            # Its display name ([tool.alhazen] title), else its slug.
            "title": naming.title,
            # Its short name ([project] name, else the folder's): what rig
            # names are qualified with, amodal-averaging/lab.
            "slug": naming.slug,
            # Why a declared title (or the pyproject) could not be used; the
            # page shows it under the heading. None when nothing is wrong.
            "title_error": naming.error,
            "rigs": _describe_rigs(root, shared),
            # This machine's rig, which every session here runs on: its name,
            # file and data_root; None before it is set up (machine_rig.py).
            "machine_rig": self._machine_brief(),
            # Every rig config of this machine, for the Run page's chooser.
            "machine_rigs": self._machine_choices(),
            # Why the Rig menu offers no shared rigs, when that is because the
            # registration predates them; None otherwise.
            "rigs_note": REGISTER_AGAIN if shared is None else None,
            "configs": params,
            "scripts": script_actions(root),
            "tasks": declared["tasks"],
            "default_task": declared["default"],
            "tasks_error": declared["error"],
            # The Task parameters menu, each entry with the task it runs
            # (project_parameter_sets): choosing one chooses both.
            "parameter_sets": menu["sets"],
            "default_parameter_set": menu["default"],
            "parameter_sets_error": menu["error"],
            # The training ladders (run.py's LADDERS; project_ladders), and
            # whether this project's alhazen can run a stage (its probe's
            # "training-mode" capability): the Mode menu offers Training only
            # when both say so.
            "ladders": ladders["ladders"],
            "ladders_error": ladders["error"],
            "trains": trains(project),
            "available": (root / "run.py").is_file(),
            # The experiment's version, the protocol its data is filed under
            # (pyproject.toml's [project] version), or None with the reason.
            **_experiment_version(root),
            # Whether its alhazen records the experimenter in session.json
            # (records_experimenter): True, False, or None when unknown.
            "records_experimenter": records_experimenter(project),
            # And the subject's age and sex (records_demographics), likewise.
            "records_demographics": records_demographics(project),
            # Whether its alhazen takes a session's recording site (takes_site).
            "takes_site": takes_site(project),
            # Whether the Run page's Live monitor switches can be sent
            # (takes_live_streams).
            "live_streams": takes_live_streams(project),
            "meta": project.get("meta", {}),
            "archived": bool(project.get("archived", False)),
        }

    def training(self, key: str) -> dict[str, Any]:
        """Every training ladder's history (alhazen.training.history), read
        from the training roots beside each of the project's rig data roots:
        per stage its sessions with their success rates, and per subject what
        the stage's criterion recommends. Reads only."""
        from alhazen.cli.workspace_data import data_roots
        from alhazen.training.history import ladder_history
        from alhazen.training.ladder import load_ladder

        described = self.describe(key)
        root = Path(described["path"])
        existing, missing, _problems = data_roots(described)
        real = [entry.path for entry in [*existing, *missing] if entry.kind == "real"]
        ladders = []
        for entry in described["ladders"]:
            try:
                ladder = load_ladder(path_inside(root, entry["file"]))
            except ConfigError as exc:
                ladders.append({"label": entry["label"], "error": str(exc), "stages": []})
                continue
            ladders.append({"label": entry["label"], **ladder_history(real, ladder)})
        return {"ladders": ladders, "error": described["ladders_error"]}

    def config(self, key: str, path: str) -> dict[str, Any]:
        root = Path(self.project(key)["path"])
        target = path_inside(root, path)
        if target.suffix not in {".yaml", ".yml"}:
            raise ValueError("Choose a YAML config")
        content = read_utf8(target)
        return {
            "text": content,
            "values": parse_parameters(content),
            "sha256": _config_stamp(content),
        }

    def task_settings(self, body: dict[str, Any]) -> dict[str, Any]:
        """Validate task settings in the project's interpreter and optionally save them."""
        project = self.project(body.get("project", ""))
        root = Path(project["path"])
        action = body.get("action")
        if action not in ("defaults", "use", "update", "copy"):
            raise ValueError("Choose how to use the task settings")
        entry = self._task_settings_entry(project, body.get("selected"))
        if action == "defaults":
            result = self._task_settings_child(project, entry, "--defaults")
            return cast(dict[str, Any], json.loads(result.stdout))
        if "text" in body:
            text = body["text"]
            if not isinstance(text, str):
                raise ValueError("Task settings must be YAML text")
            values = parse_parameters(text)
        elif isinstance(body.get("values"), dict):
            text = yaml.safe_dump(body["values"], sort_keys=False)
            values = parse_parameters(text)
        else:
            raise ValueError("Send the task settings")
        task = entry["task"] if entry else None
        self._task_settings_child(project, entry, "--validate", json.dumps(values, allow_nan=False))
        if action == "use":
            return {"values": values}
        with self.lock:
            if action == "update":
                entry = self._task_settings_entry(project, body.get("selected"))
                if not entry or not entry["params"] or entry["task"] != task:
                    raise ValueError("Choose a task parameter file to update, or save a named copy")
                label = entry["label"]
                target = path_inside(root, entry["params"])
                if _config_stamp(read_utf8(target)) != body.get("sha256"):
                    raise ValueError(
                        "The task config changed since it was opened. Reopen it to edit."
                    )
            else:
                label = _setup_name(body.get("name"))
                if any(
                    label.casefold() == e["label"].casefold()
                    for e in self.describe(project["id"])["parameter_sets"]
                ):
                    raise ValueError(f"A task parameter set named {label!r} already exists")
                task_dir = f"task-{quote(task or '', safe='')}"
                filename = f"preset-{quote(label, safe='')}.yaml"
                target = path_inside(root, f"{TASK_PRESET_DIR}/{task_dir}/{filename}")
                if target.exists():
                    raise ValueError(f"A file for {label!r} already exists")
                target.parent.mkdir(parents=True, exist_ok=True)
            replace_atomically(target, text)
            return {"label": label, "project": self.describe(project["id"])}

    @staticmethod
    def _task_settings_child(
        project: dict[str, Any], entry: dict[str, Any] | None, command: str, text: str = ""
    ) -> subprocess.CompletedProcess[str]:
        task = entry["task"] if entry else None
        root = Path(project["path"])
        script = Path(__file__).with_name("workspace_schema.py")
        try:
            result = subprocess.run(
                [
                    project["python"],
                    str(script),
                    command,
                    str(root / "run.py"),
                    *([task] if task else []),
                ],
                cwd=root,
                env=_child_env(project),
                input=text,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=CHILD_TIMEOUT_S,
            )
        except subprocess.TimeoutExpired as exc:
            raise ValueError("Reading or validating the task settings timed out") from exc
        if result.returncode:
            source = entry["params"] if entry and entry["params"] else "run.py"
            # A refusal alhazen wrote for people (a ConfigError: the file is
            # not UTF-8, not a mapping, not there) is said as it is; anything
            # else keeps its traceback, which the page folds away.
            said = _ALHAZEN_ERROR.search(result.stderr)
            detail = said.group(1).strip() if said else result.stderr[-2000:]
            raise ValueError(f"Invalid task settings for {source}:\n{detail}")
        return result

    def _task_settings_entry(self, project: dict[str, Any], selected: Any) -> dict[str, Any] | None:
        described = self.describe(project["id"])
        if selected is None and not described["parameter_sets"]:
            return None
        for entry in described["parameter_sets"]:
            if entry["label"] == selected:
                return entry
        raise ValueError("Choose a task parameter set")

    def calibration_settings(self, body: dict[str, Any]) -> dict[str, Any]:
        project = self.project(body.get("project", ""))
        if not (project.get("calibration_targets") or {}).get("presets"):
            raise ValueError("This experiment's Alhazen does not support calibration presets")
        root = Path(project["path"])
        target = CalibrationTargetConfig.model_validate(body.get("target"))
        action = body.get("action")
        if action == "use":
            return {"target": target.model_dump(mode="json", exclude_unset=True)}
        with self.lock:
            presets, stamp = self._read_calibration_catalog(root)
            if stamp != body.get("sha256"):
                raise ValueError(
                    "The calibration catalog changed since it was opened. Reopen it to edit."
                )
            if action == "update":
                name = body.get("selected")
                if not isinstance(name, str) or name not in presets.presets:
                    raise ValueError("Choose a calibration preset to update, or save a named copy")
                label = presets.presets[name].label
            elif action == "copy":
                label = _setup_name(body.get("name"))
                name = re.sub(r"[ _-]+", "-", label.lower()).rstrip("-")
                if name in presets.presets or any(
                    label.casefold() == entry.label.casefold() for entry in presets.presets.values()
                ):
                    raise ValueError(f"A calibration preset named {label!r} already exists")
            else:
                raise ValueError("Choose how to use the calibration settings")
            presets.presets[name] = CalibrationPreset(label=label, target=target)
            path = path_inside(root, str(PRESET_FILE))
            path.parent.mkdir(parents=True, exist_ok=True)
            replace_atomically(
                path,
                yaml.safe_dump(
                    presets.model_dump(mode="json", exclude_unset=True), sort_keys=False
                ),
            )
            return {"selected": name, "catalog": self._calibration_catalog(root)}

    @staticmethod
    def _read_calibration_catalog(root: Path) -> tuple[CalibrationPresets, str]:
        path = preset_file(root)
        try:
            text = path.read_text(encoding="utf-8-sig")
            catalog = CalibrationPresets.model_validate(yaml.safe_load(text))
        except (OSError, ValueError, yaml.YAMLError) as exc:
            raise ConfigError(f"invalid config in {path}:\n{exc}") from exc
        return catalog, _config_stamp(text)

    def _calibration_catalog(self, root: Path) -> dict[str, Any]:
        catalog, stamp = self._read_calibration_catalog(root)
        return {**catalog.model_dump(mode="json"), "sha256": stamp}

    def schema(self, key: str, task: str | None = None) -> dict[str, Any]:
        """The parameter schema of one of the project's tasks — `task`, or its
        only or default one — cached per task until run.py or the interpreter
        changes."""
        project = self.project(key)
        run_py = Path(project["path"]) / "run.py"
        try:
            stamp = (run_py.stat().st_mtime_ns, project["python"])
        except OSError as exc:
            raise ValueError(
                f"Cannot read task parameter choices: no run.py in {project['path']} ({exc})"
            ) from exc
        # Held across the read on purpose: a second request for the same
        # project arriving meanwhile waits for this answer instead of starting
        # its own interpreter. Serialising two different projects' reads is
        # the price, and it is smaller than two interpreters at once.
        with self._schema_lock:
            cached = self._schemas.get((key, task))
            if cached is not None and cached[0] == stamp:
                return cached[1]
            schema = _read_schema(project, task)
            self._schemas[(key, task)] = (stamp, schema)
            return schema

    def state(self) -> dict[str, Any]:
        with self.lock:
            return {
                "projects": [self.describe(p["id"]) for p in self.projects],
                "runs": [
                    self._listed(r)
                    for r in sorted(self.runs.values(), key=lambda r: r["started"], reverse=True)
                ],
                "active": self.active,
                "directory": str(self.directory),
            }

    def _keep_drawn_seed(self, run: dict[str, Any]) -> None:
        """Fill in ``run["seed"]`` with the seed its session drew for itself,
        once its console has said which (``console_seed``).

        Only for a launch that passed no seed to a mode that draws one; a
        seed the launch passed is already the record's, and a mode that draws
        none prints none. Left None when the console has not said it yet, or
        never will (an alhazen from before the console line): the page shows
        that as "new"."""
        if run.get("seed") is None and run.get("mode") in SEED_DRAWING_MODES:
            run["seed"] = console_seed(self.directory / "runs" / run["id"] / "console.log")

    def _listed(self, run: dict[str, Any]) -> dict[str, Any]:
        """A run as the page is sent it: a copy of its record, and for the
        active run, the seed its session drew as soon as its console says it.
        The record itself keeps it once the run has ended (``_finish``), so a
        finished run's console is never read again for it."""
        shown = dict(run)
        if run["id"] == self.active:
            self._keep_drawn_seed(shown)
        return shown

    def _command(
        self,
        request: Launch,
        run_dir: Path,
        experimenter: dict[str, Any] | None = None,
        demographics: dict[str, Any] | None = None,
        launch_rig: LaunchRig | None = None,
    ) -> list[str]:
        """The child's argv: run.py in one of the six modes, or a standalone script.

        What both share — the project's interpreter, the rig checked for
        existence and validity — is settled here; the two argument lists have
        nothing else in common and are built apart. ``launch_rig`` is the rig
        `start` resolved (`_resolve_rig`); None resolves it here.
        """
        project = self.project(request.project)
        root = Path(project["path"])
        if launch_rig is None:
            launch_rig = self._resolve_rig(project, request, run_dir)
        ref, merged = launch_rig.ref, launch_rig.merged
        shared = _shared_rigs(project)
        # Validated here, with the workspace's own loader, so a rig that
        # cannot run is refused before a run directory exists — merged over
        # the PROJECT's shared rig when it extends one, not the workspace's,
        # and read as the project's alhazen reads it (_as_the_project_reads_it).
        checked = validate_rig(
            _as_the_project_reads_it(merged, project.get("alhazen_version")), ref.path
        )
        # A test session on a rig with no window is refused here: nobody can sit
        # through it, and run.py refuses it (alhazen.modes.window_refusal).
        if request.mode == Mode.TEST.value:
            no_window = window_refusal(
                Mode.TEST,
                simulated_display=checked.display.backend == "simulated",
                autopilot=_autopilot_supplies_gaze(request.extra_args),
            )
            if no_window is not None:
                raise ValueError(no_window)
        # Run mode on a development rig (`real_data: false` — the laptop the
        # Rig menu opens on, the mac, the lab rehearsal), refused here with
        # the words the session itself would use, before a run record or
        # anything else exists, and with the menu's names for the rigs that
        # do collect: the child would refuse it too, but only after the
        # workspace had filed a failed run for it (docs/rigs.md §5).
        training = None
        if request.mode == Mode.TRAINING.value or request.stage or request.ladder:
            training, request = self._training_launch(project, request)
        if request.mode == Mode.RUN.value or (
            request.mode == Mode.TRAINING.value and not request.rehearse
        ):
            if launch_rig.source == MACHINE_SPEC:
                refusal = _machine_real_data_refusal(Mode(request.mode), checked, launch_rig)
            else:
                refusal = real_data_refusal(
                    Mode(request.mode),
                    checked,
                    ref,
                    instead=lambda: _real_data_instead(
                        root, shared, windowless=checked.display.backend == "simulated"
                    ),
                )
            if refusal is not None:
                raise ValueError(refusal)
            # Likewise a rig that names a stand-in for a device, when the
            # launch simulates nothing on purpose (`--simulate` in the extra
            # arguments): the child refuses it (alhazen.devices.stand_ins),
            # and refused here it leaves no failed run in the history for
            # the next launch to take its rig settings from.
            simulates = any(
                token.split("=", 1)[0] == "--simulate"
                for token in _extra_arguments(request.extra_args, frozenset())
            )
            refusal = stand_in_refusal(
                request.mode,
                device_identities(checked),
                # This machine's own file, the one to fix: `ref` is the
                # session's copy, in a run folder this refusal never keeps.
                rig_file=str(launch_rig.machine.path if launch_rig.machine else ref.path),
                chosen=simulates,
            )
            if refusal is not None:
                raise ValueError(refusal)
        self._check_registered_initials(root, request, checked)
        self._check_calibration_choice(project, request, checked)
        check_measurements(project, request.mode, request.measurements)
        check_measure_options(project, request)
        task = None if training is not None else self._task_for(project, request)
        base = [project["python"], "-u"]
        if training is not None:
            # The stage names its task (run_experiment reads it from the
            # ladder) and its params; a rehearsal is simulate mode. It opens
            # a window, so the stage can be watched, unless the form's
            # Headless box is ticked. It used to be headless always, which
            # left no way to see what a stage looks like without a monkey.
            mode = Mode.SIMULATE if request.rehearse else Mode.TRAINING
            launched = request.model_copy(
                update={"headless": request.rehearse and request.headless}
            )
            return base + _mode_command(
                mode,
                launched,
                root,
                launch_rig.spec,
                run_dir,
                no_browser_flag(project.get("alhazen_version")),
                task=None,
                reserved=MODE_FLAGS | {"--task"},
                experimenter=experimenter,
                demographics=demographics,
                training=training,
                live_streams=self._live_streams(project, request),
                rig_origin=self._rig_origin_path(project, launch_rig, run_dir),
                site=launch_site(project, request),
            )
        if request.mode in {m.value for m in Mode}:
            # With a task chosen from the menu, `--task` is the form's too and
            # may not be contradicted from the extra arguments.
            reserved = MODE_FLAGS | {"--task"} if task is not None else MODE_FLAGS
            # Every session names its task: the menu's for a project with
            # several, else the one task's own name where the project's
            # alhazen takes it (None: an older alhazen, or a --task the
            # person typed in the extras, which then names it instead).
            if task is None:
                task = self._one_task(project, request)
            # The child resolves a shared rig by name, the way `--rig
            # alhazen/lab` typed at its terminal would, which also records in
            # its snapshot that the rig was alhazen's (sources["rig_source"]).
            # An experiment rig goes as its file, as it always has; this
            # machine's rig as the session's copy in the run folder.
            return base + _mode_command(
                Mode(request.mode),
                request,
                root,
                launch_rig.spec,
                run_dir,
                no_browser_flag(project.get("alhazen_version")),
                task=task,
                reserved=reserved,
                measure_subject=measurement_subject(project, request),
                experimenter=experimenter,
                demographics=demographics,
                params_source=self._params_source(project, request),
                live_streams=self._live_streams(project, request),
                rig_origin=self._rig_origin_path(project, launch_rig, run_dir),
                site=launch_site(project, request),
            )
        # A standalone script reads --rig with its own argparse and hands it
        # to load_rig, which takes a file: a shared rig goes as the file the
        # probe recorded, this machine's rig as the session's copy.
        return base + _script_command(request, root, launch_rig.path, run_dir)

    def _training_launch(
        self, project: dict[str, Any], request: Launch
    ) -> tuple[tuple[str, str], Launch]:
        """``(ladder name, stage id)`` for a training launch, checked against
        the project's ladders, and the request as it will run. Each refusal
        says what to choose, before anything is written."""
        if request.mode != Mode.TRAINING.value:
            raise ValueError("A ladder and a stage are for Training; clear them for this launch")
        if not trains(project):
            raise ValueError(
                f"{project['name']}'s alhazen ({project.get('alhazen_version')}) cannot run "
                "training stages, or was registered before the workspace asked: update its "
                "alhazen, then open Project settings and save, to register it again"
            )
        if request.parameters is not None or request.parameters_yaml is not None:
            raise ValueError(
                "A training stage names its own parameters (the ladder file); this launch sends "
                "none"
            )
        described = self.describe(project["id"])
        ladders = described["ladders"]
        if not ladders:
            raise ValueError(
                described["ladders_error"]
                or f"{project['name']}'s run.py registers no training ladder (LADDERS)"
            )
        chosen = request.ladder or (ladders[0]["label"] if len(ladders) == 1 else None)
        ladder = next((x for x in ladders if chosen in (x["label"], x["name"])), None)
        if ladder is None:
            raise ValueError(f"Choose a training ladder: {', '.join(x['label'] for x in ladders)}")
        stage = next((x for x in ladder["stages"] if x["id"] == request.stage), None)
        if stage is None:
            raise ValueError(
                f"Choose a stage of {ladder['label']}: "
                f"{', '.join(x['id'] for x in ladder['stages'])}"
            )
        return (ladder["name"], stage["id"]), request.model_copy(
            update={"task": stage["task"], "parameter_set": None}
        )

    @staticmethod
    def _check_registered_initials(root: Path, request: Launch, rig: RigConfig) -> None:
        """Refuse a run or test launch whose subject the data folder's
        participants.tsv records with other initials — the session's own
        check (data.participants.check_participant), made here first so the
        refusal comes before a run record exists. The folder is the one the
        session will write to: the rig's data_root for run, its rehearsal
        sibling for test, relative to the experiment's folder (where a launch
        runs). Reads only."""
        if request.mode not in {Mode.RUN.value, Mode.TEST.value}:
            return
        subject, initials = request.subject.strip(), request.initials.strip()
        if not subject or not initials:
            return
        data_root = Path(rig.data_root).expanduser()
        if not data_root.is_absolute():
            data_root = root / data_root
        if request.mode != Mode.RUN.value:
            data_root = rehearsal_root(data_root)
        try:
            check_participant(data_root, subject, normalize_initials(initials))
        except AlhazenError as exc:
            raise ValueError(str(exc)) from exc

    def used_subjects(self, project_id: str) -> set[str]:
        """The people-registry subject records a launch of this experiment
        has named: their ID and recorded initials are then fixed."""
        with self.lock:
            return {
                run["identity"]["subject"]["record_id"]
                for run in self.runs.values()
                if run.get("project") == project_id
                and isinstance(run.get("identity"), dict)
                and isinstance(run["identity"].get("subject"), dict)
                and run["identity"]["subject"].get("record_id")
            }

    def _identity(self, project: dict[str, Any], request: Launch) -> tuple[Launch, dict[str, Any]]:
        """Who a launch is for and who runs it: the request with the
        subject's ID and initials taken from its registry record, and the
        snapshot the run keeps (launch.json, run.json ``identity``).

        A request that names no record is a typed one (every client before
        the registry, and the command line's equivalent): its snapshot
        records the typed subject with no record, and no experimenter —
        "not recorded", never a guess. Refusals say what to choose.
        """
        is_mode = request.mode in {m.value for m in Mode}
        mode = Mode(request.mode) if is_mode else None
        names_people = mode is not None and (mode.runs_trials or mode is Mode.MEASURE)
        snapshot: dict[str, Any] = {"subject": None, "experimenter": None, "source": "typed"}
        typed_demographics = _typed_demographics(request)
        if (
            any(typed_demographics.values())
            and request.subject_record is None
            and not request.subject.strip()
        ):
            raise ValueError("An age or sex belongs to a subject: type the subject ID too")
        if request.subject_record is None and request.experimenter is None:
            if names_people and request.subject.strip():
                snapshot["subject"] = {
                    "record_id": None,
                    "id": request.subject.strip(),
                    "initials": request.initials.strip().upper() or None,
                    **typed_demographics,
                }
            return request, snapshot
        if not names_people:
            raise ValueError(
                "Only a session (run, training, test, simulate) or Measure rig takes a subject or "
                "an experimenter; clear them for this launch"
            )
        assert mode is not None
        if self.people is None:
            raise ValueError(self.people_error or "The people registry is not available")
        named_subject = mode in {Mode.RUN, Mode.TEST} or (
            mode is Mode.TRAINING and not request.rehearse
        )
        if named_subject and request.subject_record is not None and request.experimenter is None:
            raise ValueError("Choose the experimenter who runs this session")
        taken = self.people.launch_identity(
            project["id"],
            request.subject_record,
            request.experimenter,
            need_initials=named_subject,
        )
        snapshot.update(taken, source="registry")
        update: dict[str, Any] = {}
        subject = taken["subject"]
        if subject is not None:
            typed, typed_initials = request.subject.strip(), request.initials.strip().upper()
            if typed and typed != subject["id"]:
                raise ValueError(
                    f"The subject ID typed ({typed}) is not the selected subject's "
                    f"(sub-{subject['id']}); choose one or the other"
                )
            if typed_initials and subject["initials"] and typed_initials != subject["initials"]:
                raise ValueError(
                    f"The initials typed ({typed_initials}) are not sub-{subject['id']}'s"
                )
            if any(typed_demographics.values()):
                raise ValueError(
                    f"sub-{subject['id']}'s age and sex come from its record; clear the typed "
                    "ones (or edit the record on the General page)"
                )
            update = {"subject": subject["id"], "initials": subject["initials"] or ""}
        elif request.subject.strip():
            # A typed subject beside a registry experimenter: kept as typed.
            snapshot["subject"] = {
                "record_id": None,
                "id": request.subject.strip(),
                "initials": request.initials.strip().upper() or None,
                **typed_demographics,
            }
        elif named_subject:
            raise ValueError("Choose the subject for this session")
        return request.model_copy(update=update), snapshot

    def _check_calibration_choice(
        self, project: dict[str, Any], request: Launch, rig: RigConfig
    ) -> None:
        """Refuse a calibration-target choice the launch cannot honour, before
        anything is written: a project whose alhazen has no such choice (its
        run.py would refuse the flags), a picture its alhazen does not ship,
        or a choice the rig itself refuses (no tracker that draws a target, a
        bad combination) — checked with the same rule run.py applies
        (with_calibration_target). The mode's own refusal (run and test only,
        not with Mouse as gaze) is _mode_command's."""
        choice = request.calibration_target
        preset = request.calibration_preset
        if not _calibration_arguments(choice, preset):
            return
        offer = project.get("calibration_targets")
        if preset is not None and not (offer and offer.get("presets")):
            raise ValueError(
                f"{project['name']}'s alhazen has no calibration preset support. "
                "Update its alhazen, then open Project settings and save."
            )
        if not offer:
            raise ValueError(
                f"{project['name']}'s alhazen ({project.get('alhazen_version')}) has no "
                "calibration-target choice, or was registered before the workspace asked: "
                "update its alhazen, then open Project settings and save, to register it again"
            )
        if request.mode not in {m.value for m in Mode}:
            raise ValueError(
                "A calibration-target choice is for run and test, which calibrate the rig's eye "
                "tracker; a script never calibrates"
            )
        if request.mode not in {Mode.RUN.value, Mode.TEST.value, Mode.TRAINING.value}:
            return  # refused by _mode_command, in the mode's own words
        try:
            if preset is not None:
                target = load_preset(Path(project["path"]), preset)
                with_calibration_target(rig, target=target)
            elif choice is not None:
                unknown = [name for name in choice.images or [] if name not in offer["images"]]
                if unknown:
                    raise ValueError(
                        f"{', '.join(unknown)}: not among {project['name']}'s calibration pictures"
                    )
                with_calibration_target(
                    rig, appearance=choice.appearance, images=choice.images, motion=choice.motion
                )
        except ConfigError as exc:
            raise ValueError(str(exc)) from exc

    def _launch_rig(
        self, project: dict[str, Any], spec: str
    ) -> tuple[RigRef, dict[str, Path] | None]:
        """The rig a launch (or the rig summary) names, and the project's
        shared rigs to merge an ``extends`` over.

        ``spec`` is what the Rig menu sends: ``alhazen/<name>`` for a shared
        rig, the project-relative path for one of the experiment's own —
        which must stay inside the project (``path_inside``), as every path a
        request carries must. Each refusal says what to do.
        """
        shared = _shared_rigs(project)
        if spec.startswith(SHARED_PREFIX):
            if shared is None:
                raise ValueError(REGISTER_AGAIN)
            name = spec.removeprefix(SHARED_PREFIX)
            if name not in shared:
                raise ValueError(
                    f"{project['name']}'s alhazen ({project.get('alhazen_version')}) ships no "
                    f"shared rig {name!r}; its shared rigs are {', '.join(shared) or 'none'}"
                )
            if not shared[name].is_file():
                raise ValueError(
                    f"The shared rig {name!r} was recorded at {shared[name]}, which no longer "
                    "exists — the project's alhazen has been reinstalled or moved. Open Project "
                    "settings and save, to register it again"
                )
            return RigRef(name, shared[name], "alhazen"), shared
        path = path_inside(Path(project["path"]), spec)
        if not spec or not path.is_file():
            raise ValueError("Choose an existing rig YAML file")
        if shared is None and rig_extends(path) is not None:
            # Without the recorded list there is no shared file to merge it
            # over, and "extends a rig that is not shared" would blame the file.
            raise ValueError(REGISTER_AGAIN)
        return RigRef(file_rig_name(path), path, "experiment"), shared

    def rig(self, key: str, spec: str) -> dict[str, Any]:
        """The rig ``spec`` names, as the page summarises it under the menu:
        its name, whose it is, the shared rig it extends, and its settings —
        merged when it extends one, so the summary (live monitor on or off,
        the monitor's size) describes the rig that would run, not the half of
        it one file holds. Merged by the workspace's own loader, over the file
        the project's probe recorded; not validated (a launch does that)."""
        ref, shared = self._launch_rig(self.project(key), spec)
        merged = rig_mapping(ref.path, shared=shared)
        return {
            "name": ref.name,
            "source": ref.source,
            "extends": merged.extends,
            "values": merged.values,
            # µL per pulse, by width, as the Measure rig recorded it beside
            # this rig file (config/reward_calibration.py); None when nothing
            # was measured, and an error string when the file cannot be read.
            "reward_calibration": _reward_calibration_summary(ref.path),
            # How the Run page's Live monitor switches start for this rig: the
            # last choice launched with it here, else the rig's own setting.
            "live_streams": self._live_stream_defaults(key, spec, merged.values),
        }

    # -- this machine's rig (cli/machine_rig.py) --------------------------------------

    def _machine_brief(self) -> dict[str, Any] | None:
        """The default rig config in a line: id, name, file, data_root; None before this
        machine has a config, or when its folder cannot be read (the pages say why from
        /api/machine-rigs)."""
        try:
            machine = self.machine.read()
        except (mr.MachineRigError, ConfigError, OSError):
            return None
        if machine is None:
            return None
        return {
            "id": machine.id,
            "name": machine.name,
            "file": str(machine.path),
            "sha256": machine.sha256,
            "data_root": machine.values.get("data_root"),
        }

    def _machine_choices(self) -> dict[str, Any] | None:
        """This machine's rig configs as the Run page's chooser lists them: id, name,
        whether it is the default and why it cannot be run, if it cannot. None when the
        folder cannot be read (the General page says why)."""
        try:
            return self.machine.choices()
        except (mr.MachineRigError, OSError):
            return None

    def machine_templates(self) -> list[dict[str, Any]]:
        """The rigs this machine's rig can be set up from: the workspace's own
        alhazen's shared rigs, then every registered experiment's own rigs
        (merged over the shared rig each extends), each with a few facts."""
        templates: list[dict[str, Any]] = []
        try:
            shared = shared_rig_files()
        except ConfigError:
            shared = {}
        for name, path in shared.items():
            templates.append(
                {
                    "id": f"{SHARED_PREFIX}{name}",
                    "label": f"{SHARED_PREFIX}{name}",
                    "kind": "shared",
                    "name": name,
                    **_template_facts(path, None),
                }
            )
        for project in self.projects:
            root = Path(project["path"])
            if not root.is_dir():
                continue
            slug = experiment_title(root).slug
            project_shared = _shared_rigs(project)
            for name, path in experiment_rig_files(root):
                relative = path.relative_to(root).as_posix()
                templates.append(
                    {
                        "id": f"{project['id']}:{relative}",
                        "label": f"{slug}/{name}",
                        "kind": "experiment",
                        "name": name,
                        "project": project["id"],
                        "path": relative,
                        **_template_facts(path, project_shared),
                    }
                )
        return templates

    def _suggested_template(self, templates: list[dict[str, Any]]) -> str | None:
        """The template matching the rig this workspace last launched with,
        so a workspace from before the machine rig starts where it was."""
        ids = {t["id"] for t in templates if not t.get("error")}
        for run in sorted(self.runs.values(), key=lambda r: r["started"], reverse=True):
            rig = run.get("rig") or ""
            if run.get("rig_source") == MACHINE_SPEC or rig == MACHINE_SPEC:
                continue
            if rig.startswith(SHARED_PREFIX):
                candidate = rig
            else:
                candidate = f"{run.get('project')}:{rig}"
            if candidate in ids:
                return candidate
        return None

    def machine_status(self) -> dict[str, Any]:
        """This machine's rig configs for the pages (docs/design/machine-rig-configs.md §3
        ``Rigs``): each with its file, settings, history, calibrations and sync state, and
        the connection to the platform."""
        status = self.machine.status()
        data = None
        if not status.get("error"):
            data = self.machine.index()
        sizes = drawing_sizes()
        for config in status["configs"]:
            config["reward_calibration"] = (
                _reward_calibration_summary(Path(config["file"])) if config.get("text") else None
            )
            entry = (data or {}).get("configs", {}).get(config["id"], {})
            config["sync"] = rig_sync_view(config, entry.get("sync") or {}, self.rig_sync)
            config["measured"] = self._measured(config)
            # The config's monitor against the screen itself, where the system
            # tells its drawing size: what a fullscreen run would refuse for,
            # said before the launch (alhazen.display.drawing_size).
            config["display"] = display_check((config.get("values") or {}).get("monitor"), sizes)
            # What Training without Rehearse is refused with on this config when it
            # keeps rehearsal data only: the launch row's line, in the refusal's words.
            config["training_refusal"] = machine_real_data_refusal_text(
                Mode.TRAINING, config["name"]
            )
        # Why that is not said on this machine, where it usually is.
        status["display_unchecked"] = unchecked_reason()
        status["sync"] = (
            self.rig_sync.state()
            if self.rig_sync is not None
            else {
                "connected": False,
                "state": "not-connected",
                "at": None,
                "error": None,
                "platform": None,
            }
        )
        if status.get("machine"):
            # The machine as the Rigs page names it (renamable there, docs/workspace.md):
            # its chosen name, else how the library connection names the computer.
            chosen = self.machine.machine_name()
            if self.rig_sync is not None:
                status["machine"]["label"] = self.rig_sync.name()
                status["machine"]["computer"] = self.rig_sync.label()
                status["machine"]["name_state"] = self.rig_sync.name_state()
            else:
                status["machine"]["label"] = chosen["value"] if chosen else None
                status["machine"]["name_state"] = "local" if chosen else "none"
        return status

    def name_this_machine(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/machine-rigs/machine-name {name}: rename this machine. Kept here at once
        and sent to the platform at the next sync, where it renames the machine's row unless
        that row was renamed there since (the latest rename wins)."""
        if not isinstance(body, dict):
            raise ValueError("Send the machine's new name")
        with self.lock:
            self.machine.set_machine_name(body.get("name"))
        self._changed_rigs()
        return self.machine_status()

    # -- a config's measurements (cli/rig_measurements.py) ------------------------------

    def _config_in_use(self, config_id: str) -> str | None:
        """Why config ``config_id`` cannot be renamed now, or None. Read without the
        workspace lock (the platform sync asks while holding the configs' lock, which a
        page holds under this one); a page's rename and a start both hold it anyway."""
        measuring = self.rig_measure.runs.get(self.rig_measure.active or "") or {}
        if (measuring.get("config") or {}).get("id") == config_id:
            return (
                "This config is being measured on the Rigs page: wait for the measurement "
                "to finish or stop it, then rename the config"
            )
        session = self.runs.get(self.active or "") if self.active else None
        if session and session.get("status") in ACTIVE and session.get("rig_config") == config_id:
            return "A session is running on this config: finish or stop it, then rename the config"
        return None

    def _rig_busy(self) -> str | None:
        """Why the Rigs page cannot measure now: a session holds the rig."""
        if self.active:
            return "A session is running. Finish or stop it before measuring a rig."
        return None

    def rig_measurements(self, ref: str) -> dict[str, Any]:
        """GET /api/machine-rigs/measurements?id=: one config's measurements (the latest per
        measurement, the history), what the Rigs page can measure, and its run."""
        if not ref:
            raise ValueError("Say which rig config")
        return self.rig_measure.view(ref)

    def rig_measurement_report(self, ref: str, entry: str) -> dict[str, Any]:
        """GET /api/machine-rigs/measurements/report?id=&entry=: one whole report."""
        _config, store = self.rig_measure.store(ref)
        return {"entry": store.entry(entry), "report": store.report(entry)}

    def measure_rig(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/machine-rigs/measure {id, measurements, subject?, windowed?}: measure
        one config now, with no experiment. Answers the config's view, the run in it."""
        run = self.rig_measure.start(body)
        return {**self.rig_measure.view(run["config"]["id"]), "started": run["id"]}

    def answer_measurement(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/measure/answer {run, prompt, value | answer | cancel}: answer the prompt
        a Measure rig run is waiting on, when its prompts are answered on the dashboard:
        the Run page's run or the Rigs page's, by run id."""
        if not isinstance(body, dict) or not body.get("run"):
            raise ValueError("Say which run this answers")
        key = str(body["run"])
        with self.lock:
            run_dir = self.directory / "runs" / key if key == self.active else None
        if run_dir is not None:
            return answer_prompt(run_dir, measurement_status(run_dir), body)
        return self.rig_measure.answer(key, body)

    def stop_rig_measure(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/machine-rigs/measure/stop: stop the Rigs page's run (as Stop run does)."""
        self.rig_measure.stop((body or {}).get("run") or None)
        return {"ok": True}

    def apply_rig_gamma(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/machine-rigs/measurements/apply-gamma {id, entry}: fit the gamma from a
        luminance measurement and write it beside the config's file (as `alhazen calibrate
        gamma` does), keeping the gamma it replaces. Recorded with the config's revision."""
        if not isinstance(body, dict) or not body.get("id") or not body.get("entry"):
            raise ValueError("Say which config and which measurement")
        with self._rig_edit():
            if self.active or self.rig_measure.active:
                raise ValueError("Apply the gamma when nothing is running on the rig")
            config, store = self.rig_measure.store(str(body["id"]))
            machine = self.machine.require(config.id)
            applied = store.apply_gamma(
                str(body["entry"]),
                machine.path,
                config_stamp(machine, config.entry.get("revision", 0)),
            )
        self._changed_rigs()
        return {**self.rig_measure.view(config.id), "applied": applied}

    def _measured(self, config: dict[str, Any]) -> dict[str, Any] | None:
        """A config's measurements in a few numbers, for its row on the Rigs page."""
        try:
            store = RigMeasurementStore(Path(config["folder"]))
            entries = store.ordered()
            if not entries:
                return None
            latest = store.latest()
        except (OSError, ValueError, KeyError):
            return None
        states = [v.get("state") for v in latest.values() if v.get("state")]
        return {
            "at": entries[-1].get("at"),
            "count": len(entries),
            "results": sum(s in {"passed", "measured"} for s in states),
            "failed": sum(s in {"failed", "error"} for s in states),
            "measuring": self.rig_measure.active is not None
            and (self.rig_measure.runs.get(self.rig_measure.active) or {})
            .get("config", {})
            .get("id")
            == config.get("id"),
        }

    def machine_template_list(self) -> dict[str, Any]:
        """GET /api/machine-rigs/templates: the rigs a new config can start from."""
        templates = self.machine_templates()
        return {"templates": templates, "suggested": self._suggested_template(templates)}

    def _template_source(self, template: str) -> tuple[Path, dict[str, Path] | None, dict]:
        """The file, the shared rigs to merge it over, and how to name it, for
        a template id from `machine_templates`."""
        if not isinstance(template, str) or not template:
            raise ValueError("Choose the rig this config starts from")
        if template.startswith(SHARED_PREFIX):
            name = template.removeprefix(SHARED_PREFIX)
            files = shared_rig_files()
            if name not in files:
                raise ValueError(f"alhazen has no shared rig {name!r}")
            return files[name], None, {"kind": "shared", "label": template}
        project_id, _, relative = template.partition(":")
        project = self.project(project_id)
        root = Path(project["path"])
        path = path_inside(root, relative)
        found = {p.resolve() for _name, p in experiment_rig_files(root)}
        if path.resolve() not in found:
            raise ValueError(f"{relative} is not one of {project['name']}'s rig files")
        label = f"{experiment_title(root).slug}/{file_rig_name(path)}"
        meta = {"kind": "experiment", "label": label, "project": project["name"]}
        return path, _shared_rigs(project), meta

    def template_texts(self) -> list[dict[str, Any]]:
        """Every template with the text a config made from it would start with (merged,
        event names left out), for the platform's Add config (machine_rig_sync). One that
        cannot be read is listed with ``error`` and no text, so the platform can say why."""
        out = []
        for t in self.machine_templates():
            entry = {k: t.get(k) for k in ("id", "label", "kind", "name", "summary", "real_data")}
            if t.get("error"):
                out.append({**entry, "error": str(t["error"])})
                continue
            try:
                path, shared, meta = self._template_source(t["id"])
                text, _removed, _meta = mr.template_text(
                    t["name"], path, shared=shared, template=meta
                )
            except (ValueError, ConfigError, mr.MachineRigError, OSError) as exc:
                out.append({**entry, "error": str(exc)})
                continue
            out.append({**entry, "text": text})
        return out

    @contextlib.contextmanager
    def _rig_edit(self) -> Iterator[None]:
        """Hold the workspace lock for a rig-config edit; a save against a changed file is a
        conflict (409), not a bad request."""
        with self.lock:
            try:
                yield
            except mr.MachineRigStale as exc:
                raise PeopleConflict(str(exc)) from None

    def _changed_rigs(self) -> None:
        """Tell the platform sync that a config changed here (in the background)."""
        if self.rig_sync is not None:
            self.rig_sync.soon()

    def setup_machine(self, body: dict[str, Any]) -> dict[str, Any]:
        """A new rig config (POST /api/machine-rigs/create): ``name`` and one of
        ``template`` (a shared or an experiment's rig), ``copy_of`` (another config) or
        ``text``. The first config becomes the default."""
        if not isinstance(body, dict):
            raise ValueError("Send the config's name and what it starts from")
        name = body.get("name")
        if body.get("template"):
            path, shared, meta = self._template_source(str(body["template"]))
            with self.lock:
                created = self.machine.setup(
                    name, path, shared=shared, template=meta, by="general page"
                )
            config_id = created["id"]
        elif body.get("copy_of"):
            with self._rig_edit():
                source = self.machine.require(str(body["copy_of"]))
                text = source.text
                by = "general page"
                if "values" in body:
                    if body.get("sha256") != source.sha256:
                        raise mr.MachineRigStale(
                            f"{source.name} changed since it was opened. Reopen it to edit."
                        )
                    if not isinstance(body["values"], dict):
                        raise ValueError("The rig settings must be a mapping")
                    values, _ = mr.strip_events(body["values"])
                    text = mr.dump(values, f"Copy of {source.name}, saved from the Run page.")
                    by = "run page"
                config = self.machine.create(
                    name,
                    text,
                    origin={"kind": "copy", "of": source.id, "name": source.name},
                    by=by,
                )
            config_id = config.id
        elif isinstance(body.get("text"), str):
            with self.lock:
                config = self.machine.create(
                    name, body["text"], origin={"kind": "text"}, by="general page"
                )
            config_id = config.id
        else:
            raise ValueError("Say what the config starts from: a template, a copy or its text")
        self._changed_rigs()
        return {**self.machine_status(), "created": config_id}

    def save_machine(self, body: dict[str, Any]) -> dict[str, Any]:
        """Save a rig config (POST /api/machine-rigs/save): ``text`` from the General page's
        YAML editor, or ``values`` from its form or the Run page's "Save to <config>";
        ``sha256`` is the file as the page read it."""
        if not isinstance(body, dict):
            raise ValueError("Send the rig to save")
        expected = body.get("sha256")
        ref = body.get("id") or None
        with self._rig_edit():
            if "text" in body:
                saved = self.machine.save_text(ref, body["text"], expected, by="general page")
            elif "values" in body:
                saved = self.machine.save_values(
                    ref, body["values"], expected, by=str(body.get("by") or "run page")[:40]
                )
            else:
                raise ValueError("Send the rig's text or its settings")
        if saved["saved"] or "text" in body:
            self._changed_rigs()
        return {**self.machine_status(), "saved": saved["saved"]}

    def check_machine(self, body: dict[str, Any]) -> dict[str, Any]:
        """Check edited rig-config text without saving it."""
        if not isinstance(body, dict) or not isinstance(body.get("text"), str):
            raise ValueError("The rig must be text")
        return self.machine.check_text(body.get("id") or None, body["text"])

    def check_session_settings(self, body: dict[str, Any]) -> dict[str, Any]:
        values = body.get("values")
        if not isinstance(values, dict):
            raise ValueError("The rig settings must be a mapping")
        with self._rig_edit():
            rig = self.machine.require(body.get("id"))
            if rig.sha256 != body.get("sha256"):
                raise mr.MachineRigStale(
                    f"{rig.name} changed since it was opened. Reopen it to edit."
                )
            mr.validate(values, rig.path)
        return {"ok": True}

    def rename_machine(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise ValueError("Send the config and its new name")
        # Refused (MachineRigBusy, a 400 with its reason) while a measurement or a session
        # uses the config: _config_in_use, under the lock that starting either holds.
        with self._rig_edit():
            self.machine.rename(
                body.get("id"), body.get("name"), body.get("sha256"), by="general page"
            )
        self._changed_rigs()
        return self.machine_status()

    def default_machine(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict) or not body.get("id"):
            raise ValueError("Say which config becomes the default")
        with self.lock:
            self.machine.set_default(str(body["id"]))
        self._changed_rigs()
        return self.machine_status()

    def delete_machine(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict) or not body.get("id"):
            raise ValueError("Say which config to delete")
        with self._rig_edit():
            # Checked under the same hold as the delete, so a measurement cannot start between.
            running = self.rig_measure.runs.get(self.rig_measure.active or "") or {}
            if running.get("config", {}).get("id") == self.machine.find(str(body["id"])).id:
                raise ValueError("This config is being measured: stop the measurement first")
            removed = self.machine.delete(str(body["id"]), body.get("sha256"), by="general page")
        if self.rig_sync is not None:
            self.rig_sync.deleted_here(removed)
        self._changed_rigs()
        return {**self.machine_status(), "deleted": removed["id"]}

    def machine_history(self, ref: str) -> dict[str, Any]:
        return self.machine.history(ref)

    def machine_version(self, ref: str, file: str) -> dict[str, Any]:
        return {"text": self.machine.version(ref, file)}

    def resolve_machine(self, body: dict[str, Any]) -> dict[str, Any]:
        """Settle a sync conflict here (POST /api/machine-rigs/resolve)."""
        if self.rig_sync is None:
            raise ValueError("This dashboard is not connected to a platform")
        if not isinstance(body, dict) or not body.get("id"):
            raise ValueError("Say which config's conflict to settle")
        self.rig_sync.resolve(str(body["id"]), body.get("keep"))
        return self.machine_status()

    def sync_machine(self) -> dict[str, Any]:
        """POST /api/machine-rigs/sync: sync with the platform now (never raises for a
        platform that cannot be reached; the reason is in ``sync``)."""
        if self.rig_sync is not None:
            self.rig_sync.sync()
        return self.machine_status()

    def _events_task(self, project: dict[str, Any], request: Launch) -> str | None:
        """The task whose events a launch's rig may name, as its run record
        will name it: a training stage's task, the Task menu's, or None for
        a one-task project (whose record names none) and a script."""
        if request.mode not in {m.value for m in Mode}:
            return None
        if request.mode == Mode.TRAINING.value or request.stage or request.ladder:
            return self._training_launch(project, request)[1].task
        return self._task_for(project, request)

    def _task_events(self, project: dict[str, Any], task: str | None) -> list[str] | None:
        """The task's own events (without the reserved ones), for the Rig
        section to list first; None when its alhazen does not say."""
        declared = project_tasks(Path(project["path"]))
        try:
            schema = self.schema(project["id"], task if declared["tasks"] else None)
        except ValueError:
            return None
        events = schema.get(TASK_EVENTS_KEY)
        return sorted(str(e) for e in events) if isinstance(events, list) else None

    def _declared_events(self, project: dict[str, Any], task: str | None) -> list[str] | None:
        """The events ``task`` declares (and the reserved ones every task
        has), from its parameter schema read in the project's interpreter; None
        when that alhazen does not say (one from before EVENTS_KEY) or the
        schema cannot be read — the session itself then checks the names."""
        declared = project_tasks(Path(project["path"]))
        try:
            schema = self.schema(project["id"], task if declared["tasks"] else None)
        except ValueError:
            return None
        events = schema.get(EVENTS_KEY)
        if not isinstance(events, list):
            return None
        return sorted(str(e) for e in events)

    def _carried(
        self, project: dict[str, Any], task: str | None, machine: mr.Machine
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """What a session of ``task`` starts with of the settings each
        experiment adds (machine_rig.CARRIED_PATHS), and where from: the last
        session of the same experiment and task on this machine, else the
        experiment's own rig named like this machine, else nothing."""
        runs = [
            r
            for r in self.runs.values()
            if r.get("project") == project["id"]
            and r.get("rig_source") == MACHINE_SPEC
            and (
                r.get("rig_config") == machine.id
                # A 3.5.0 session, from before configs had ids: the same rig by name.
                or (not r.get("rig_config") and r.get("rig_name") == machine.name)
            )
            and r.get("mode") in {m.value for m in Mode if m is not Mode.MEASURE}
            and (r.get("task") or None) == (task or None)
            and isinstance(r.get("rig_carried"), dict)
        ]
        if runs:
            newest = max(runs, key=lambda r: r["started"])
            return dict(newest["rig_carried"]), {
                "kind": "last-session",
                "run": newest["id"],
                "started": newest["started"],
                "mode": newest.get("mode"),
                "label": f"as in the last session of this task with this rig config "
                f"({newest['started'][:10]}, {newest.get('mode')})",
            }
        root = Path(project["path"])
        own = [p for name, p in experiment_rig_files(root) if name == machine.name]
        none_label = (
            "no earlier session of this task with this rig config, and no rig of the config's "
            "name in the experiment, so no event goes out on a line"
        )
        if len(own) == 1:
            none_label = (
                f"no earlier session of this task with this rig config, and this experiment's "
                f"{own[0].relative_to(root).as_posix()} assigns no event lines, so no event "
                "goes out on a line"
            )
            try:
                merged = rig_mapping(own[0], shared=_shared_rigs(project))
            except ConfigError:
                merged = None
            if merged is not None:
                carried: dict[str, Any] = {}
                for path in mr.CARRIED_PATHS:
                    found, value = mr.get_path(merged.values, path)
                    if not found or value in (None, {}, []):
                        continue
                    in_machine, machine_value = mr.get_path(machine.values, path)
                    if not in_machine or machine_value != value:
                        carried[mr.dotted(path)] = value
                if carried:
                    relative = own[0].relative_to(root).as_posix()
                    return carried, {
                        "kind": "experiment-rig",
                        "file": relative,
                        "label": f"from this experiment's {relative} (no earlier session of "
                        "this task with this rig config)",
                    }
        return {}, {"kind": "none", "label": none_label}

    def _prefilled(
        self,
        project: dict[str, Any],
        task: str | None,
        machine: mr.Machine,
        declared: list[str] | None,
    ) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
        """The settings a session of ``task`` starts from: this machine's rig
        with the carried settings laid over it. Event names the task does not
        declare are left out, and so is a setting the machine has no section
        for; each is said in the third value."""
        carried, source = self._carried(project, task, machine)
        values = copy.deepcopy(machine.values)
        dropped: list[str] = []
        for text, value in carried.items():
            path = tuple(text.split("."))
            if declared is not None and path == mr.EVENT_LINES and isinstance(value, dict):
                kept = {k: v for k, v in value.items() if k in declared}
                dropped += [f"{k}: not an event of this task" for k in value if k not in kept]
                value = kept
            if declared is not None and path == mr.PHOTODIODE_EVENTS and isinstance(value, list):
                kept_list = [e for e in value if e in declared]
                dropped += [f"{e}: not an event of this task" for e in value if e not in kept_list]
                value = kept_list
            backend = mr.backend_ignoring(values, path)
            if backend is not None:
                # Carried from a session on another backend (an EDF file name
                # from the EyeLink, on a rig since moved to the mouse): the
                # rig would be refused whole for it.
                dropped.append(f"{text}: backend {backend} does not use it")
                continue
            if not mr.set_path(values, path, value):
                dropped.append(f"{text}: this machine's rig has no {'.'.join(path[:-1])}")
        return values, source, dropped

    def session_rig(
        self,
        key: str,
        task: str | None = None,
        mode: str | None = None,
        config: str | None = None,
    ) -> dict:
        """What the Run page's Rig section starts from (GET /api/session-rig): the
        chosen rig config of this machine (``config``, by id or name; the default when
        none), the settings a session of ``task`` starts with, the task's events and where
        the carried settings came from, and every config the chooser offers."""
        project = self.project(key)
        task = task or None
        is_mode = mode is None or mode in {m.value for m in Mode}
        declared = self._declared_events(project, task) if is_mode else None
        calibration_presets = None
        if (project.get("calibration_targets") or {}).get("presets"):
            try:
                calibration_presets = self._calibration_catalog(Path(project["path"]))
            except ConfigError as exc:
                calibration_presets = {"error": str(exc)}
        if not self.machine.index()["configs"]:
            # A machine before its first rig config: the ordinary state of a first
            # run, so an answer the page reads, not a refusal. What does not depend
            # on a rig (the task's events, the calibration presets) is still told.
            return {
                "missing": "no-rig-config",
                "message": mr.NOT_SET_UP,
                "machine": None,
                "config": None,
                "configs": [],
                "values": {},
                "events": declared,
                "task_events": self._task_events(project, task) if declared is not None else None,
                "events_source": None,
                "dropped": [],
                "reward_calibration": None,
                "calibration_presets": calibration_presets,
                "live_streams": None,
            }
        machine = self.machine.require(config or None)
        source: dict[str, Any] | None
        dropped: list[str]
        if mode == Mode.MEASURE.value:
            values, source, dropped = copy.deepcopy(machine.values), None, []
        else:
            values, source, dropped = self._prefilled(project, task, machine, declared)
        choices = self._machine_choices() or {"default": None, "configs": []}
        problem = next((c["problem"] for c in choices["configs"] if c["id"] == machine.id), None)
        return {
            "machine": {
                "id": machine.id,
                "name": machine.name,
                "file": str(machine.path),
                "sha256": machine.sha256,
                "values": machine.values,
                "problem": problem,
            },
            "config": {"id": machine.id, "name": machine.name},
            "configs": choices["configs"],
            "values": values,
            "events": declared,
            "task_events": self._task_events(project, task) if declared is not None else None,
            "events_source": source,
            "dropped": dropped,
            "reward_calibration": _reward_calibration_summary(machine.path),
            "calibration_presets": calibration_presets,
            "live_streams": self._live_stream_defaults(key, machine_spec(machine), values),
        }

    def rig_schema(self) -> dict[str, Any]:
        """RigConfig's JSON schema, as the workspace's alhazen has it: the Run
        page's rig fields take their choices (enums, defaults) from it, and
        from ``x-backend-ignores`` the settings to take out when a device's
        backend is changed (config.models.backend_ignored_fields)."""
        from alhazen.config.calibration_presets import CalibrationPreset

        return {
            **RigConfig.model_json_schema(),
            "x-backend-ignores": backend_ignored_fields(),
            "x-eyetracker-calibration-types": {
                "eyelink": EYELINK_CALIBRATION_TYPES,
                "viewpixx": SELF_DRIVEN_CALIBRATION_TYPES,
                "mouse_sim": MOUSE_SIM_CALIBRATION_TYPES,
            },
            # One calibration preset (configs/calibration.yaml), for its editor.
            "x-calibration-preset": CalibrationPreset.model_json_schema(),
        }

    def _resolve_rig(self, project: dict[str, Any], request: Launch, run_dir: Path) -> LaunchRig:
        """The rig this launch runs on; see LaunchRig. Every refusal comes
        before anything is written."""
        if request.rig:
            if request.rig_values is not None:
                raise ValueError(
                    "Rig settings for a session go with one of this machine's rig configs, not "
                    "with a rig named by its file"
                )
            if request.rig_config:
                raise ValueError("Name either a rig config of this machine or a rig file, not both")
            ref, shared = self._launch_rig(project, request.rig)
            merged = rig_mapping(ref.path, shared=shared)
            spec = ref.spec if ref.source == "alhazen" else str(ref.path)
            return LaunchRig(ref.name, ref.source, spec, ref.path, merged, ref)
        machine = self.machine.require(request.rig_config or None)
        if request.mode == Mode.MEASURE.value:
            if request.rig_values is not None:
                session, _removed = mr.strip_events(request.rig_values)
                if mr.rig_changes(machine.values, session):
                    raise ValueError(
                        "Measure rig measures this machine's rig as it is saved, and keeps what "
                        "it measures beside it: save the changes to this machine's rig first, "
                        "or reset them"
                    )
            ref = RigRef(machine.name, machine.path, "experiment")
            merged = MergedRig(copy.deepcopy(machine.values), None, None)
            return LaunchRig(
                machine.name,
                MACHINE_SPEC,
                str(machine.path),
                machine.path,
                merged,
                ref,
                machine=machine,
                changes=[],
                # Nothing carried from a measurement: it runs no task.
                carried=None,
            )
        task = self._events_task(project, request)
        is_mode = request.mode in {m.value for m in Mode}
        declared = self._declared_events(project, task) if is_mode else None
        prefilled, source, _dropped = self._prefilled(project, task, machine, declared)
        if request.rig_values is None:
            values = prefilled
        else:
            if not isinstance(request.rig_values, dict):
                raise ValueError("The session's rig settings must be a mapping")
            values = copy.deepcopy(request.rig_values)
            edited = any(
                mr.get_path(values, path) != mr.get_path(prefilled, path) for path in mr.EVENT_PATHS
            )
            if edited:
                source = {**source, "edited": True, "label": "chosen for this session"}
        if "extends" in values:
            raise ValueError("A session's rig is complete and extends nothing")
        changes = mr.rig_changes(machine.values, values)
        for change in changes:
            if any(change["path"] == mr.dotted(p) for p in mr.MACHINE_ONLY):
                raise ValueError(
                    "Whether real data may be collected is this machine's, not a session's: "
                    "change real_data in this machine's rig (an experiment's General page), "
                    "or reset it on the Run page"
                )
        names = mr.event_names(values)
        if declared is not None:
            undeclared = [n for n in names if n not in declared]
            if undeclared:
                raise ValueError(
                    f"This session's rig names events its task never declares: "
                    f"{', '.join(undeclared)}. Its events: {', '.join(declared) or 'none'}. "
                    "Clear those in the Rig section's Event lines (a pulse for an event that "
                    "never fires is a TTL silently missing from the recording)"
                )
        carried: dict[str, Any] = {}
        for path in mr.CARRIED_PATHS:
            found, value = mr.get_path(values, path)
            in_machine, machine_value = mr.get_path(machine.values, path)
            if found and (not in_machine or value != machine_value):
                carried[mr.dotted(path)] = value
        session_path = run_dir / machine.path.name
        ref = RigRef(machine.name, session_path, "experiment")
        return LaunchRig(
            machine.name,
            MACHINE_SPEC,
            str(session_path),
            session_path,
            MergedRig(values, None, None),
            ref,
            machine=machine,
            changes=changes,
            carried=carried,
            events_source=source,
            session_copy=True,
        )

    def _rig_origin_path(
        self, project: dict[str, Any], launch_rig: LaunchRig, run_dir: Path
    ) -> Path | None:
        """Where `start` writes rig-origin.json for the child to record, when
        the rig is this machine's and the project's alhazen takes the flag."""
        if launch_rig.machine is None or not takes_rig_origin(project):
            return None
        return run_dir / "rig-origin.json"

    def _live_stream_key(self, key: str, spec: str) -> str:
        return f"{key}|{spec}"

    def _remembered_live_streams(self) -> tuple[dict[str, Any], str | None]:
        """Every rig's last Live monitor choice (LIVE_STREAMS_FILE), and why
        it could not be read (None when it could, or there is none yet). A
        file that cannot be read is not a reason to refuse the rig: the
        problem goes to the Run page beside the switches (``problem`` in
        ``_live_stream_defaults``), which then start from the rig."""
        path = self.directory / LIVE_STREAMS_FILE
        if not path.is_file():
            return {}, None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            return {}, f"the remembered choices in {path} cannot be read ({e})"
        if not isinstance(data, dict):
            return {}, f"the remembered choices in {path} are not a JSON object"
        return data, None

    def _live_stream_defaults(
        self, key: str, spec: str, values: Mapping[str, Any]
    ) -> dict[str, Any]:
        """The Run page's starting position for the two switches: the last
        choice launched with this rig here, else the rig's own settings, with
        ``problem`` saying why a remembered choice was not used."""
        remembered, problem = self._remembered_live_streams()
        entry = remembered.get(self._live_stream_key(key, spec))
        if entry is not None:
            try:
                choice = LiveStreams.model_validate(entry)
            except ValueError as e:
                problem = f"the remembered choice for this rig is not valid ({e})"
            else:
                return {**choice.model_dump(), "remembered": True, "problem": None}
        monitor = values.get("live_monitor") or {}
        return {
            "gaze_traces": monitor.get("gaze_traces", True) is not False,
            "camera": monitor.get("camera", True) is not False,
            "remembered": False,
            "problem": problem,
        }

    def _remember_live_streams(self, key: str, spec: str, choice: LiveStreams) -> None:
        """Keep a launch's switches for this rig. A memory that could not be
        read is replaced: what it held was already unusable, and the Run page
        has said so."""
        remembered, _problem = self._remembered_live_streams()
        remembered[self._live_stream_key(key, spec)] = choice.model_dump()
        replace_atomically(
            self.directory / LIVE_STREAMS_FILE, json.dumps(remembered, indent=2, sort_keys=True)
        )

    def _live_streams(self, project: dict[str, Any], request: Launch) -> LiveStreams | None:
        """The switches to send with a launch, or None to send none: none
        chosen, or a project whose alhazen does not take them. Asking such a
        project to start with a stream off is refused, saying why, rather
        than starting it with the stream on."""
        choice = request.live_streams
        if choice is None or request.mode not in LIVE_STREAM_MODES:
            return None
        if takes_live_streams(project):
            return choice
        if choice.gaze_traces and choice.camera:
            return None
        raise ValueError(
            "This experiment's alhazen cannot start the live monitor with its gaze traces or "
            "eye camera off; update its alhazen, or turn both on and switch them off on the "
            "live monitor"
        )

    def _one_task(self, project: dict[str, Any], request: Launch) -> str | None:
        """The name to send as ``--task`` in a mode launch of a project whose
        run.py declares one task (``run_experiment(task_class=...)``), so that
        its sessions name their task as every other session does — a command
        without one is deprecated since alhazen 2.5 and refused in 3.0.

        None, and nothing sent, when the launch is not of that kind, when the
        project's alhazen predates the flag (`ONE_TASK_FLAG_SINCE`; its run.py
        would refuse it), or when the extra arguments already carry a
        ``--task`` — an experiment that reads its own, as attention-clamp's
        run.py does, is named there, and a second ``--task`` would contradict
        it. The name comes from the task's parameter schema, read in the
        project's interpreter (`schema`, which caches it and which the page
        has usually asked for already): run.py holds only the class, so the
        file alone cannot say it. A name that cannot be read refuses the
        launch, saying how to name the task by hand, rather than starting a
        session that names none.

        Asked from `_command`, after the rig is checked, so a launch with two
        problems is refused for the one it always was. The price: when the
        schema is not cached (run.py changed since the page last asked), the
        read happens under `start`'s lock, and the page's polls wait the
        seconds it takes.
        """
        if request.mode not in {m.value for m in Mode}:
            return None
        declared = project_tasks(Path(project["path"]))
        # A table, or one that cannot be read: the Task menu's business
        # (`_task_for`), whose refusal of an unreadable table must be the one
        # the person sees, not a schema error from here.
        if declared["tasks"] or declared["error"]:
            return None
        if _alhazen_release(project.get("alhazen_version")) < ONE_TASK_FLAG_SINCE:
            return None
        typed = _extra_arguments(request.extra_args, frozenset())
        if any(token.split("=", 1)[0] == "--task" for token in typed):
            return None
        how = "type --task <its name> in the extra arguments to name it yourself"
        try:
            schema = self.schema(project["id"])
        except ValueError as exc:
            raise ValueError(
                f"Every session names its task, and {project['name']}'s one task cannot be "
                f"named for --task because its parameter schema cannot be read ({exc}); {how}"
            ) from exc
        name = schema.get(TASK_NAME_KEY)
        if not isinstance(name, str):
            raise ValueError(
                f"Every session names its task, and {project['name']}'s alhazen did not say "
                f"its one task's name, though registration recorded alhazen "
                f"{project.get('alhazen_version')}; open Project settings and save, to "
                f"register it again, or {how}"
            )
        return name

    def _task_for(self, project: dict[str, Any], request: Launch) -> str | None:
        """The Task menu's task for this launch: the one asked for, else the
        one the menu opens on (run.py's ``default_task=``, else the first
        declared), for an experiment that declares several — sent as
        ``--task`` either way, so the session never falls back on run.py's
        own default. None for one that declares one (named by `_one_task`
        instead) and for a standalone script (which has no task). Each
        refusal says what to change, before anything is written."""
        declared = project_tasks(Path(project["path"]))
        if declared["error"]:
            raise ValueError(declared["error"])
        names = [task["name"] for task in declared["tasks"]]
        is_mode = request.mode in {m.value for m in Mode}
        if not names or not is_mode:
            if request.task:
                what = (
                    "A standalone script"
                    if not is_mode
                    else f"{project['name']}'s run.py, which declares one task,"
                )
                raise ValueError(
                    f"{what} takes no task; clear the task, or declare several with "
                    "run_experiment(tasks=...)"
                )
            return None
        task = request.task or declared["default"]
        if task not in names:
            raise ValueError(
                f"{project['name']} declares no task {task!r}; choose one of {', '.join(names)}"
            )
        return task

    def _params_source(self, project: dict[str, Any], request: Launch) -> str | None:
        """The launch's parameters as the operator chose them, for
        ``--params-source``: the Task parameters entry's file, by its
        project-relative path, with the entry's label, e.g.
        ``configs/task-light.yaml (Task parameters "Main (less trials)")``;
        "as edited on the Run page" after the path when the values sent
        differ from the file's. An entry with no file (the task's own
        defaults) is named by its label alone.

        None — send nothing, so the session names the copy it runs as it
        always has — for a launch with no parameters or no entry label, and
        for a project whose alhazen does not take the flag (its probe did
        not report the params-source capability).
        """
        if "params-source" not in (project.get("capabilities") or []):
            return None
        if request.parameters is None and request.parameters_yaml is None:
            return None
        label = request.parameter_set
        if label is None:
            return None
        sets = self.describe(project["id"])["parameter_sets"]
        entry = next((e for e in sets if e["label"] == label), None)
        where = f'(Task parameters "{label}")'
        if entry is None or entry["params"] is None:
            return f"the Run page's values {where}"
        sent = (
            parse_parameters(request.parameters_yaml)
            if request.parameters_yaml is not None
            else request.parameters
        )
        try:
            chosen = self.config(project["id"], entry["params"])["values"]
        except (OSError, ValueError):
            chosen = None
        # Unreadable now (moved, or broken since the menu was drawn): say
        # only what was chosen, not whether it was edited.
        edited = " as edited on the Run page" if chosen is not None and chosen != sent else ""
        return f"{entry['params']}{edited} {where}"

    def _check_parameter_set(
        self, project: dict[str, Any], request: Launch, task: str | None
    ) -> None:
        """Refuse a launch whose Task parameters label is not one of the
        project's, or whose task is not the one that entry runs, so the label
        the history shows cannot disagree with the session that ran. Checked
        before anything is written."""
        if request.parameter_set is None:
            return
        sets = self.describe(project["id"])["parameter_sets"]
        entry = next((e for e in sets if e["label"] == request.parameter_set), None)
        if entry is None:
            raise ValueError(
                f"{project['name']} has no Task parameters entry {request.parameter_set!r}; "
                f"choose one of {', '.join(e['label'] for e in sets)}"
            )
        is_mode = request.mode in {m.value for m in Mode}
        if entry["task"] is not None and is_mode and entry["task"] != task:
            raise ValueError(
                f"Task parameters {request.parameter_set!r} run the task {entry['task']}, "
                f"but the launch names {task}; choose the entry again"
            )

    def start(self, request: Launch) -> dict[str, Any]:
        with self.lock:
            if self.active:
                raise ValueError(
                    "Another run is active. Finish or stop it before starting a new one."
                )
            if self.rig_measure.active:
                raise ValueError(
                    "A rig is being measured on the Rigs page. Finish or stop it before "
                    "starting a run."
                )
            key = uuid.uuid4().hex
            run_dir = self.directory / "runs" / key
            # Who it is for and who runs it, from the people registry when the
            # page selected records: resolved first, so every check after
            # this one sees the subject the record names.
            request, identity = self._identity(self.project(request.project), request)
            recorded_in = _experimenter_destination(
                self.project(request.project), request, identity
            )
            demographics_in = _demographics_destination(
                self.project(request.project), request, identity
            )
            # The rig, resolved once: this machine's (with the session's
            # changes and event lines) unless the client named another.
            launch_rig = self._resolve_rig(self.project(request.project), request, run_dir)
            command = self._command(
                request,
                run_dir,
                experimenter=identity["experimenter"] if recorded_in == "session.json" else None,
                demographics=(
                    _demographics(identity) if demographics_in == "session.json" else None
                ),
                launch_rig=launch_rig,
            )
            if request.parameters is not None and request.parameters_yaml is not None:
                raise ValueError("Supply either parameter fields or YAML, not both")
            values = (
                parse_parameters(request.parameters_yaml)
                if request.parameters_yaml is not None
                else request.parameters
            )
            text = yaml.safe_dump(values, sort_keys=False) if values is not None else None
            if text is not None:
                parse_parameters(text)
            project = self.project(request.project)
            training: dict[str, Any] | None = None
            if request.mode == Mode.TRAINING.value:
                (ladder_name, stage_id), launched = self._training_launch(project, request)
                task = launched.task
                # For the history and run.json: which rung, and whether it
                # was a rehearsal (simulate mode, headless) of it.
                training = {
                    "ladder": ladder_name,
                    "stage": stage_id,
                    "rehearse": request.rehearse,
                }
            else:
                task = self._task_for(project, request)
                self._check_parameter_set(project, request, task)
            merged = launch_rig.merged
            named_site = launch_site(project, request)
            site_record = {"site": named_site.as_json()} if named_site is not None else {}
            # What run.json and launch.json say was launched: "machine" for
            # this machine's rig, else the named rig as the client sent it.
            launched_rig = Path(request.rig).as_posix() if request.rig else MACHINE_SPEC
            # The Live monitor switches as launched become this rig's starting
            # position on the Run page next time (_live_stream_defaults).
            sent_streams = self._live_streams(project, request)
            if sent_streams is not None:
                self._remember_live_streams(
                    project["id"],
                    machine_spec(launch_rig.machine) if launch_rig.machine else launched_rig,
                    sent_streams,
                )
            (run_dir / "media").mkdir(parents=True)
            started = now()
            # The launch as it was decided, written once and never again
            # (mode "x"): run.json changes as the run goes on, this does not,
            # so a record renamed on the General page later never rewrites
            # who a past session was for or who ran it.
            launch = {
                "schema_version": LAUNCH_SCHEMA_VERSION,
                "run": key,
                "project": {"id": project["id"], "name": project["name"], "path": project["path"]},
                "mode": request.mode,
                "task": task,
                "parameter_set": request.parameter_set,
                "training": training,
                "rig": launched_rig,
                "rig_name": launch_rig.name,
                "rig_source": launch_rig.source,
                # Which of this machine's rig configs, by id (None for a named rig).
                "rig_config": launch_rig.machine.id if launch_rig.machine else None,
                # For a session on this machine's rig: where it came from and
                # what this session changed (rig-origin.json holds the same).
                "rig_origin": launch_rig.origin(key),
                "started": started,
                "command": command,
                "identity": identity,
                "experimenter_recorded_in": recorded_in,
                # Where the subject's age and sex are recorded, likewise:
                # "session.json", "workspace", or None when neither is known.
                "demographics_recorded_in": demographics_in,
                # The recording site the launch named, only when it named one.
                **site_record,
            }
            with (run_dir / "launch.json").open("x", encoding="utf-8") as stream:
                json.dump(launch, stream, indent=2, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            if text is not None:
                (run_dir / "params.yaml").write_text(text, encoding="utf-8")
            # A copy of the rig, for the record; the run itself reads the rig
            # where it is, so relative paths in it keep their usual
            # experiment-working-directory meaning. A whole file is copied as
            # it is, comments and all. A file that extends a shared rig is
            # only half of what ran, so rig.yaml is the merged rig instead,
            # and the file as written is kept beside it as rig-source.yaml.
            # This machine's rig: the session's own file, rig-<name>.yaml,
            # is what the child runs (with the machine's gamma and reward
            # calibration beside it), and rig.yaml the same bytes, for the
            # record; Measure rig runs the machine's file itself.
            if launch_rig.machine is not None:
                if launch_rig.session_copy:
                    session_file = mr.write_session_rig(
                        run_dir,
                        launch_rig.machine,
                        merged.values,
                        launch_rig.origin(key) or {},
                        self.machine.companions(launch_rig.machine),
                    )
                    (run_dir / "rig.yaml").write_bytes(session_file.read_bytes())
                else:
                    (run_dir / "rig.yaml").write_bytes(launch_rig.machine.path.read_bytes())
                origin_path = self._rig_origin_path(project, launch_rig, run_dir)
                if origin_path is not None:
                    origin_path.write_text(
                        json.dumps(launch_rig.origin(key), indent=2, ensure_ascii=False),
                        encoding="utf-8",
                    )
            elif merged.base is None:
                (run_dir / "rig.yaml").write_bytes(launch_rig.path.read_bytes())
            else:
                (run_dir / "rig.yaml").write_text(
                    _merged_rig_text(request.rig, merged), encoding="utf-8"
                )
                (run_dir / "rig-source.yaml").write_bytes(launch_rig.path.read_bytes())
            run = {
                "id": key,
                "project": project["id"],
                "name": project["name"],
                "mode": request.mode,
                # The task run, for the history and anyone reading run.json;
                # None for a project with one task and for a script.
                "task": task,
                # The Task parameters entry it was launched from, by its
                # label; None when the client named none.
                "parameter_set": request.parameter_set,
                # The training stage ({ladder, stage, rehearse}) for a
                # Training launch; None for any other.
                "training": training,
                # What was launched: a project-relative path, stored as posix
                # whatever the client typed so run.json reads the same on
                # every OS, or `alhazen/<name>` for a shared rig; "machine"
                # for this machine's rig. The rig itself was resolved above.
                "rig": launched_rig,
                # Which rig that is, for the history (which shows the name,
                # not the file) and for anyone reading run.json.
                "rig_name": launch_rig.name,
                "rig_source": launch_rig.source,
                # Which of this machine's rig configs it ran on, by id (None for a
                # named rig): what the next session's event lines are carried from.
                "rig_config": launch_rig.machine.id if launch_rig.machine else None,
                # This machine's rig only: what the session changed from it
                # ({path, machine, session}), the settings each experiment
                # adds as this session had them (carried to the next session
                # of the same experiment and task here), and where its event
                # lines came from.
                **(
                    {
                        "rig_changes": launch_rig.changes,
                        "rig_carried": launch_rig.carried
                        if launch_rig.carried is not None
                        else None,
                        "rig_events_source": launch_rig.events_source,
                        "machine_rig": {
                            "file": str(launch_rig.machine.path),
                            "sha256": launch_rig.machine.sha256,
                        },
                    }
                    if launch_rig.machine is not None
                    else {}
                ),
                "started": started,
                "finished": None,
                "status": "running",
                "returncode": None,
                "command": command,
                "cwd": project["path"],
                "directory": str(run_dir),
                # subject, session and initials, for a mode that runs trials.
                **_run_identity(request),
                # The launch's snapshot of the subject and experimenter records
                # (launch.json holds the same, never rewritten), and where the
                # session itself records the experimenter: "session.json", or
                # "workspace" when its alhazen predates the flag (only here
                # and in launch.json), None when no experimenter was chosen.
                "identity": identity,
                "experimenter_recorded_in": recorded_in,
                "demographics_recorded_in": demographics_in,
                # The recording site the launch named, only when it named one.
                **site_record,
                # The seed the launch passed, None when it passed none: the
                # session then draws its own, and _keep_drawn_seed fills it in
                # from the console. Read off the command, which is what the
                # child was actually told.
                "seed": seed_argument(command),
                # The measurements a Measure rig run was asked for, in run
                # order as the page listed them; None for any other launch.
                "measurements": list(request.measurements) if request.measurements else None,
                # Measure rig on one of this machine's rig configs: which version of it was
                # measured and its gamma and reward files as they were, so that the report
                # can be kept with the config when the run ends (_keep_rig_measurement).
                **(
                    {
                        "rig_measurement": {
                            "config": config_stamp(
                                launch_rig.machine,
                                self.machine.find(launch_rig.machine.id).entry.get("revision", 0),
                            ),
                            "companions": companion_state(launch_rig.machine.path),
                            "entry": None,
                        }
                    }
                    if request.mode == Mode.MEASURE.value and launch_rig.machine is not None
                    else {}
                ),
            }
            self.runs[key] = run
            self._save_run(run)
            env = _child_env(project)
            env["PYTHONUNBUFFERED"] = "1"
            # So that a stop ends the console with who asked for it
            # (alhazen.cli.main.STOPPED_BY_ENV).
            env["ALHAZEN_STOPPED_BY"] = "the dashboard"
            try:
                with (run_dir / "console.log").open("wb") as log:
                    self.process = subprocess.Popen(
                        command,
                        cwd=project["path"],
                        env=env,
                        stdin=subprocess.DEVNULL,
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        start_new_session=os.name != "nt",
                        creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                        if os.name == "nt"
                        else 0,
                        preexec_fn=hear_the_interrupt if os.name != "nt" else None,
                    )
            except OSError as exc:
                run.update(status="failed", finished=now(), error=str(exc))
                self._save_run(run)
                return dict(run)
            self.active = key
            self.worker = threading.Thread(
                target=self._finish, args=(key, self.process), daemon=True
            )
            self.worker.start()
            return dict(run)

    def _save_run(self, run: dict[str, Any]) -> None:
        replace_atomically(
            self.directory / "runs" / run["id"] / "run.json", json.dumps(run, indent=2)
        )

    def _finish(self, key: str, process: subprocess.Popen) -> None:
        code = process.wait()
        with self.lock:
            run = self.runs[key]
            if run["status"] == "stopping":
                # "cancelled" is the clean ending: the interrupt reached the run
                # and its teardown finished on its own. A run that had to be
                # killed has no such guarantee — no trials file, no manifest —
                # and its history must not read as if it had.
                status = "killed" if run.get("stopped") == "forced" else "cancelled"
            else:
                status = "completed" if code == 0 else "failed"
            run.update(status=status, returncode=code, finished=now())
            recorded = False
            try:
                self._keep_drawn_seed(run)
                recorded = self._keep_rig_measurement(run)
                self._save_run(run)
            except OSError as exc:
                run["finalization_error"] = f"Could not finalize run history: {exc}"
                log.exception("Could not finalize Workspace run %s", key)
            finally:
                self.active = None
                self.process = None
        if recorded:
            self._changed_rigs()

    def _keep_rig_measurement(self, run: dict[str, Any]) -> bool:
        """A Measure rig run on one of this machine's rig configs: copy its report into the
        config's measurements (cli/rig_measurements.py), with the experiment and run it came
        from. The experiment's own copy stays under its data root. True when one was kept;
        a failure to keep it is noted on the run, never raised (the run itself is over)."""
        kept = run.get("rig_measurement")
        if not isinstance(kept, dict) or kept.get("entry"):
            return False
        run_dir = Path(run["directory"])
        report = report_of(run_dir, measurement_status(run_dir))
        if report is None:
            return False
        try:
            config = self.machine.find(kept["config"]["id"])
            project = next((p for p in self.projects if p["id"] == run["project"]), {})
            catalog = [*(project.get("measurements") or []), *self.rig_measure.catalog()]
            affects: dict[str, list[str]] = {}
            for job in catalog:
                if job.get("affects") and not affects.get(job["key"]):
                    affects[job["key"]] = list(job["affects"])
            entry = RigMeasurementStore(config.folder).add(
                report,
                source={
                    "kind": "experiment",
                    "project": run["project"],
                    "name": run.get("name"),
                    "run": run["id"],
                    "report": str(report),
                },
                config=kept["config"],
                applied=applied_by_run(kept.get("companions") or {}, config.file, kept["config"]),
                affects=affects,
            )
        except (mr.MachineRigError, OSError, ValueError, KeyError) as exc:
            kept["error"] = f"not kept with the rig config: {exc}"
            return False
        kept["entry"] = entry["id"]
        return True

    def stop(self, key: str) -> None:
        with self.lock:
            if key != self.active or self.process is None:
                raise ValueError("This run is no longer active")
            process = self.process
            self.runs[key]["status"] = "stopping"
            self._save_run(self.runs[key])
            self._signal(process, force=False)
        threading.Thread(target=self._kill_later, args=(key, process), daemon=True).start()

    @staticmethod
    def _signal(process: subprocess.Popen, *, force: bool) -> None:
        if process.poll() is not None:
            return
        try:
            # sys.platform rather than os.name: mypy narrows on it, so the
            # branch for the other platform is not checked against this one's
            # stubs (Windows has no os.killpg or SIGKILL; POSIX no CTRL_BREAK).
            if sys.platform == "win32":
                if force:
                    process.kill()
                else:
                    # The child runs in its own group (CREATE_NEW_PROCESS_GROUP),
                    # so the break reaches it alone; its run.py turns the break
                    # into KeyboardInterrupt (alhazen.cli.console_break).
                    process.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                os.killpg(process.pid, signal.SIGKILL if force else signal.SIGINT)
        except ProcessLookupError:
            # The run exited between poll() and the signal. There is nothing
            # left to interrupt, and _finish is already recording how it ended.
            pass

    def _kill_later(self, key: str, process: subprocess.Popen) -> None:
        try:
            process.wait(timeout=STOP_GRACE_S)
        except subprocess.TimeoutExpired:
            self._force_kill(key, process)

    def _force_kill(self, key: str, process: subprocess.Popen) -> None:
        """Kill a run that outlived the grace — and say so wherever its history is read."""
        with self.lock:
            if process.poll() is not None:
                # It exited on its own at the last moment: nothing was forced,
                # and _finish will record the clean ending.
                return
            run = self.runs[key]
            run["stopped"] = "forced"
            self._save_run(run)
        # Written before the kill so that it is the log's last line: a killed
        # child writes nothing more, and _finish (which waits for the exit) runs
        # after this, so whoever reads the tail finds the verdict at the end.
        with (self.directory / "runs" / key / "console.log").open("ab") as log:
            log.write(
                f"\n[workspace] Run killed after {STOP_GRACE_S} s without exiting; "
                "its data may be incomplete because teardown did not finish.\n".encode()
            )
        self._signal(process, force=True)

    def close(self) -> None:
        self.rig_measure.close()
        with self.lock:
            if self.active:
                self.stop(self.active)
        if self.worker:
            # Long enough for the grace and the kill: leaving earlier would
            # strand the run as "stopping" for the next start to call interrupted.
            self.worker.join(timeout=STOP_GRACE_S + 5)

    def _run_alhazen(self, run: dict[str, Any]) -> str | None:
        """The alhazen the run's project is pinned to, or None when the
        project is no longer registered."""
        try:
            return self.project(run.get("project") or "").get("alhazen_version")
        except (ValueError, KeyError):
            return None

    def detail(self, key: str) -> dict[str, Any]:
        with self.lock:
            if key not in self.runs:
                raise ValueError("Unknown run")
            # As the history lists it, with an active run's drawn seed.
            run = self._listed(self.runs[key])
        directory = self.directory / "runs" / key
        log = directory / "console.log"
        tail = ""
        if log.exists():
            with log.open("rb") as stream:
                stream.seek(max(0, log.stat().st_size - 65536))
                tail = stream.read(65536).decode("utf-8", errors="replace")
        artifacts = []
        root = directory / "media"
        for path in sorted(root.rglob("*")):
            if (
                path.suffix.lower() in MEDIA_TYPES
                and path.is_file()
                and path.resolve().is_relative_to(root)
            ):
                stat = path.stat()
                artifacts.append(
                    {
                        # Posix, like every relative path the workspace hands out.
                        "path": path.relative_to(root).as_posix(),
                        "size": stat.st_size,
                        "modified": stat.st_mtime_ns,
                        "type": MEDIA_TYPES[path.suffix.lower()],
                    }
                )
                if len(artifacts) >= 500:
                    break
        # The existing session monitor retains its own authentication and pause
        # policy; offer its URL rather than reimplementing those controls.
        urls = re.findall(r"http://127\.0\.0\.1:\d+/\?token=[A-Za-z0-9_-]+", tail)
        return {
            **run,
            "log": tail,
            # Why a failed run failed, for the Run page beside Start
            # (alhazen.cli.launch_failure); None for any other run.
            "failure": launch_failure(tail, run),
            "artifacts": artifacts,
            # What a launch without trials (demo, movies, a script) says it is
            # doing, read from its console; None for one that runs trials.
            "viewer": viewer_report(run.get("mode"), tail),
            # After a stop asked for here: the interrupt's tracebacks, for the
            # page to fold under one line (alhazen.cli.stop_fold); else None.
            "stop": stop_report(run, tail),
            "monitor": urls[-1] if urls else None,
            # Whether the dashboard can serve its own live monitor page for
            # this run's alhazen (cli/monitor_proxy.py); else the page frames
            # the session's own, and says so.
            "monitor_adapted": monitor_adapts(self._run_alhazen(run)),
            "alhazen_version": self._run_alhazen(run),
            "measurement": measurement_status(directory),
        }
