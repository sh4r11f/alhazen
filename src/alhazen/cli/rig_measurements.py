"""A rig config's measurements: Measure rig's reports, kept with the config they measured.

A measurement describes the machine, so it belongs with the machine: with one of this
machine's rig configs (cli/machine_rig.py), not with whichever experiment happened to be
open when it was taken. Each config keeps its own (docs/measure-rig.md "Where the
measurements are kept"):

    <config folder>/measurements/index.json      one entry per run, newest last
    <config folder>/measurements/<id>.json       the run's report, byte for byte
    <config folder>/measurements/<id>/           what the run wrote beside it (a luminance CSV)
    <config folder>/measurements/replaced/       a gamma file an Apply replaced, kept to roll back

``<config folder>`` is ``configs/<name>/`` (``machine-rig/`` itself for the first config), so a
config's measurements move with it when it is renamed and go to the trash with it.

Two ways in, one store:

- **The Rigs page** measures a config with no experiment (:class:`RigMeasureRuns`): the
  dashboard's own alhazen runs ``alhazen run --mode measure --rig <the config's file>
  --measure-out <run folder>``. That is measure mode as it always was: it runs no task and
  needs no experiment, opens the config's display and devices as a session would, and offers
  alhazen's own measurements only (an experiment package's come with that experiment).
- **An experiment's Run page** keeps Measure rig before a session: the experiment's run.py
  writes its report under its data root as before, and the workspace copies it here when the
  run ends, with the experiment and run it came from.

Either way the entry records the config's revision and file hash at the time, and what the
run applied to the config (a reward calibration the run stored beside the config's file, or a
gamma fit applied afterwards with :meth:`RigMeasurementStore.apply_gamma`), each with the
config revision it was applied to.

Nothing here opens a device or a window: the measuring is the child's.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from alhazen.cli import machine_rig as mr
from alhazen.config.gamma import (
    GAMMA_FILENAME_SUFFIX,
    THROUGH_CORRECTION,
    fit_measurements,
    write_gamma,
)
from alhazen.config.reward_calibration import REWARD_CALIBRATION_SUFFIX
from alhazen.data.atomic import replace_atomically
from alhazen.modes.measure_jobs import RESULT_STATES

STORE = mr.MEASUREMENTS
INDEX = "index.json"
REPLACED = "replaced"
INDEX_SCHEMA = 1
# A report larger than this is not one Measure rig wrote.
MAX_REPORT_BYTES = 20 * 1024 * 1024
# What a job's result is, for "the latest per job": a result, or a measurement that ran and
# gave the wrong answer or broke. Unavailable, cancelled and blocked say nothing about the rig
# as it is, so they never hide an earlier result (they are shown as a later attempt).
VERDICT_STATES = frozenset(RESULT_STATES | {"failed", "error"})
ENTRY_ID = re.compile(r"[0-9]{8}T[0-9]{6}Z(-[0-9]+)?")
# How long a summary line may be in the index and in what the platform is sent.
MAX_SUMMARY = 240
# What a subject ID typed on the Rigs page may be: a plain code, as the CLI's --sub.
SUBJECT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


def hear_the_interrupt() -> None:
    """Run in a child process before its program starts: SIGINT is handled, not ignored.

    Stop interrupts a session or a measurement with SIGINT, and a process inherits an
    ignored SIGINT from a launcher that was itself started in the background
    (``alhazen dashboard &``, nohup, a service): Python then never raises
    KeyboardInterrupt, the session runs to its last trial, and Stop looks
    ignored until the grace runs out. The child's own handling starts from the
    default whatever the launcher inherited.
    """
    signal.signal(signal.SIGINT, signal.SIG_DFL)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def companions(rig_file: Path) -> dict[str, Path]:
    """The files kept beside a config's rig that a measurement can write: its gamma and its
    reward calibration, whether or not they exist yet."""
    return {
        "gamma": rig_file.with_name(rig_file.stem + GAMMA_FILENAME_SUFFIX),
        "reward": rig_file.with_name(rig_file.stem + REWARD_CALIBRATION_SUFFIX),
    }


def companion_state(rig_file: Path) -> dict[str, str | None]:
    """Each companion's hash (None when absent), taken before a run so that what the run
    wrote to the config can be told afterwards."""
    return {what: _sha(path) for what, path in companions(rig_file).items()}


def _short(text: Any) -> str:
    text = "" if text is None else str(text)
    return text if len(text) <= MAX_SUMMARY else text[: MAX_SUMMARY - 1] + "…"


class RigMeasurementStore:
    """One config's measurements (see the module docstring)."""

    def __init__(self, config_folder: Path) -> None:
        self.folder = Path(config_folder) / STORE
        self.lock = threading.RLock()

    # -- reading ------------------------------------------------------------------------

    def entries(self) -> list[dict[str, Any]]:
        """Every entry, oldest first; [] when nothing was measured or the index is unreadable
        (the reports themselves stay; nothing here rewrites a file it cannot read)."""
        path = self.folder / INDEX
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        entries = data.get("entries") if isinstance(data, dict) else None
        return [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []

    def ordered(self) -> list[dict[str, Any]]:
        """The entries oldest first by when they were measured (a run the dashboard lost is
        recorded only when it starts again, after later ones)."""
        return sorted(self.entries(), key=lambda e: (str(e.get("at") or ""), str(e.get("id"))))

    def entry(self, entry_id: str) -> dict[str, Any]:
        for found in self.entries():
            if found.get("id") == entry_id:
                return found
        raise ValueError(f"No measurement {entry_id!r} for this config")

    def report(self, entry_id: str) -> dict[str, Any]:
        """The whole report of one entry, as the run wrote it."""
        entry = self.entry(entry_id)
        path = self.folder / str(entry["file"])
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"The report of {entry_id} cannot be read: {exc}") from exc
        if not isinstance(value, dict):
            raise ValueError(f"The report of {entry_id} is not a report")
        return value

    def latest(self) -> dict[str, dict[str, Any]]:
        """Per measurement key: its latest verdict (passed, measured, failed or error) with the
        entry it came from, and a later attempt that gave none (unavailable, cancelled,
        blocked) when there is one, so the page can say both."""
        out: dict[str, dict[str, Any]] = {}
        for entry in reversed(self.ordered()):
            for job in entry.get("jobs") or []:
                key = job.get("key")
                if not isinstance(key, str):
                    continue
                state = job.get("state")
                seen = out.get(key)
                if seen is not None and seen.get("state") is not None:
                    continue
                record = {
                    "key": key,
                    "title": job.get("title") or key,
                    "group": job.get("group"),
                    "state": state,
                    "ok": job.get("ok"),
                    "summary": job.get("summary") or "",
                    "affects": job.get("affects") or [],
                    "at": entry.get("at"),
                    "entry": entry.get("id"),
                    "source": entry.get("source"),
                    # Which version of the config it was taken on, so the page can say
                    # when the config has changed since (a re-measure may be due).
                    "config": entry.get("config"),
                }
                if state in VERDICT_STATES:
                    if seen is None:
                        out[key] = {**record, "later": None}
                    else:
                        out[key] = {**record, "later": seen["later"]}
                elif seen is None:
                    out[key] = {
                        "key": key,
                        "title": record["title"],
                        "group": record["group"],
                        "state": None,
                        "affects": record["affects"],
                        "later": {k: record[k] for k in ("state", "summary", "at", "entry")},
                    }
        return out

    def view(self, *, limit: int = 50) -> dict[str, Any]:
        """What the Rigs page and the Run page show: the latest per job and the history,
        newest first."""
        entries = self.ordered()
        return {
            "latest": self.latest(),
            "history": list(reversed(entries))[:limit],
            "count": len(entries),
        }

    def summary(self, *, limit: int = 32) -> dict[str, Any] | None:
        """The latest verdict per measurement in a few short lines, for the platform's
        read-only view of the config (machine_rig_sync); None when nothing was measured."""
        latest = self.latest()
        jobs = [
            {
                "key": v["key"],
                "title": _short(v.get("title"))[:80],
                "state": v.get("state") or (v.get("later") or {}).get("state"),
                "ok": v.get("ok"),
                "summary": _short(v.get("summary") or (v.get("later") or {}).get("summary"))[:160],
                "at": v.get("at") or (v.get("later") or {}).get("at"),
            }
            for v in latest.values()
        ]
        if not jobs:
            return None
        jobs.sort(key=lambda j: str(j.get("at") or ""), reverse=True)
        entries = self.ordered()
        return {"at": entries[-1].get("at") if entries else None, "jobs": jobs[:limit]}

    # -- writing ------------------------------------------------------------------------

    def _save(self, entries: list[dict[str, Any]]) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        replace_atomically(
            self.folder / INDEX,
            json.dumps({"schema": INDEX_SCHEMA, "entries": entries}, indent=2, ensure_ascii=False),
        )

    def _new_id(self, at: datetime) -> str:
        stem = at.strftime("%Y%m%dT%H%M%SZ")
        taken = {e.get("id") for e in self.entries()}
        candidate, index = stem, 1
        while candidate in taken or (self.folder / f"{candidate}.json").exists():
            candidate = f"{stem}-{index}"
            index += 1
        return candidate

    def add(
        self,
        report_path: Path,
        *,
        source: dict[str, Any],
        config: dict[str, Any],
        applied: list[dict[str, Any]] | None = None,
        affects: dict[str, list[str]] | None = None,
    ) -> dict[str, Any]:
        """Copy one run's report (and the folder of files it wrote beside it, when there is
        one) into the store and index it. The report is copied, never moved: an experiment's
        own copy stays under its data root, where its run links to it. ``affects`` names, per
        measurement key, what in the rig it bears on (the catalog's)."""
        report_path = Path(report_path)
        if report_path.stat().st_size > MAX_REPORT_BYTES:
            raise ValueError(f"{report_path} is too large to be a measurement report")
        raw = report_path.read_bytes()
        report = json.loads(raw.decode("utf-8"))
        if not isinstance(report, dict) or not isinstance(report.get("jobs"), list):
            raise ValueError(f"{report_path} is not a Measure rig report with a job list")
        found = report.get("provenance")
        provenance: dict[str, Any] = found if isinstance(found, dict) else {}
        with self.lock:
            entry_id = self._new_id(datetime.now(timezone.utc))
            self.folder.mkdir(parents=True, exist_ok=True)
            replace_atomically(self.folder / f"{entry_id}.json", raw.decode("utf-8"))
            beside = report_path.with_suffix("")
            folder = None
            if beside.is_dir():
                shutil.copytree(beside, self.folder / entry_id)
                folder = entry_id
            by_key = affects or {}
            jobs = []
            for job in report["jobs"]:
                if not isinstance(job, dict) or not isinstance(job.get("key"), str):
                    continue
                jobs.append(
                    {
                        "key": job["key"],
                        "title": _short(job.get("title") or job["key"]),
                        "group": job.get("group"),
                        "state": job.get("state"),
                        "ok": job.get("ok"),
                        "summary": _short(job.get("summary")),
                        "affects": list(by_key.get(job["key"]) or []),
                        # What a luminance ramp was shown through, when its
                        # report says: one read through a correction verifies
                        # it and is never offered as a gamma to apply.
                        **({"through": through} if (through := _through(job)) else {}),
                    }
                )
            entry = {
                "id": entry_id,
                "file": f"{entry_id}.json",
                "folder": folder,
                "at": provenance.get("finished") or provenance.get("started") or _now(),
                "started": provenance.get("started"),
                "ok": bool(report.get("ok")),
                "stopped": bool(report.get("stopped")),
                "selected": [k for k in report.get("selected") or [] if isinstance(k, str)],
                "jobs": jobs,
                "source": source,
                "config": config,
                "rig_sha256": provenance.get("rig_sha256"),
                "alhazen": provenance.get("alhazen"),
                "applied": list(applied or []),
                "recorded": _now(),
            }
            entries = self.entries()
            entries.append(entry)
            self._save(entries)
            return entry

    def record_applied(self, entry_id: str, applied: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            entries = self.entries()
            for entry in entries:
                if entry.get("id") == entry_id:
                    entry["applied"] = [*(entry.get("applied") or []), applied]
                    self._save(entries)
                    return entry
        raise ValueError(f"No measurement {entry_id!r} for this config")

    def luminance_csv(self, entry_id: str) -> Path:
        """The photometer readings a luminance measurement of this entry wrote: the store's
        copy, else where the report says the run wrote them."""
        entry = self.entry(entry_id)
        job = next(
            (j for j in entry.get("jobs") or [] if j.get("key") == "monitor.luminance"), None
        )
        if job is None or job.get("state") not in RESULT_STATES:
            raise ValueError("This measurement has no luminance readings to fit")
        if entry.get("folder"):
            copy = self.folder / str(entry["folder"]) / "luminance.csv"
            if copy.is_file():
                return copy
        report = self.report(entry_id)
        for record in report.get("jobs") or []:
            if isinstance(record, dict) and record.get("key") == "monitor.luminance":
                path = (record.get("detail") or {}).get("readings_csv")
                if path and Path(path).is_file():
                    return Path(path)
        raise ValueError("The luminance readings of this measurement are no longer on disk")

    def apply_gamma(self, entry_id: str, rig_file: Path, config: dict[str, Any]) -> dict[str, Any]:
        """Fit the gamma from an entry's luminance readings and write it beside the config's
        file, as ``alhazen calibrate gamma --rig <file> --measurements <csv>`` does. The gamma
        file it replaces is kept in ``replaced/``. Recorded on the entry with the config
        revision it was applied to; returns that record."""
        csv_path = self.luminance_csv(entry_id)
        for record in self.report(entry_id).get("jobs") or []:
            if (
                isinstance(record, dict)
                and record.get("key") == "monitor.luminance"
                and _through(record) == THROUGH_CORRECTION
            ):
                raise ValueError(
                    "These readings were made through a gamma correction: they verify "
                    "it and cannot be applied. Measure through the identity ramp to fit "
                    "a gamma."
                )
        fit = fit_measurements(csv_path)
        target = companions(Path(rig_file))["gamma"]
        kept = None
        with self.lock:
            if target.is_file():
                replaced = self.folder / REPLACED
                replaced.mkdir(parents=True, exist_ok=True)
                stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
                kept_path = replaced / f"{target.stem}.{stamp}{target.suffix}"
                shutil.copy2(target, kept_path)
                kept = kept_path.name
            written = write_gamma(Path(rig_file), fit)
            applied = {
                "what": "gamma",
                "file": written.name,
                "value": round(float(fit["gamma"]), 4),
                **(
                    {"per_gun": [round(float(fit[f"gamma_{g}"]), 4) for g in "rgb"]}
                    if "gamma_r" in fit
                    else {}
                ),
                "at": _now(),
                "config": config,
                "replaced": kept,
                "sha256": _sha(written),
            }
            return self.record_applied(entry_id, applied)


def _through(job: dict[str, Any]) -> str | None:
    """What a report's luminance job says its patches were shown through (``identity`` or
    ``correction``); None when it does not say, as every report before this was recorded."""
    detail = job.get("detail")
    ramp = detail.get("ramp") if isinstance(detail, dict) else None
    through = ramp.get("through") if isinstance(ramp, dict) else None
    return through if isinstance(through, str) else None


def applied_by_run(
    before: dict[str, str | None], rig_file: Path, config: dict[str, Any]
) -> list[dict[str, Any]]:
    """What a run wrote beside the config's file, from the companions' hashes before it and
    now: a reward calibration ``reward.volume`` stored, or a gamma written meanwhile."""
    after = companion_state(rig_file)
    paths = companions(rig_file)
    return [
        {
            "what": what,
            "file": paths[what].name,
            "at": _now(),
            "config": config,
            "sha256": after[what],
            "by_run": True,
        }
        for what in ("reward", "gamma")
        if after.get(what) is not None and after.get(what) != before.get(what)
    ]


def config_stamp(machine: mr.Machine, revision: Any) -> dict[str, Any]:
    """Which version of which config a measurement or an applied value belongs to."""
    return {
        "id": machine.id,
        "name": machine.name,
        "revision": revision,
        "sha256": machine.sha256,
    }


def builtin_catalog() -> list[dict[str, Any]]:
    """alhazen's own measurements as the Rigs page lists them, in run order. An experiment
    package's measurements are not here: they come with that experiment, on its Run page."""
    from alhazen.modes.measure_builtin import builtin_jobs
    from alhazen.modes.measure_jobs import catalog

    return catalog({job.key: job for job in builtin_jobs()})


# ----------------------------------------------------------------------------------------
# The Rigs page's runs: one config measured with no experiment
# ----------------------------------------------------------------------------------------

RUNS = "rig-measurements"
STATUS_FILE = "measure-status.json"
LIVE_MONITOR = re.compile(r"live monitor: (http://127\.0\.0\.1:\d+/\S*)")
WRITTEN = re.compile(r"^written: (.+\.json)\s*$", re.M)
MAX_SELECTED = 64


def read_status(run_dir: Path) -> dict[str, Any] | None:
    """A run's queue as its child last wrote it; None when there is none (yet)."""
    path = run_dir / STATUS_FILE
    try:
        if not path.is_file() or path.stat().st_size > 1_000_000:
            return None
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def report_of(run_dir: Path, status: dict[str, Any] | None) -> Path | None:
    """The report a finished measurement run wrote: named by its status file, else by the
    ``written:`` line its console ends with (an alhazen that keeps no status file)."""
    named = (status or {}).get("report")
    if isinstance(named, str) and named:
        path = Path(named)
        if not path.is_absolute():
            path = run_dir / path
        if path.is_file():
            return path
    log = run_dir / "console.log"
    try:
        text = log.read_text(encoding="utf-8", errors="replace")[-65536:]
    except OSError:
        return None
    found = WRITTEN.findall(text)
    if found:
        path = Path(found[-1].strip())
        if path.is_file():
            return path
    return None


def check_selection(catalog: list[dict[str, Any]], selected: Any) -> list[str]:
    """The keys to run, checked as the child would check them: at least one, each offered
    once, with its prerequisites; in run order."""
    if not isinstance(selected, list) or not all(isinstance(k, str) for k in selected):
        raise ValueError("Send the measurements as a list of keys")
    if not selected:
        raise ValueError("Choose at least one measurement")
    if len(selected) > MAX_SELECTED:
        raise ValueError("Too many measurements selected")
    by_key = {job["key"]: job for job in catalog}
    seen: set[str] = set()
    for key in selected:
        if key in seen:
            raise ValueError(f"The measurement {key} is selected twice")
        if key not in by_key:
            raise ValueError(
                f"{key} is not one of alhazen's own measurements; an experiment's measurements "
                "run from that experiment's Run page"
            )
        seen.add(key)
    for key in selected:
        missing = [need for need in by_key[key]["requires"] if need not in seen]
        if missing:
            titles = ", ".join(by_key[need]["title"] for need in missing)
            raise ValueError(f"{by_key[key]['title']} needs {titles} in the same run")
    return [job["key"] for job in catalog if job["key"] in seen]


# A value given in advance for one measurement's input (--measure-input): a number, a
# word or a file name, on one line.
MAX_INPUT_CHARS = 200
ANSWERS = "measure-answers.json"


def input_names(job: dict[str, Any], *, parameters_only: bool = True) -> list[str]:
    """A catalog entry's input names ("volume_ml (mL)" -> "volume_ml"); without the readings
    taken during the run (``results``) when ``parameters_only``."""
    names = [str(entry).split(" ", 1)[0] for entry in job.get("inputs") or []]
    if parameters_only:
        readings = set(job.get("results") or [])
        names = [name for name in names if name not in readings]
    return names


def check_inputs(catalog: list[dict[str, Any]], keys: list[str], inputs: Any) -> list[str]:
    """Values declared in advance for the selected measurements, as ``--measure-input``
    pairs (``<key>.<name>=<value>``): each names an input a selected measurement lists as
    a parameter (never a reading taken during the run), once, on one line. Empty values
    are dropped: the measurement then asks for them while it runs."""
    if inputs is None:
        return []
    if not isinstance(inputs, dict):
        raise ValueError("Send the measurement parameters as an object")
    by_key = {job["key"]: job for job in catalog}
    pairs: list[str] = []
    for name, raw in inputs.items():
        if (
            not isinstance(name, str)
            or not isinstance(raw, (str, int, float))
            or isinstance(raw, bool)
        ):
            raise ValueError("Each measurement parameter is a name and a value")
        value = str(raw).strip()
        if not value:
            continue
        key, _, field = name.rpartition(".")
        if key not in keys or key not in by_key:
            raise ValueError(f"{name}: {key or name} is not a selected measurement")
        if field not in input_names(by_key[key]):
            listed = ", ".join(input_names(by_key[key])) or "none"
            raise ValueError(
                f"{name}: {by_key[key]['title']} takes no parameter {field!r} in advance "
                f"(its parameters: {listed})"
            )
        if len(value) > MAX_INPUT_CHARS or any(ch in value for ch in "\r\n\0"):
            raise ValueError(f"{name}: one line of at most {MAX_INPUT_CHARS} characters")
        pairs.append(f"{name}={value}")
    return pairs


def answer_prompt(
    run_dir: Path, status: dict[str, Any] | None, body: dict[str, Any]
) -> dict[str, Any]:
    """Write the dashboard's answer to the prompt a measurement run is waiting on: only to
    the prompt its status file shows now (an answer to one already answered, or to a run
    whose prompts are answered at the rig, is refused), into the run's answers file."""
    from alhazen.modes.measure_answers import write_answer

    if not isinstance(body, dict):
        raise ValueError("Send the answer as an object")
    if (status or {}).get("answers") != "dashboard":
        raise ValueError("This run's prompts are answered at the rig")
    prompt = (status or {}).get("prompt")
    if not isinstance(prompt, dict) or prompt.get("id") != body.get("prompt"):
        raise ValueError("That question has been answered or has changed; look again")
    answer: dict[str, Any] = {k: body[k] for k in ("value", "answer", "cancel") if k in body}
    return write_answer(run_dir / ANSWERS, str(prompt["id"]), answer)


class RigMeasureRuns:
    """Measure rig on the Rigs page: one of this machine's rig configs measured with the
    dashboard's own alhazen and no experiment, one run at a time, never while a session runs
    (``busy`` says why not, or None).

    Each run has a folder of its own under ``<state>/rig-measurements/<id>/`` (run.json,
    console.log, the status file and the report as the child wrote it); when it ends its
    report is copied into the config's store, wherever the config is by then.
    """

    def __init__(
        self,
        directory: Path,
        machine: mr.MachineRigs,
        *,
        lock: Any,
        busy: Callable[[], str | None],
        python: str | None = None,
        on_recorded: Callable[[str], None] | None = None,
    ) -> None:
        self.folder = Path(directory) / RUNS
        self.machine = machine
        self.lock = lock
        self.busy = busy
        self.python = python or sys.executable
        self.on_recorded = on_recorded
        self.active: str | None = None
        self.process: subprocess.Popen | None = None
        self.worker: threading.Thread | None = None
        self.runs: dict[str, dict[str, Any]] = {}
        self._catalog: list[dict[str, Any]] | None = None
        for path in sorted(self.folder.glob("*/run.json")):
            try:
                run = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(run, dict) or "id" not in run:
                continue
            if run.get("status") in {"running", "stopping"}:
                # The dashboard went away with it running; its report, if any, is kept.
                run.update(status="interrupted", finished=_now())
                self._record(run, Path(path.parent))
                replace_atomically(path, json.dumps(run, indent=2))
            self.runs[run["id"]] = run

    def catalog(self) -> list[dict[str, Any]]:
        if self._catalog is None:
            self._catalog = builtin_catalog()
        return self._catalog

    def store(self, ref: str) -> tuple[mr.Config, RigMeasurementStore]:
        config = self.machine.find(ref)
        return config, RigMeasurementStore(config.folder)

    # -- starting -----------------------------------------------------------------------

    def command(
        self,
        rig_file: Path,
        keys: list[str],
        run_dir: Path,
        *,
        subject: str | None,
        windowed: bool,
        inputs: list[str] | None = None,
        answers: bool = False,
    ) -> list[str]:
        command = [self.python, "-u", "-m", "alhazen", "run", "--mode", "measure"]
        command += ["--rig", str(rig_file)]
        for key in keys:
            command += ["--measure", key]
        for pair in inputs or []:
            command += ["--measure-input", pair]
        command += ["--measure-status", str(run_dir / STATUS_FILE)]
        if answers:
            # The page answers the prompts (modes/measure_answers.py), not the rig's window.
            command += ["--measure-answers", str(run_dir / ANSWERS)]
        command += ["--measure-out", str(run_dir)]
        # The live monitor, when a tracker measurement opens one, is linked from the Rigs
        # page; the child does not open a browser tab of its own.
        command += ["--no-live-monitor-browser"]
        if subject:
            command += ["--sub", subject]
        if windowed:
            command += ["--windowed"]
        return command

    def start(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict) or not body.get("id"):
            raise ValueError("Say which rig config to measure")
        catalog = self.catalog()
        keys = check_selection(catalog, body.get("measurements"))
        by_key = {job["key"]: job for job in catalog}
        subject = str(body.get("subject") or "").strip()
        needing = [by_key[k]["title"] for k in keys if by_key[k].get("subject") == "required"]
        if needing and not subject:
            raise ValueError(
                f"{', '.join(needing)} measure the subject in the chair: give a subject ID"
            )
        wants = needing or [k for k in keys if by_key[k].get("subject") == "optional"]
        if subject and not SUBJECT.fullmatch(subject):
            raise ValueError("A subject ID is letters, digits, dashes and underscores")
        sent_subject = subject if wants and subject else None
        windowed = bool(body.get("windowed"))
        inputs = check_inputs(catalog, keys, body.get("inputs"))
        answers = body.get("answers", "rig")
        if answers not in {"rig", "dashboard"}:
            raise ValueError("Say where the prompts are answered: at the rig or on the dashboard")
        with self.lock:
            reason = self.busy()
            if reason:
                raise ValueError(reason)
            if self.active:
                raise ValueError(
                    "A rig is being measured already. Finish or stop it before starting another."
                )
            config = self.machine.find(str(body["id"]))
            machine = self.machine.require(config.id)
            status = self.machine.config_status(config, None)
            if status.get("problem"):
                raise ValueError(
                    f"{config.name} does not load, so it cannot be measured: {status['problem']}"
                )
            key = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:6]
            run_dir = self.folder / key
            run_dir.mkdir(parents=True)
            command = self.command(
                machine.path,
                keys,
                run_dir,
                subject=sent_subject,
                windowed=windowed,
                inputs=inputs,
                answers=answers == "dashboard",
            )
            run = {
                "id": key,
                "config": config_stamp(machine, config.entry.get("revision", 0)),
                "file": str(machine.path),
                "measurements": keys,
                "subject": sent_subject,
                "windowed": windowed,
                # Where its prompts are answered, and the values declared in advance.
                "answers": answers,
                "inputs": inputs,
                "command": command,
                "started": _now(),
                "finished": None,
                "status": "running",
                "returncode": None,
                "companions": companion_state(machine.path),
                "entry": None,
            }
            self.runs[key] = run
            self._save(run)
            env = dict(os.environ)
            env["PYTHONUNBUFFERED"] = "1"
            # The console log is read as UTF-8 (see workspace._child_env).
            env["PYTHONIOENCODING"] = "utf-8"
            try:
                with (run_dir / "console.log").open("wb") as log:
                    self.process = subprocess.Popen(
                        command,
                        # The config's own folder: measure mode looks for a rig name in the
                        # current folder, and the config's gamma and reward files are there.
                        cwd=str(machine.path.parent),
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
                run.update(status="failed", finished=_now(), error=str(exc))
                self._save(run)
                return self.describe(run)
            self.active = key
            self.worker = threading.Thread(
                target=self._finish, args=(key, self.process), daemon=True
            )
            self.worker.start()
            return self.describe(run)

    # -- ending -------------------------------------------------------------------------

    def _save(self, run: dict[str, Any]) -> None:
        replace_atomically(self.folder / run["id"] / "run.json", json.dumps(run, indent=2))

    def _finish(self, key: str, process: subprocess.Popen) -> None:
        code = process.wait()
        with self.lock:
            run = self.runs[key]
            if run["status"] == "stopping":
                status = "killed" if run.get("stopped") == "forced" else "cancelled"
            else:
                # Measure mode exits 1 when a measurement failed or produced no result: the
                # run itself completed, and its report says which.
                status = "completed" if code in (0, 1) else "failed"
            run.update(status=status, returncode=code, finished=_now())
            self._record(run, self.folder / key)
            self._save(run)
            self.active = None
            self.process = None
        if run.get("entry") and self.on_recorded is not None:
            self.on_recorded(run["config"]["id"])

    def _record(self, run: dict[str, Any], run_dir: Path) -> None:
        """Copy the run's report into its config's store; a run that wrote none (stopped
        before it started, a child that failed to start) records nothing."""
        report = report_of(run_dir, read_status(run_dir))
        if report is None or run.get("entry"):
            return
        try:
            config, store = self.store(run["config"]["id"])
        except mr.MachineRigError as exc:
            run["record_error"] = f"the config is gone: {exc}"
            return
        rig_file = Path(run["file"])
        applied = applied_by_run(run.get("companions") or {}, rig_file, run["config"])
        if config.file != rig_file:
            # A config is not renamed while it is measured (MachineRigBusy), so its file
            # should not have moved: the report is kept, but what the run wrote beside a
            # file that is no longer the config's is not recorded as applied to it.
            applied = []
            run["record_note"] = (
                f"The config's file moved during the measurement ({rig_file.name} → "
                f"{config.file.name}); what the run wrote beside it is not recorded as applied"
            )
        affects = {job["key"]: list(job.get("affects") or []) for job in self.catalog()}
        try:
            entry = store.add(
                report,
                source={"kind": "rig", "run": run["id"]},
                config=run["config"],
                applied=applied,
                affects=affects,
            )
        except (OSError, ValueError) as exc:
            run["record_error"] = str(exc)
            return
        run["entry"] = entry["id"]

    def stop(self, key: str | None = None) -> None:
        with self.lock:
            key = key or self.active
            if not key or key != self.active or self.process is None:
                raise ValueError("This measurement is no longer running")
            process = self.process
            self.runs[key]["status"] = "stopping"
            self._save(self.runs[key])
            _signal(process, force=False)
        threading.Thread(target=self._kill_later, args=(key, process), daemon=True).start()

    def _kill_later(self, key: str, process: subprocess.Popen, grace: float = 30.0) -> None:
        try:
            process.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            with self.lock:
                if process.poll() is not None:
                    return
                self.runs[key]["stopped"] = "forced"
                self._save(self.runs[key])
            _signal(process, force=True)

    def answer(self, key: str | None, body: dict[str, Any]) -> dict[str, Any]:
        """Answer the prompt the running measurement is waiting on (the page's form when its
        prompts are answered on the dashboard)."""
        with self.lock:
            if not key or key != self.active:
                raise ValueError("This measurement is no longer running")
            run_dir = self.folder / key
        return answer_prompt(run_dir, read_status(run_dir), body)

    def close(self) -> None:
        with self.lock:
            active = self.active
        if active:
            # It may have ended between the check and the stop.
            with contextlib.suppress(ValueError):
                self.stop(active)
        if self.worker:
            self.worker.join(timeout=35)

    # -- what the page reads ------------------------------------------------------------

    def describe(self, run: dict[str, Any]) -> dict[str, Any]:
        """A run as the page shows it: its record, its queue and, while it runs, the live
        monitor's address and the console's last lines."""
        run_dir = self.folder / run["id"]
        tail = ""
        try:
            with (run_dir / "console.log").open("rb") as stream:
                size = stream.seek(0, os.SEEK_END)
                stream.seek(max(0, size - 16384))
                tail = stream.read().decode("utf-8", errors="replace")
        except OSError:
            pass
        live = LIVE_MONITOR.findall(tail) if run.get("status") in {"running", "stopping"} else []
        shown = {k: v for k, v in run.items() if k not in {"command", "companions"}}
        return {
            **shown,
            "measurement": read_status(run_dir),
            "live": live[-1] if live else None,
            "log": "\n".join(tail.splitlines()[-30:]),
        }

    def view(self, ref: str) -> dict[str, Any]:
        """GET /api/machine-rigs/measurements?id=: the config's store (latest per measurement,
        history), the measurements the Rigs page offers, and this config's run in progress or
        its last one."""
        config, store = self.store(ref)
        with self.lock:
            runs = [r for r in self.runs.values() if (r.get("config") or {}).get("id") == config.id]
            active = self.runs.get(self.active) if self.active else None
        runs.sort(key=lambda r: str(r.get("started") or ""))
        last = runs[-1] if runs else None
        return {
            "id": config.id,
            "name": config.name,
            **store.view(),
            "catalog": self.catalog(),
            "run": self.describe(last) if last else None,
            "measuring": (active or {}).get("config", {}).get("id") if active else None,
            "busy": self.busy(),
        }


def _signal(process: subprocess.Popen, *, force: bool) -> None:
    """Interrupt a measurement run as the workspace interrupts a session (its own process
    group; CTRL_BREAK on Windows, which run's console_break turns into KeyboardInterrupt)."""
    import signal

    if process.poll() is not None:
        return
    try:
        if sys.platform == "win32":
            if force:
                process.kill()
            else:
                process.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            os.killpg(process.pid, signal.SIGKILL if force else signal.SIGINT)
    except ProcessLookupError:
        pass
