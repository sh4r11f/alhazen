"""Run one experiment and record what it did: the facts a comparison is made from.

``collect`` takes an experiment's files and gives one ``Evidence``. The experiment is
untrusted code, so every part of it runs inside the process sandbox (``isolated.Checker``:
no network, the check's limits on time and files) and what it leaves is read back as data
(``readback``). The same steps run whatever the experiment is; nothing here knows any
experiment's names.

For every task and parameter file of ``run.py``'s TASKS and PARAMETERS, and every seed:

1. the full session on simulated time, with the task's own simulated subject, on a clock
   that stands still between frames;
2. the same session and seed on a clock that also moves by seeded amounts (0 to 1.5 s per
   trial) while a row is written and the next trial is built;
3. the first trials again on a real window (off-screen X server, software OpenGL), with one
   image each time the picture changes.

Each is one sandbox step (``tuning.inside``), so a session that crashes or never ends is
that session's outcome and nothing more. Where the sandbox is missing nothing is run, and
where the window cannot be opened no pictures are made; ``Evidence.not_produced`` says
which part and why.

What this shows is software behaviour on simulated time: which frames were drawn and what
was recorded. It says nothing about a panel, a real clock or a subject.
"""

from __future__ import annotations

import json
import os
import re
import signal
import time
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from alhazen.agent import readback
from alhazen.agent.isolated import Checker, Step

VERSION = 2  # 2: each session has ``answers`` (``answer_table``)
MODULE = "alhazen.agent.tuning.inside"
FRAME_S = 1 / 60  # the evidence rig's monitor (``inside.RIG``)
MAX_RECORD_BYTES = 96 * 1024 * 1024
MAX_IMAGE_BYTES = 16 * 1024 * 1024
_IMAGE = re.compile(r"trial-\d{4}-picture-\d{5}\.png\Z")
_PNG = b"\x89PNG\r\n\x1a\n"


@dataclass(frozen=True)
class Limits:
    """How much one evidence run may do."""

    rendered_trials: int = 12  # per session
    picture_changes: int = 60  # images kept per rendered trial before thinning
    sessions: int = 32  # task and parameter file pairs
    step_seconds: float = 300  # one session, once
    render_seconds: float = 900  # one session's rendered trials
    total_seconds: float = 3600  # the whole run
    rows: int = 5_000
    events: int = 60_000
    keys: int = 20_000


@dataclass
class Evidence:
    """What one experiment did. ``sessions`` holds one entry per task, parameter file and
    seed (see ``docs/tune.md`` for the fields); ``not_produced`` lists each part that is
    missing with the reason. JSON all the way down."""

    version: int = VERSION
    isolation: str = ""
    seeds: list[int] = field(default_factory=list)
    limits: dict[str, Any] = field(default_factory=dict)
    frame_s: float = FRAME_S
    listing: dict[str, Any] = field(default_factory=dict)
    sessions: list[dict[str, Any]] = field(default_factory=list)
    not_produced: list[dict[str, str]] = field(default_factory=list)
    seconds: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Evidence:
        known = {k: data[k] for k in cls.__dataclass_fields__ if k in data}
        return cls(**known)

    def write(self, folder: Path) -> Path:
        """``evidence.json`` in ``folder`` (the images are already there)."""
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "evidence.json"
        path.write_text(json.dumps(self.as_dict(), indent=1) + "\n", encoding="utf-8")
        return path


def load(folder: Path) -> Evidence:
    """The evidence ``alhazen tune evidence`` wrote to ``folder``. A record of version 1
    has no ``answers``; they are made here from its still-clock runs, as version 2 does."""
    evidence = Evidence.from_dict(
        json.loads((folder / "evidence.json").read_text(encoding="utf-8"))
    )
    for session in evidence.sessions:
        if "answers" not in session:
            session["answers"] = answer_table((session.get("runs") or {}).get("still") or {})
    return evidence


def ending(row: Mapping[str, Any] | None) -> str:
    """How a trial ended, by alhazen's own ``completed`` and ``success``."""
    if row is None:
        return "no row"
    if row.get("completed") is not True:
        return "not completed"
    success = row.get("success")
    return (
        "completed, success"
        if success is True
        else ("completed, no success" if success is False else "completed")
    )


def answer_table(run: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Which keys were pressed in the trials of each condition of one run, and how those
    trials ended: per condition (its parameters as the experiment names them), the trials
    built, and for each different sequence of keys pressed in a trial, the number of
    trials and their endings. An ending is ``ending`` with the experiment's own outcome
    name in brackets. Conditions are in the order they first appeared.

    Two experiments that swap their two answer keys, each with a simulated subject that
    follows its own mapping, differ here and nowhere else when the answers are equally
    frequent."""
    pressed: dict[Any, list[str]] = {}
    for press in run.get("keys") or []:
        pressed.setdefault(press.get("n"), []).append(str(press.get("key")))
    table: dict[str, dict[str, Any]] = {}
    for trial in run.get("trials") or []:
        condition = trial.get("condition")
        entry = table.setdefault(
            json.dumps(condition, sort_keys=True),
            {"condition": condition, "trials": 0, "pressed": {}},
        )
        entry["trials"] += 1
        keys = pressed.get(trial.get("n"), [])
        row = trial.get("alhazen") if trial.get("recorded") else None
        how = ending(row)
        if row is not None and row.get("outcome") is not None:
            how += f" [{row['outcome']}]"
        group = entry["pressed"].setdefault(
            json.dumps(keys), {"keys": keys, "trials": 0, "ended": {}}
        )
        group["trials"] += 1
        group["ended"][how] = group["ended"].get(how, 0) + 1
    return [
        {
            **entry,
            "pressed": [
                {**group, "ended": dict(sorted(group["ended"].items()))}
                for _, group in sorted(entry["pressed"].items())
            ],
        }
        for entry in table.values()
    ]


def collect(
    files: Mapping[str, bytes],
    *,
    seeds: Sequence[int] = (1,),
    limits: Limits | None = None,
    images: Path | None = None,
    checker: Checker | None = None,
    protect: Sequence[str | os.PathLike[str]] = (),
) -> Evidence:
    """Run the experiment in ``files`` ({relative path: bytes}) and record what it did.
    ``images``: the folder the pictures go to (none are kept without it). ``checker``: the
    sandbox to use, else the host's (``Checker.detect``, which is given ``protect``).
    Never raises for what the experiment does."""
    limits = limits or Limits()
    began = time.monotonic()
    evidence = Evidence(seeds=[int(s) for s in seeds], limits=asdict(limits))
    if checker is None:
        checker, why = Checker.detect(protect)
        if checker is None:
            evidence.not_produced = [
                {"part": "sessions", "why": why},
                {"part": "pictures", "why": why},
            ]
            return evidence
    evidence.isolation = checker.isolation
    deadline = began + limits.total_seconds

    def left(step: float = limits.step_seconds) -> float:
        return min(step, deadline - time.monotonic())

    step, listing = checker.run_module(
        files,
        MODULE,
        [json.dumps({"do": "list"})],
        name="sessions of run.py",
        seconds=max(5.0, min(60.0, left())),
        read=_read_listing,
    )
    declared = listing["sessions"]
    problem = listing["problem"] or ("" if declared else _said(step, "run.py declares no session"))
    evidence.listing = {
        "declared": len(declared),
        "problem": problem,
        "left_out": [_name(s) for s in declared[limits.sessions :]],
    }
    if evidence.listing["left_out"]:
        left_out = evidence.listing["left_out"]
        evidence.not_produced.append(
            {
                "part": "sessions",
                "why": f"{len(left_out)} of the {len(declared)} sessions run.py declares were "
                f"not run (the limit is {limits.sessions}): " + ", ".join(left_out),
            }
        )
    if not declared:
        evidence.not_produced = [
            {"part": "sessions", "why": problem},
            {"part": "pictures", "why": "no session was run"},
        ]
    no_pictures: dict[str, None] = {}
    for number, (declared_session, seed) in enumerate(
        (s, seed) for s in declared[: limits.sessions] for seed in evidence.seeds
    ):
        request = {
            "task": declared_session["task"],
            "parameters": declared_session["parameters"] if declared_session["given"] else None,
            "seed": seed,
        }
        session: dict[str, Any] = {
            "task": declared_session["task"],
            "parameters": declared_session["parameters"],
            "seed": seed,
            "frame_s": FRAME_S,
            "runs": {},
        }
        for clock in ("still", "moving"):
            session["runs"][clock] = _run(
                checker,
                files,
                {"do": "session", "moving": clock == "moving", **request},
                left(),
                limits,
            )
        session["settings"] = session["runs"]["still"].pop("settings", {})
        session["answers"] = answer_table(session["runs"]["still"])
        session["runs"]["moving"].pop("settings", None)
        chosen = choose(session["runs"]["still"]["trials"], limits.rendered_trials)
        if not chosen:
            rendered = _not_rendered(
                "no trial was asked for"
                if limits.rendered_trials <= 0
                else "the session built no trial to render"
            )
        elif images is None:
            rendered = _not_rendered("no folder was given for the pictures", len(chosen))
        else:
            rendered = _render(
                checker,
                files,
                {
                    "do": "render",
                    "trials": chosen,
                    "max_changes": limits.picture_changes,
                    **request,
                },
                left(limits.render_seconds),
                limits,
                images / f"session-{number + 1:02d}",
                session["runs"]["still"]["trials"],
            )
        if rendered["outcome"] == "partial":
            no_pictures[f"session {number + 1}: {rendered['reason']}"] = None
        elif rendered["outcome"] != "rendered":
            no_pictures[rendered["reason"]] = None
        session["rendered"] = rendered
        evidence.sessions.append(session)
    evidence.not_produced += [{"part": "pictures", "why": why} for why in no_pictures]
    evidence.seconds = round(time.monotonic() - began, 1)
    return evidence


def choose(trials: Sequence[Mapping[str, Any]], limit: int) -> list[int]:
    """Which trials to render, by the order they were built in: among the first
    ``8 * limit``, the first trial of each different condition, then the earliest others,
    ``limit`` at most. So as many conditions as that many trials can show."""
    window = [t for t in trials[: 8 * limit] if isinstance(t.get("n"), int)]
    seen: set[str] = set()
    first: list[int] = []
    rest: list[int] = []
    for trial in window:
        key = json.dumps(trial.get("condition"), sort_keys=True)
        (rest if key in seen else first).append(trial["n"])
        seen.add(key)
    return sorted((first + rest)[:limit])


# ------------------------------------------------------------------ reading back
def _name(session: Mapping[str, Any]) -> str:
    return f"{session['task']} ({session['parameters'] or 'its own parameters'})"


# The limits the sandbox sets on a step, by the signal the kernel sends when one is passed.
# The sandbox is Linux's, whatever host reads the record: the limits' signals by their
# numbers there, since ``signal`` only names those of the host it runs on.
_LINUX_SIGNALS = {6: "SIGABRT", 9: "SIGKILL", 11: "SIGSEGV", 24: "SIGXCPU", 25: "SIGXFSZ"}
_LIMIT_OF_SIGNAL = {
    "SIGXCPU": "the step's limit on processor time",
    "SIGXFSZ": "the step's limit on the size of a file",
    "SIGKILL": "sent from outside: the limit on memory or processor time, or the host",
}


def ended_by_signal(status: int | None) -> str:
    """What to say of a step that a signal ended, and "" for one that left by itself. A
    process the sandbox wraps reports the signal as 128 plus its number."""
    if status is None or 0 <= status <= 128 or status > 192:
        return ""
    number = -status if status < 0 else status - 128
    name = _LINUX_SIGNALS.get(number, "")
    if not name:
        try:
            name = signal.Signals(number).name
        except ValueError:
            name = f"signal {number}"
    limit = _LIMIT_OF_SIGNAL.get(name)
    return f"the step was ended by {name}" + (f" ({limit})" if limit else "")


def _said(step: Step, otherwise: str) -> str:
    if step.timed_out:
        return f"stopped at its time limit after {step.seconds:.0f} s"
    lines = [line for line in step.tail.strip().splitlines() if line.strip()]
    return lines[-1][:400] if lines else otherwise


def _read_listing(work: Path) -> dict[str, Any]:
    out: dict[str, Any] = {"sessions": [], "problem": ""}
    # The root of every read is the check folder: the code that ran could have put a
    # link where ``tuning`` was, and a root is resolved before anything is checked.
    raw = readback.read(work, work / "tuning" / "listing.json", 1 << 20, whole=True)
    try:
        data = json.loads(raw) if raw is not None else None
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return out
    out["problem"] = str(data.get("problem") or "")[:600]
    for item in data.get("sessions") or []:
        if not isinstance(item, dict) or not isinstance(item.get("task"), str):
            continue
        parameters = item.get("parameters")
        out["sessions"].append(
            {
                "task": item["task"][:200],
                "parameters": parameters[:400] if isinstance(parameters, str) else None,
                "given": bool(item.get("given")) and isinstance(parameters, str),
            }
        )
    return out


def _lines(work: Path) -> list[dict[str, Any]]:
    """The record's lines, each a JSON object with a kind. The folder's own path, which
    differs from run to run, is written ``<check>``."""
    raw = readback.read(work, work / "tuning" / "record.jsonl", MAX_RECORD_BYTES)
    if raw is None:
        return []
    text = raw.decode("utf-8", "replace").replace(str(work), "<check>")
    out = []
    for line in text.splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue  # a line cut off when the session was stopped
        if isinstance(item, dict) and isinstance(item.get("k"), str):
            out.append(item)
    return out


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _whole(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _session_record(lines: Sequence[Mapping[str, Any]], limits: Limits) -> dict[str, Any]:
    """Trials, events and keys from a record's lines; ``end`` is its last word, if any."""
    trials: dict[int, dict[str, Any]] = {}
    events: list[dict[str, Any]] = []
    keys: list[dict[str, Any]] = []
    out: dict[str, Any] = {"settings": {}, "end": {}, "truncated": []}
    for line in lines:
        kind, n = line["k"], _whole(line.get("n"))
        if kind == "settings":
            out["settings"] = {k: v for k, v in line.items() if k != "k"}
        elif kind == "build" and n is not None and len(trials) < limits.rows:
            trials[n] = {
                "n": n,
                "trial_index": line.get("trial"),
                "attempt": line.get("attempt"),
                "t_built": _number(line.get("t")),
                "delay_build_s": _number(line.get("delay")) or 0.0,
                "condition": _mapping(line.get("condition")),
                "recorded": False,
            }
        elif kind == "row" and n in trials:
            trials[n].update(
                recorded=True,
                t_written=_number(line.get("t")),
                delay_write_s=_number(line.get("delay")) or 0.0,
                alhazen=_mapping(line.get("alhazen")),
                times=_mapping(line.get("times")),
                experiment=_mapping(line.get("experiment")),
            )
        elif kind == "event" and _number(line.get("t")) is not None and len(events) < limits.events:
            events.append(
                {
                    "n": n,
                    "trial_index": line.get("trial"),
                    "name": str(line.get("name")),
                    "t": _number(line.get("t")),
                    "payload": _mapping(line.get("payload")),
                }
            )
        elif kind == "key" and _number(line.get("t")) is not None and len(keys) < limits.keys:
            keys.append({"n": n, "key": str(line.get("key")), "t": _number(line.get("t"))})
        elif kind == "end":
            out["end"] = line
        elif kind == "full":
            out["truncated"].append("the record reached its line limit and the session was stopped")
    for name, held, limit in (
        ("trials", trials, limits.rows),
        ("events", events, limits.events),
        ("keys", keys, limits.keys),
    ):
        if len(held) >= limit:
            out["truncated"].append(f"only the first {limit} {name} are kept")
    out.update(trials=[trials[n] for n in sorted(trials)], events=events, keys=keys)
    return out


def _outcome(step: Step, record: Mapping[str, Any], done: str) -> tuple[str, str]:
    """A step's outcome and, when it is not ``done``, the reason."""
    end = _mapping(record.get("end"))
    status = str(end.get("status") or "")
    recorded = sum(1 for t in record["trials"] if t["recorded"])
    if step.timed_out:
        return "timed_out", (
            f"stopped at its time limit after {step.seconds:.0f} s, with "
            f"{len(record['trials'])} trials built and {recorded} recorded"
        )
    if step.exit is None and not status:
        return "not_run", step.tail.strip()[:400]
    killed = ended_by_signal(step.exit)
    if killed:
        return "killed", (
            f"{killed}, with {len(record['trials'])} trials built and {recorded} recorded"
        )
    if status == "finished" and done == "finished":
        if recorded:
            return "finished", ""
        return "no_trials", "the session ended without recording a trial"
    if status == done:
        return done, ""
    if status in ("no_window", "not_built", "record_full", "stopped", "crashed"):
        reason = str(end.get("reason") or "")[:2000]
        if status == "stopped" and reason:
            # run.py left with a status: the last line it printed says what stopped it.
            said = _said(step, "")
            return status, f"{reason}: {said}" if said else reason
        return status, reason or _said(step, status)
    if status == "finished":
        return "ended_early", "the session ended before the trials to render were shown"
    return "crashed", _said(step, f"the step ended with status {step.exit} and no record")


def _run(
    checker: Checker,
    files: Mapping[str, bytes],
    request: Mapping[str, Any],
    seconds: float,
    limits: Limits,
) -> dict[str, Any]:
    if seconds < 5:
        return {
            "outcome": "not_run",
            "reason": "the evidence run's total time was used up",
            "seconds": 0.0,
            "trials": [],
            "events": [],
            "keys": [],
            "truncated": [],
        }
    step, record = checker.run_module(
        files,
        MODULE,
        [json.dumps(request)],
        name="session",
        seconds=seconds,
        read=lambda work: _session_record(_lines(work), limits),
    )
    outcome, reason = _outcome(step, record, "finished")
    record.pop("end")
    return {"outcome": outcome, "reason": reason, "seconds": step.seconds, **record}


def _not_rendered(reason: str, asked: int = 0) -> dict[str, Any]:
    return {
        "outcome": "not_produced",
        "reason": reason,
        "seconds": 0.0,
        "asked": asked,
        "missing": asked,
        "trials": [],
    }


def _render(
    checker: Checker,
    files: Mapping[str, bytes],
    request: Mapping[str, Any],
    seconds: float,
    limits: Limits,
    images: Path,
    session_trials: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    asked = len(request["trials"])
    if seconds < 5:
        return _not_rendered("the evidence run's total time was used up", asked)

    def read(work: Path) -> dict[str, Any]:
        lines = _lines(work)
        record = _session_record(lines, limits)
        record["rendered"] = _rendered_trials(lines, record, work, images)
        return record

    step, record = checker.run_module(
        files,
        MODULE,
        [json.dumps(request)],
        name="rendered trials",
        seconds=seconds,
        read=read,
        # The software renderer draws on every processor at once, and processor time is
        # counted over all of them: the step's own time is what limits it.
        cpu_seconds=seconds * (os.cpu_count() or 1),
    )
    outcome, reason = _outcome(step, record, "shown")
    if outcome not in ("shown", "finished"):
        # A step that did not end by itself was stopped inside a trial: its pictures are
        # not those of a whole trial, and it is not counted as rendered.
        whole = {t["n"] for t in record["trials"] if t.get("recorded")}
        record["rendered"] = [t for t in record["rendered"] if t["n"] in whole]
    conditions = {t["n"]: t["condition"] for t in session_trials}
    for trial in record["rendered"]:
        trial["same_condition_as_session"] = conditions.get(trial["n"]) == trial["condition"]
    missing = max(0, asked - len(record["rendered"]))
    if outcome in ("shown", "finished"):
        reason = "the session ended before the trials to render were shown" if missing else ""
        if not record["rendered"]:
            reason = "no picture was recorded"
    if not missing:
        outcome, reason = "rendered", ""
    elif record["rendered"]:
        # What was rendered is kept, and never passes for all that was asked for.
        outcome = "partial"
        reason = f"{missing} of the {asked} trials asked for were not rendered: {reason}"
    elif outcome in ("shown", "finished", "ended_early"):
        outcome = "not_produced"
    return {
        "outcome": outcome,
        "reason": reason,
        "seconds": step.seconds,
        "asked": asked,
        "missing": missing,
        "folder": images.name,
        "trials": record["rendered"],
    }


def _rendered_trials(
    lines: Sequence[Mapping[str, Any]], record: Mapping[str, Any], work: Path, images: Path
) -> list[dict[str, Any]]:
    """Each rendered trial's timeline. A picture lasts from the flip that showed it to the
    flip that showed the next; the last one to the moment the next trial is built, the
    interval between trials included, so its milliseconds exceed its frames."""
    built = {t["n"]: t for t in record["trials"]}
    shown = {
        line["n"]: line for line in lines if line["k"] == "shown" and _whole(line.get("n")) in built
    }
    out = []
    for n in sorted(shown):
        close = shown[n]
        frames, ended = _whole(close.get("frames")), _number(close.get("t"))
        kept = {name for name in close.get("kept") or [] if isinstance(name, str)}
        found = [
            line
            for line in lines
            if line["k"] == "picture"
            and line.get("n") == n
            and _whole(line.get("frame")) is not None
            and _number(line.get("t")) is not None
        ]
        if frames is None or ended is None or not found:
            continue
        timeline = []
        for index, line in enumerate(found):
            after = found[index + 1] if index + 1 < len(found) else None
            name = line.get("image") if line.get("image") in kept else None
            start = float(line["t"])  # when the flip that showed it returned
            end = float(after["t"]) if after else ended
            timeline.append(
                {
                    "image": _keep_image(work, images, name),
                    "hash": str(line.get("hash")),
                    "first_frame": line["frame"],
                    "frames": (after["frame"] if after else frames) - line["frame"],
                    "ms": round((end - start) * 1000, 3),
                    "events": _within(record["events"], "name", start, end, found[0]["t"]),
                    "keys": _within(record["keys"], "key", start, end, found[0]["t"]),
                }
            )
        trial = built[n]
        out.append(
            {
                "n": n,
                "trial_index": trial["trial_index"],
                "attempt": trial["attempt"],
                "condition": trial["condition"],
                "frames": frames,
                "thinned": bool(close.get("thinned")),
                # What was stamped after the trial was built and before its first flip.
                "before": _within(
                    record["events"], "name", trial["t_built"] or 0.0, found[0]["t"], found[0]["t"]
                ),
                "pictures": timeline,
            }
        )
    return out


def _within(
    items: Sequence[Mapping[str, Any]], name: str, start: float, end: float, first: float
) -> list[dict[str, Any]]:
    """The events or keys stamped while a picture was up, each with the frame of the trial
    it fell in (frame 0 is the trial's first flip). A stamp is read once the flip it
    belongs to has returned, so the frame is the one on the screen at that moment."""
    out = []
    for item in items:
        if start - 1e-9 <= item["t"] < end - 1e-9:
            frame = round((item["t"] - first) / FRAME_S)
            out.append(
                {name: item[name], "frame": frame, "ms": round((item["t"] - first) * 1000, 3)}
            )
    return out


def _keep_image(work: Path, images: Path, name: Any) -> str | None:
    """Copy one picture out of the check folder; None when it is not a PNG of ours."""
    if not isinstance(name, str) or not _IMAGE.match(name):
        return None
    body = readback.read(work, work / "tuning" / "pictures" / name, MAX_IMAGE_BYTES, whole=True)
    if body is None or not body.startswith(_PNG):
        return None
    images.mkdir(parents=True, exist_ok=True)
    (images / name).write_bytes(body)
    return f"{images.name}/{name}"


__all__ = ["Evidence", "Limits", "answer_table", "choose", "collect", "ending", "load"]
