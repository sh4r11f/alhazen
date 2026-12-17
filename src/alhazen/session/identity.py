"""The files that say what a run folder is, written together before trial 1.

A run folder has always carried ``config_snapshot.yaml``: the merged config,
the seed, both git trees and the environment. That is the complete record,
and it is long. Since alhazen 2.0 more files sit beside it, written by the
same call at the same moment, so a run folder says how it was set up to
someone who never opens the snapshot:

- ``session.json`` — a compact identity card (`session_card`): which
  experiment and which version of it, which task and mode, which subject and
  session and run, which rig and params file, the command the session was
  started with, which alhazen, and where the run's other files are. JSON
  rather than YAML so any language reads it with its standard library;
  ``schema_version`` so a reader can gate on its shape.
- ``rig.yaml`` — the complete rig the session was started with
  (`complete_rig`): the rig file merged over any shared rig it ``extends``,
  with every setting written out, the defaults alhazen filled in included.
  Up to alhazen 2.16 it was the rig file byte for byte, which for a file
  that extends a shared rig named only the experiment's half of the machine,
  and for any file left every default unsaid.
- ``rig-source.yaml`` — the rig file as written, byte for byte, comments and
  all: what rig.yaml was up to 2.16. Absent from runs recorded by 2.16 or
  earlier.
- ``rig-merged.yaml`` — for a rig file that ``extends`` one of alhazen's
  shared rigs, the file merged over the shared one, only the settings the two
  files write (`merged_rig`). rig.yaml is now a superset of it; it is still
  written because the run-folder layout only gains files outside a major
  version (docs/versioning.md). Not written for a rig that extends nothing.
- ``params.yaml`` — the params file it was started with, byte for byte, when
  there was one (none when the task ran on its params model's defaults).

rig-source.yaml and params.yaml are the files as they were, comments and all,
not a re-dump of the parsed config: what a person wrote is what they will
look for. rig.yaml is the rig as its files describe the machine, so it loads
as a rig file of its own (``--rig rig.yaml``) and gives the same rig. None of
them is the whole story, and the snapshot stays the authority on what RAN — a
test mode's reduced trial counts, a params hook's changes, a curriculum
stage's overrides and a mode standing a device down all show up in the
snapshot's merged values, not in the files that were started from.

**All or nothing.** The files are written in one step (`write_run_identity`)
with the snapshot last, and a failure removes whichever were already written.
So a run folder holding a snapshot always holds the rest, and one whose
snapshot could not be written is left as the build left it — which the runner
treats as "not a run" (session/runner.py) and data/paths.py lets the next
attempt reuse.

**Read early, written late.** The rig and params files are read when the
session is BUILT (`source_file`, called by build_session before the run
folder exists), not when it starts: an unreadable file then stops the session
before anything is written, and the bytes copied are the ones read moments
after the config was loaded rather than whatever the file holds once the
window has opened and the tracker connected.
"""

from __future__ import annotations

import copy
import json
import logging
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from alhazen.config.experiment import Experiment
from alhazen.config.loader import load_rig
from alhazen.config.models import (
    RigConfig,
    SessionConfig,
    age_number,
    normalize_age,
    normalize_sex,
)
from alhazen.config.reward_calibration import (
    load_reward_calibration,
    spacing_match,
    ul_per_pulse_on,
)
from alhazen.config.rigs import rig_mapping
from alhazen.config.site import Site
from alhazen.config.snapshot import build_provenance, write_snapshot
from alhazen.data.atomic import replace_atomically
from alhazen.data.environment import environment_record, try_packages_lock
from alhazen.data.paths import SessionPaths
from alhazen.errors import ConfigError
from alhazen.task.subject_kind import SubjectKind, subject_kind_of

log = logging.getLogger(__name__)

# The shape of session.json. It only ever goes up, and tests/unit/
# test_contracts.py pins it against tests/fixtures/contracts.json; a reader
# gates on it the way it gates on the manifest's.
SESSION_JSON_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class SourceFile:
    """A config file as the session was started with it: where it was, and
    its bytes, read once when the session was built."""

    path: Path
    content: bytes


def source_file(value: str | Path | None, what: str) -> SourceFile | None:
    """The file ``value`` names, read now; None when it names no file.

    ``value`` is what the session's ``sources`` says supplied a layer, and
    that is not always a path: a rig built in code is ``<inline>``, a task on
    its model's defaults is ``<defaults>``. Those name no file, so there is
    nothing to copy and the run records none. A value that IS a file and
    cannot be read is a ConfigError naming it (``what``: "rig", "params"),
    raised while nothing has been written yet.
    """
    if value is None:
        return None
    path = Path(value)
    if not path.is_file():
        return None
    try:
        return SourceFile(path=path.resolve(), content=path.read_bytes())
    except OSError as exc:
        raise ConfigError(
            f"cannot read the {what} file {path} to copy it into the run folder: {exc}"
        ) from exc


# What an experimenter's name and id may be. The name is recorded as typed
# (any script, one line); the id is a workspace record id or a lab's own code.
EXPERIMENTER_NAME_LIMIT = 120
EXPERIMENTER_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")


@dataclass(frozen=True)
class Experimenter:
    """Who ran a session, as session.json records it: a name, and the id of
    the record it came from when there is one (the experiment workspace's
    people registry). Recorded, never put in a path."""

    name: str
    id: str | None = None

    @classmethod
    def parse(cls, name: str | None, record_id: str | None = None) -> Experimenter | None:
        """``--experimenter`` / ``--experimenter-id`` as recorded, None when
        neither is given; a ValueError, in words for the console, otherwise."""
        if name is None and record_id is None:
            return None
        if name is None:
            raise ValueError("--experimenter-id needs --experimenter (the experimenter's name)")
        text = name.strip()
        if not text or len(text) > EXPERIMENTER_NAME_LIMIT:
            raise ValueError(
                f"the experimenter's name must be 1 to {EXPERIMENTER_NAME_LIMIT} characters"
            )
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
            raise ValueError("the experimenter's name must be one line of text")
        if record_id is not None and not EXPERIMENTER_ID.fullmatch(record_id):
            raise ValueError(
                "--experimenter-id must be letters, digits, '.', '_' or '-' (at most 64)"
            )
        return cls(name=text, id=record_id)

    def as_json(self) -> dict[str, str | None]:
        return {"id": self.id, "name": self.name}


@dataclass(frozen=True)
class SubjectDemographics:
    """The subject's age and sex, as session.json records them beside the id
    and initials. ``age`` is `normalize_age`'s text (years), ``sex`` one of
    `SUBJECT_SEXES`; each None when not recorded. Recorded, never put in a
    path."""

    age: str | None = None
    sex: str | None = None

    @classmethod
    def parse(cls, age: str | None, sex: str | None) -> SubjectDemographics | None:
        """``--age`` / ``--sex`` as recorded, None when neither is given; a
        ValueError in the rules' own words (config.models) otherwise."""
        if age is None and sex is None:
            return None
        return cls(
            age=None if age is None else normalize_age(age),
            sex=None if sex is None else normalize_sex(sex),
        )

    def as_json(self) -> dict[str, Any]:
        """``{age, sex}`` for session.json: the age as a number of years."""
        return {"age": None if self.age is None else age_number(self.age), "sex": self.sex}

    def as_participant_columns(self) -> dict[str, str]:
        """The participants.tsv columns a new subject's row gets: only the
        values given, as text, so a row never claims an empty answer."""
        columns = {}
        if self.age is not None:
            columns["age"] = self.age
        if self.sex is not None:
            columns["sex"] = self.sex
        return columns


@dataclass(frozen=True)
class RunIdentity:
    """What a run records about how it was set up, beyond its config.

    Built by build_session and handed to the runner, which writes it
    (`write_run_identity`) before trial 1 and stamps ``experiment.version``
    on every trial row, the manifest and the database row.

    - ``experiment`` — the experiment and version the data is filed under
      (`config.experiment.session_experiment`).
    - ``mode`` — the mode that started the session (``run``, ``test``,
      ``simulate``), or None for a session built directly with build_session.
    - ``rig_file`` / ``params_file`` — the files the session was started
      with, read at build time, or None where no file supplied that layer.
    - ``rig_merged`` — rig-merged.yaml's bytes (`merged_rig`), made at build
      time from ``rig_file``; None when the rig file extends nothing or there
      is no rig file.
    - ``rig_complete`` — rig.yaml's bytes (`complete_rig`), made at build
      time from ``rig_file``. Required whenever ``rig_file`` is given, and
      refused without one: rig.yaml is written from this, rig-source.yaml
      from ``rig_file``, and a record with only one of the two would say
      less about the machine than the run folder promises.
    - ``command`` — the command line the session was started with
      (`recorded_command`), or None for a session built in code, where no
      command line was parsed.
    - ``experimenter`` — who ran the session (``--experimenter``), or None
      when nobody said: the card then records null, "not recorded", never a
      guess.
    - ``demographics`` — the subject's age and sex (``--age``, ``--sex``),
      or None when neither was given: the card then records both as null.
    - ``training`` — the training-ladder stage the session runs
      (``alhazen.training.ladder.ResolvedStage.record``), or None for any
      session that is not one: the card's ``training`` is then null.
    - ``rig_origin`` — where the rig came from, for a session the experiment
      workspace launched on its machine rig (``--rig-origin``); the card's
      ``rig.origin``, null for any other session.
    """

    experiment: Experiment
    mode: str | None = None
    rig_file: SourceFile | None = None
    params_file: SourceFile | None = None
    rig_merged: bytes | None = None
    rig_complete: bytes | None = None
    command: tuple[str, ...] | None = None
    experimenter: Experimenter | None = None
    demographics: SubjectDemographics | None = None
    training: dict[str, Any] | None = None
    # What the session stood in for ({devices: [...], gaze: ...}): the
    # launch's choice (alhazen.modes.simulation.SimulateChoice) together with
    # every device that was in fact a stand-in (``devices`` below), or None
    # when no device was one: the card's ``simulated`` is then null.
    simulated: dict[str, Any] | None = None
    # The session's recording site (alhazen.config.site.Site), or None when
    # none was given: the card and the snapshot then have no ``site`` key.
    site: Site | None = None
    # What each device of the session was ({display: {backend, role, source,
    # implementation}, eyetracker: ..., ...}; alhazen.devices.stand_ins), or
    # None for a RunIdentity built by hand: the card's ``devices`` is then
    # null.
    devices: dict[str, Any] | None = None
    # Where the rig came from when the experiment workspace launched the
    # session on its machine rig (``--rig-origin``): the machine, its file
    # and hash, what this session changed, where its event lines came from.
    # None for a session started any other way.
    rig_origin: dict[str, Any] | None = None
    # For a task that declares presentation events: {onset, offset,
    # image_set, codes, checksums, ledger} (session/builder.py). None for
    # any other task: the card then has no ``presentations`` key and lists
    # no presentations file.
    presentations: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        # The two rig records come as a pair: rig.yaml (the complete rig)
        # and rig-source.yaml (the file as written). A caller that read the
        # file but never made the complete rig has a bug, refused here
        # rather than discovered as a run folder missing its rig.yaml.
        if (self.rig_file is None) != (self.rig_complete is None):
            raise ValueError(
                "RunIdentity takes rig_file and rig_complete together: rig_complete is "
                "complete_rig(rig_file), the run folder's rig.yaml, and rig_file is its "
                "rig-source.yaml. Got "
                + ("rig_file without rig_complete" if self.rig_file else "rig_complete alone")
            )


# How the alhazen console command is recorded: by its name, which is what a
# person types, rather than wherever pip put its launcher on this machine.
ALHAZEN_PROGRAM = "alhazen"


def recorded_command(invocation: Sequence[str], experiment_root: Path | None) -> tuple[str, ...]:
    """The command line to record: ``invocation`` (the program, then the
    arguments exactly as the command line parser received them) with the
    program made readable.

    The program is how the session would be started again: a ``run.py``
    inside the experiment's folder is recorded relative to that folder, with
    forward slashes (``run.py``, ``scripts/run.py``), so the record means the
    same after the checkout moves and names no one's home folder. A program
    outside the experiment (a task installed from a wheel, a test runner)
    is kept as it was started, and so is the ``alhazen`` command. The
    arguments are never rewritten — a path among them is what was typed, and
    changing it would record a command nobody ran. None of alhazen's flags
    carries a secret, so the arguments are recorded whole.

    An empty ``invocation`` is a caller's bug (there is always a program), so
    it is refused rather than recorded as an empty command.
    """
    if not invocation:
        raise ValueError("an invocation has at least its program; this one has no program")
    program, *arguments = (str(part) for part in invocation)
    if program != ALHAZEN_PROGRAM and experiment_root is not None:
        started = Path(program).resolve()
        root = experiment_root.resolve()
        # Outside the experiment's folder, the program is kept exactly as
        # it was started.
        if started.is_relative_to(root):
            program = started.relative_to(root).as_posix()
    return (program, *arguments)


def merged_rig(rig_file: SourceFile | None) -> bytes | None:
    """rig-merged.yaml's contents for a rig file that ``extends`` a shared
    rig: the file's settings merged over the shared rig's, as the session
    loaded them (`config.rigs.rig_mapping`), headed by what was merged. None
    when there is no rig file or it extends nothing — its rig.yaml copy is
    then the whole rig already.

    Called when the session is BUILT, like `source_file`, so the shared rig
    read is the one the session just loaded. A rig file that cannot be read
    or merged raises the ConfigError `rig_mapping` raises, naming the file —
    the session loaded the same file moments earlier, so that means it
    changed in between, and the session stops before anything is written.

    ``monitor.name`` is written in when the files leave it out: the session
    named the panel after the rig file (`config.loader.load_rig`), and a
    file called rig-merged.yaml, loaded on its own, would otherwise name it
    ``rig-merged`` — a different, uncalibrated monitor to PsychoPy.
    """
    if rig_file is None:
        return None
    merged = rig_mapping(rig_file.path)
    if merged.extends is None or merged.base is None:
        return None
    values = dict(merged.values)
    monitor = values.get("monitor")
    if monitor is None:
        values["monitor"] = {"name": rig_file.path.stem}
    elif isinstance(monitor, dict) and "name" not in monitor:
        # The name first, where a person reading the file looks for it.
        values["monitor"] = {"name": rig_file.path.stem, **monitor}
    # File names only: where the files were on this machine is session.json's
    # to say (`rig.file`), and a full path here would carry a home folder
    # into every copy of the data.
    header = (
        f"# The rig this run was started with, whole: {rig_file.path.name} (copied as\n"
        "# it was written to rig.yaml) merged over alhazen's shared rig\n"
        f"# '{merged.extends}' ({merged.base.name}), as the session loaded it. Written\n"
        "# by alhazen from the settings: the comments are in rig.yaml and in the\n"
        "# shared rig.\n"
    )
    body = yaml.safe_dump(values, sort_keys=False, allow_unicode=True)
    return (header + body).encode("utf-8")


def complete_rig(rig_file: SourceFile | None) -> bytes | None:
    """rig.yaml's contents: the rig file, merged over any shared rig it
    ``extends``, with every setting written out — the defaults alhazen fills
    in included — and loadable as a rig file of its own that gives the same
    rig. None when there is no rig file.

    Called when the session is BUILT, like `merged_rig`, so the files read
    are the ones the session just loaded; a file that no longer loads raises
    the ConfigError `load_rig` raises, and the session stops before anything
    is written.

    **Not every default can be written out.** The rig refuses a setting
    written where it does nothing (``max_dropped_per_trial`` under a policy
    other than ``abort_run``, a ``pulse`` on a still calibration target):
    such a file is a mistake when a person writes it, and alhazen holds its
    own output to the same rule, so the file loads again. Those defaults are
    left out, and the header says so. They are, by that rule, the ones that
    did not apply to this run. `_with_every_default_that_applies` has how.
    """
    if rig_file is None:
        return None
    rig = load_rig(rig_file.path)
    values = _with_every_default_that_applies(rig)
    # File names only, as in `merged_rig`: where the files were on this
    # machine is session.json's to say, and a full path would carry a home
    # folder into every copy of the data.
    merged = rig_mapping(rig_file.path)
    if merged.extends is not None and merged.base is not None:
        source = (
            f"{rig_file.path.name} merged over alhazen's shared rig '{merged.extends}' "
            f"({merged.base.name})"
        )
    else:
        source = rig_file.path.name
    header = (
        "# The complete rig this run was started with, written by alhazen: every\n"
        "# setting the rig had, defaults included, loadable as a rig file of its own.\n"
        f"# From: {source}.\n"
        "# Left out: defaults the rig refuses written out because they do nothing\n"
        "# under the settings above. The file as written, with its comments, is\n"
        "# rig-source.yaml. What the session RAN (a mode standing a device down) is\n"
        "# config_snapshot.yaml's config.rig.\n"
    )
    body = yaml.safe_dump(values, sort_keys=False, allow_unicode=True)
    return (header + body).encode("utf-8")


def _with_every_default_that_applies(rig: RigConfig) -> dict[str, Any]:
    """The rig's settings as plain data, with every default added that the
    rig accepts written out, in the rig model's own field order.

    How: start from the settings the files wrote (``exclude_unset``), which
    validate by construction, plus the monitor's name, which `load_rig`
    fills in from the file's stem and a copy named rig.yaml would otherwise
    take from its own. Then walk every setting of the full dump in order and
    add each missing one alone, keeping it only if the rig still validates.
    A default that is refused is one that does nothing here (see
    `complete_rig`). Adding a default changes no value, so the result is
    the same rig; that is checked at the end, and a difference raises rather
    than writing a rig.yaml that describes a different machine.

    One validation per missing setting, a few dozen on any shipped rig:
    about 2 ms, once, at build time.
    """
    full = rig.model_dump(mode="json")
    kept = rig.model_dump(mode="json", exclude_unset=True)
    _put(kept, ("monitor", "name"), rig.monitor.name)
    for path, value in _settings(full):
        if _holds(kept, path):
            continue
        attempt = copy.deepcopy(kept)
        _put(attempt, path, value)
        try:
            RigConfig.model_validate(attempt)
        except ValidationError:
            # Refused written out: a default that does not apply. Left out.
            continue
        kept = attempt
    # The promise rig.yaml makes: loading it gives this rig.
    if RigConfig.model_validate(kept).model_dump() != rig.model_dump():
        raise ConfigError(
            "alhazen could not write the complete rig: the settings it collected load as "
            "a different rig from the one the session loaded. This is a bug in alhazen "
            "(session/identity.py, _with_every_default_that_applies); report it with the rig "
            "file"
        )
    return _ordered_like(full, kept)


def _settings(
    tree: dict[str, Any], prefix: tuple[str, ...] = ()
) -> Iterator[tuple[tuple[str, ...], Any]]:
    """Every setting in a nested mapping, as (path of keys, value), in order.
    A non-empty mapping is a section, walked into; anything else (a number,
    a list, None, an empty mapping) is one setting."""
    for key, value in tree.items():
        if isinstance(value, dict) and value:
            yield from _settings(value, (*prefix, key))
        else:
            yield (*prefix, key), value


def _holds(tree: dict[str, Any], path: tuple[str, ...]) -> bool:
    """Whether ``tree`` has a value at ``path``."""
    node: Any = tree
    for key in path:
        if not isinstance(node, dict) or key not in node:
            return False
        node = node[key]
    return True


def _put(tree: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    """Set ``value`` at ``path`` in ``tree``, making the sections on the way."""
    node = tree
    for key in path[:-1]:
        node = node.setdefault(key, {})
    node[path[-1]] = value


def _ordered_like(model: dict[str, Any], tree: dict[str, Any]) -> dict[str, Any]:
    """``tree``'s keys in ``model``'s order, section by section, so rig.yaml
    reads in the order the rig model (and the docs) list its settings rather
    than in the order they were added."""
    return {
        key: (
            _ordered_like(model[key], tree[key])
            if isinstance(tree[key], dict) and isinstance(model[key], dict)
            else tree[key]
        )
        for key in model
        if key in tree
    }


def reward_record(
    cfg: SessionConfig, subject_kind: SubjectKind | None, rig_path: Path | None = None
) -> dict[str, Any]:
    """session.json's ``reward``: was the reward line open, which line, and
    what the params said pays on it.

    ``volumes`` is, for each entry of a monkey session's policy, the pulses
    it delivers and what the rig's reward calibration (the file beside
    ``rig_path``) says they come to in µL: ``ul_per_pulse`` and ``ul`` are
    null for a width never measured on this line at this voltage. An entry
    given in µL shows the count it became.

    ``line_open`` is False for a human session (no dispenser is opened,
    whatever the rig has), for a session with no declared subject_kind on a
    rig whose tracker says ``species: human``, and for a rig with no reward
    line. ``backend`` is
    the rig's as the session ran it: ``simulated`` in test and simulate
    modes, which stand a real pump down. ``policy`` is the params file's
    ``reward`` block (a monkey session's), or null; a task with undeclared
    params pays its class policy, which the snapshot's task code records.
    """
    hardware = cfg.rig.devices.reward
    tracker = cfg.rig.devices.eyetracker
    # Closed for a declared human, and for an undeclared session on a rig
    # whose tracker says species: human (task/subject_kind.py).
    closed_by_tracker = subject_kind is None and tracker is not None and tracker.species == "human"
    line_open = (
        hardware is not None and subject_kind is not SubjectKind.HUMAN and not closed_by_tracker
    )
    policy = cfg.task_params.get("reward") if subject_kind is SubjectKind.MONKEY else None
    volumes: dict[str, Any] | None = None
    if line_open and hardware is not None and isinstance(policy, dict):
        calibration = load_reward_calibration(rig_path) if rig_path is not None else None
        entries = dict(policy.get("by_outcome") or {})
        for key in ("on_fault", "on_calibration_target", "on_validation_target"):
            if policy.get(key):
                entries[key] = policy[key]
        volumes = {}
        for name, pulses in entries.items():
            width = int(pulses.get("pulse_ms", 200))
            measured = ul_per_pulse_on(calibration, pulse_ms=width, hardware=hardware)
            per = float(measured["ul_per_pulse"]) if measured else None
            asked = pulses.get("volume_ul")
            if asked is not None and per:
                count = max(1, round(float(asked) / per))
            else:
                count = int(pulses.get("n_pulses", 2))
            # As this train is delivered: a volume measured at another
            # spacing, or of another continuous opening, is not this
            # train's (config/reward_calibration.py spacing_match).
            # `spacing` says whether the entry was measured that way or
            # does not record its spacing.
            spacing: str | None = None
            if measured is not None:
                refusal, spacing = spacing_match(
                    measured, int(pulses.get("inter_pulse_ms", 200)), count
                )
                if refusal is not None:
                    measured, per = None, None
            volumes[name] = {
                "n_pulses": count,
                "pulse_ms": width,
                "volume_ul_asked": asked,
                "ul_per_pulse": per,
                "ul": round(count * per, 1) if per else None,
                "measured_at": measured.get("measured_at") if measured else None,
                "calibration_spacing": spacing,
            }
    card: dict[str, Any] = {
        "line_open": line_open,
        "backend": hardware.backend if line_open and hardware is not None else None,
        "line": (
            f"{hardware.device}/{hardware.channel}" if line_open and hardware is not None else None
        ),
        "voltage": hardware.voltage if line_open and hardware is not None else None,
        "policy": policy,
        "volumes": volumes,
    }
    if line_open and hardware is not None and hardware.polarity is not None:
        # A gated line (DATAPixx3): the gate's polarity and the pump settings
        # the operator declared, which set the volume a gate delivers. Added
        # only for such a line, so an NI-DAQ card is exactly what it was.
        card["polarity"] = hardware.polarity
        card["pump"] = hardware.pump.model_dump() if hardware.pump is not None else None
    return card


def record_reward_delivered(path: Path, totals: dict[str, Any]) -> None:
    """Add what reached the valve (``live_monitor.juice.juice_totals``) to
    session.json's ``reward`` as ``delivered``, at teardown.

    The card is written before trial 1 and this is its one later addition:
    the total a session paid is only known at its end. Added in 2.13.0
    without a schema bump: a new key, which a reader of schema 1 ignores.
    """
    card = json.loads(path.read_text(encoding="utf-8"))
    card.setdefault("reward", {})["delivered"] = totals
    replace_atomically(path, json.dumps(card, indent=2, ensure_ascii=False) + "\n")


def record_recording(path: Path, summary: dict[str, Any]) -> None:
    """Set session.json's ``recording`` at teardown: what the external
    recorder said at the start and the end, how often it was read between
    trials and how many of those reads found it unverified
    (devices/recording.py). A new key, no schema bump; a card without it is
    a run that did not ask."""
    unverified = summary.get("unverified_reads", 0)
    start = summary.get("start") or {}
    log.log(
        logging.WARNING if unverified or not start.get("verified") else logging.INFO,
        "recording: %s at start, %d of %d between-trial read(s) unverified, %d change(s)",
        "verified" if start.get("verified") else "NOT verified",
        unverified,
        summary.get("between_trial_reads", 0),
        summary.get("changes", 0),
    )
    if not path.exists():
        return
    card = json.loads(path.read_text(encoding="utf-8"))
    card["recording"] = summary
    replace_atomically(path, json.dumps(card, indent=2, ensure_ascii=False) + "\n")


def record_spikes(path: Path, summary: dict[str, Any]) -> None:
    """Set session.json's ``spikes`` at teardown: what the live spike source
    missed (gaps, or that it could not see them) and, for a sorter, its
    delay over the session, measured or not (devices/sorter_delay.py). A
    new key, no schema bump; a card without it is a run with no live
    source, or one that keeps no such account."""
    delay = summary.get("sorter_delay") or {}
    gaps = summary.get("gaps", 0)
    log.log(
        logging.WARNING if gaps or not summary.get("gaps_known") else logging.INFO,
        "live spikes: %s gap(s)%s; sorter delay measured for %s message(s), unknown for %s",
        gaps,
        "" if summary.get("gaps_known") else " seen, and gaps could not be seen throughout",
        delay.get("measured_messages", 0),
        delay.get("unmeasured_messages", 0),
    )
    if not path.exists():
        return
    card = json.loads(path.read_text(encoding="utf-8"))
    card["spikes"] = summary
    replace_atomically(path, json.dumps(card, indent=2, ensure_ascii=False) + "\n")


def record_visual_trigger(path: Path, summary: dict[str, int]) -> None:
    """Set session.json's ``visual_trigger`` at teardown: ``words`` raised
    and marks ``missing`` (VISUAL_TRIGGER_MISSING rows). A new key, no
    schema bump; a card without it had no visual trigger. Logged as well,
    and still logged when the card was never written."""
    log.log(
        logging.WARNING if summary.get("missing") else logging.INFO,
        "visual trigger: %d word(s) raised, %d mark(s) missing",
        summary.get("words", 0),
        summary.get("missing", 0),
    )
    if not path.exists():
        return
    card = json.loads(path.read_text(encoding="utf-8"))
    card["visual_trigger"] = summary
    replace_atomically(path, json.dumps(card, indent=2, ensure_ascii=False) + "\n")


# How many faults session.json lists; ``n_faults`` is how many there were.
MAX_LISTED_FAULTS = 50


def record_item_codes(
    path: Path,
    codes: dict[str, int],
    *,
    faults: Sequence[str] = (),
    table: str | None = None,
) -> None:
    """Complete session.json's ``presentations`` once the table is written.

    ``codes`` are the item codes the session's onset events carried: for a
    task that declared no item set they become ``presentations.codes``; a
    declared mapping is never added to or changed.

    ``faults`` is what the session found wrong with the rows
    (data/presentations.py PresentationCheck). ``presentations.valid`` says
    whether there was nothing; with faults the card lists them
    (``faults``, at most ``MAX_LISTED_FAULTS``, and ``n_faults``) and
    ``files`` names the table as ``presentations_flagged`` (``table``, the
    file's name) instead of ``presentations``. Nothing is written when the
    card is absent or has no ``presentations``.
    """
    if not path.exists():
        return
    card = json.loads(path.read_text(encoding="utf-8"))
    record = card.get("presentations")
    if not isinstance(record, dict):
        return
    known = dict(record.get("codes") or {})
    if not record.get("declared"):
        added = {item: code for item, code in codes.items() if item not in known}
        record["codes"] = dict(sorted({**known, **added}.items()))
    record["valid"] = not faults
    files = card.setdefault("files", {})
    if faults:
        record["n_faults"] = len(faults)
        record["faults"] = [str(fault) for fault in faults[:MAX_LISTED_FAULTS]]
        files.pop("presentations", None)
        if table is not None:
            files["presentations_flagged"] = table
    else:
        record.pop("n_faults", None)
        record.pop("faults", None)
        files.pop("presentations_flagged", None)
        if table is not None:
            files["presentations"] = table
    replace_atomically(path, json.dumps(card, indent=2, ensure_ascii=False) + "\n")


def record_tracker_settings(path: Path, record: dict[str, Any]) -> None:
    """Set session.json's ``eyetracker``: what the rig asked of the eye
    tracker and what the device reports (devices/eyetracker/settings.py).

    Written before trial 1, once the card exists, and again at teardown with
    the device's second read. Added without a schema bump: a new key, which
    a reader of schema 1 ignores. A card without it is a run with no eye
    tracker, or one recorded before the key existed.
    """
    card = json.loads(path.read_text(encoding="utf-8"))
    card["eyetracker"] = record
    replace_atomically(path, json.dumps(card, indent=2, ensure_ascii=False) + "\n")


# How a run stands, in session.json's ``status``. "running" from before trial
# 1 until teardown, so a card still saying it belongs to a session that is in
# progress or died without a teardown; "recovered" is such a run after its
# tables were rebuilt from the journal (session/recover.py).
RUN_STATUSES = ("running", "complete", "stopped", "cancelled", "failed", "recovered")

# Who a stop came from, when the launcher knows: the dashboard sets this for
# the runs it starts, since its Stop run reaches the process as the same
# interrupt a Ctrl+C at the keyboard does. Read by the console's last line
# (cli/main.py) and by session.json's ``status_reason`` (session/runner.py).
STOPPED_BY_ENV = "ALHAZEN_STOPPED_BY"


def record_run_status(path: Path, status: str, **fields: Any) -> None:
    """Set session.json's ``status`` (one of RUN_STATUSES) and any fields
    that go with it (``started``, ``ended``, ``status_reason``, ``journal``),
    replacing the file atomically.

    Added without a schema bump: new keys, which a reader of schema 1
    ignores. A card without ``status`` was written before there was one.
    """
    if status not in RUN_STATUSES:
        raise ValueError(f"unknown run status {status!r}")
    card = json.loads(path.read_text(encoding="utf-8"))
    card["status"] = status
    card.update(fields)
    replace_atomically(path, json.dumps(card, indent=2, ensure_ascii=False) + "\n")


def utc_now() -> str:
    """The moment, in UTC, as session.json writes one."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def session_card(
    cfg: SessionConfig,
    paths: SessionPaths,
    identity: RunIdentity,
    provenance: dict[str, str],
) -> dict[str, Any]:
    """session.json's contents: the run's identity card.

    ``provenance`` is the snapshot's own (`build_provenance`), so the git
    trees and the creation time here are the snapshot's, read once.

    Paths under ``files`` are relative to the run folder, with forward
    slashes on every platform, so the card still reads right after the
    folder is moved or copied to another machine. ``rig.file`` and
    ``params_file`` are where the originals were, absolute, on the machine
    that ran the session; the copies are what outlive them. The rig's
    ``name`` and ``source`` are what the session's ``sources`` records about
    a rig chosen by name (``rig_name``, ``rig_source``), and null for a rig
    given as a path.
    """
    experiment = identity.experiment
    info = cfg.info
    sources = cfg.sources
    subject_kind = subject_kind_of(cfg.task_params)

    def relative(path: Path) -> str:
        return path.relative_to(paths.run_dir).as_posix()

    card: dict[str, Any] = {
        "schema_version": SESSION_JSON_SCHEMA_VERSION,
        "experiment": {
            "name": experiment.name,
            "version": experiment.version,
            "version_source": experiment.version_source,
            # `git describe --always --dirty` of the experiment's tree, the
            # snapshot's `experiment_git_sha` (config/snapshot.py).
            "git": provenance.get("experiment_git_sha"),
        },
        "task": info.task_name,
        "mode": identity.mode,
        # The training-ladder stage this session ran ({ladder, stage, success,
        # reward, criterion, ...}; alhazen.training.ladder), or null for a
        # session that is not a training stage. Added in 2.13.0 without a
        # schema bump, like ``command``: a new key, which a reader of schema 1
        # ignores.
        "training": identity.training,
        # The devices this session stood in for and who supplied gaze
        # ({devices: ["tracker", ...], gaze: "autopilot" | "mouse" | null}),
        # or null when no device was a stand-in: what the launch chose
        # together with every stand-in the rig file named or the caller
        # handed in (``devices`` below). Anything here means the run is a
        # rehearsal, whatever ``mode`` says. Added in 2.15.0
        # without a schema bump, like ``command``: a new key, which a reader
        # of schema 1 ignores.
        "simulated": identity.simulated,
        # What each device was: {backend, role, source, implementation} per
        # device, ``role`` one of "real", "stand-in", "absent" or "unused"
        # (alhazen.devices.stand_ins; docs/rigs.md §5). ``simulated`` above
        # names every device whose role is "stand-in", whether the launch
        # chose it or the rig file named it. A new key without a schema bump,
        # like ``command``; null in a run recorded before it existed.
        "devices": identity.devices,
        # Initials are recorded here and in the registry, never in a path.
        # Age (years, a number) and sex (a SUBJECT_SEXES code) beside them,
        # null when not recorded; added after 2.11.0 without a schema bump,
        # like ``experimenter``: new keys, which a reader of schema 1
        # ignores. A card without them was written before.
        "subject": {
            "id": info.subject,
            "initials": info.initials,
            **(identity.demographics or SubjectDemographics()).as_json(),
        },
        # Who ran it ({id, name}), or null: not recorded. Added after
        # 2.10.0 without a schema bump, like ``command``: a new key, which a reader
        # of schema 1 ignores; a card without it was written before.
        "experimenter": (
            identity.experimenter.as_json() if identity.experimenter is not None else None
        ),
        # Who the subject is, as the params declare it (task/subject_kind.py):
        # "human", "monkey", or null for params that do not say. With
        # ``reward``: whether the reward line was open this run, the line,
        # and what paid on it. Added in 2.12.0 without a schema bump, like
        # ``command``: new keys, which a reader of schema 1 ignores.
        "subject_kind": subject_kind.value if subject_kind is not None else None,
        "reward": reward_record(
            cfg,
            subject_kind,
            identity.rig_file.path if identity.rig_file is not None else None,
        ),
        "session": info.session,
        "run": info.run,
        "seed": info.seed,
        # The date the run's file names carry (YYYYMMDD), and the moment the
        # record was made, in UTC.
        "date": paths.base.rsplit("_", 1)[-1],
        "created": provenance.get("created"),
        "rig": {
            "name": sources.get("rig_name"),
            "source": sources.get("rig_source"),
            "file": str(identity.rig_file.path) if identity.rig_file is not None else None,
            # For a session the experiment workspace launched on its machine
            # rig: {kind: "machine", machine, file, sha256, changes, events,
            # workspace_run} — the machine's rig it started from, each
            # setting this session changed ({path, machine, session}), and
            # its event lines and where they came from. Null for any other
            # session. Added after 3.4.1 without a schema bump: a new key,
            # which a reader of schema 1 ignores.
            "origin": identity.rig_origin,
        },
        "params_file": (
            str(identity.params_file.path) if identity.params_file is not None else None
        ),
        # A list, as the process received it: no shell's quoting rules to
        # guess at, and the same on every platform. Null for a session built
        # in code. Added in 2.1.0 without a schema bump: it is a new key,
        # and a reader of schema 1 ignores keys it does not know.
        "command": list(identity.command) if identity.command is not None else None,
        "alhazen": {
            "version": provenance.get("alhazen_version"),
            "git_describe": provenance.get("alhazen_git_describe"),
        },
        "files": {
            "snapshot": relative(paths.snapshot_path),
            "manifest": relative(paths.manifest_path),
            # rig.yaml is the complete rig; rig_source, the file as written
            # (added after 2.16 without a schema bump: a new key, which a
            # reader of schema 1 ignores).
            "rig": relative(paths.rig_copy_path) if identity.rig_file is not None else None,
            "rig_source": (
                relative(paths.rig_source_path) if identity.rig_file is not None else None
            ),
            "rig_merged": (
                relative(paths.rig_merged_path) if identity.rig_merged is not None else None
            ),
            "params": (
                relative(paths.params_copy_path) if identity.params_file is not None else None
            ),
            "trials": relative(paths.trials_path),
            "events": relative(paths.events_path),
            "frames": relative(paths.frames_path),
            "log": relative(paths.log_path),
        },
    }
    if identity.presentations is not None:
        # Only for a task that declares presentation events, so every other
        # session's card is what it was. ``codes`` is the item-to-code
        # mapping (data.presentations.assign_item_codes), completed at
        # teardown with any item the events carried (record_item_codes).
        # New keys without a schema bump: a reader of schema 1 ignores them.
        card["presentations"] = dict(identity.presentations)
        card["files"]["presentations"] = relative(paths.presentations_path)
    return card


def write_run_identity(
    cfg: SessionConfig,
    paths: SessionPaths,
    identity: RunIdentity,
    experiment_dir: Path | None = None,
    *,
    min_item_distance: int = 0,
    item_order_fallback: bool = False,
) -> None:
    """Write rig.yaml, rig-source.yaml, rig-merged.yaml, params.yaml,
    session.json and config_snapshot.yaml — all of those the session has, or
    none.

    The snapshot goes last, so its presence — what the runner and `load_run`
    take to mean "this folder is a run" — implies the other three. A failure
    part-way (a full disk, a folder the antivirus holds) removes what this
    call already wrote and re-raises; a file that cannot be removed either is
    logged with its traceback, so the original error is still the one that
    propagates. ``experiment_dir`` is where the experiment's code lives, for
    its git tree (`build_provenance`).
    """
    written: list[Path] = []

    def ours(path: Path) -> Path:
        # Noted before the write, so a write that fails part-way — leaving a
        # partial file — is cleaned up too. Only a path that did not exist
        # yet: whatever was already there is not this call's to delete.
        if not path.exists():
            written.append(path)
        return path

    try:
        # rig.yaml is the complete rig; the file as written goes beside it.
        # RunIdentity guarantees the two are given together.
        if identity.rig_complete is not None:
            ours(paths.rig_copy_path).write_bytes(identity.rig_complete)
        if identity.rig_file is not None:
            ours(paths.rig_source_path).write_bytes(identity.rig_file.content)
        if identity.rig_merged is not None:
            ours(paths.rig_merged_path).write_bytes(identity.rig_merged)
        if identity.params_file is not None:
            ours(paths.params_copy_path).write_bytes(identity.params_file.content)
        # One reading of the provenance for both files, so session.json and
        # the snapshot cannot disagree about a timestamp or a git tree.
        provenance = build_provenance(experiment_dir, identity.experiment)
        card = session_card(cfg, paths, identity, provenance)
        if min_item_distance > 0:
            card["min_item_distance"] = min_item_distance
            card["item_order_fallback"] = item_order_fallback
        # The interpreter's installed packages, and what else of the software
        # a reader needs to rebuild it (data/environment.py). New keys and a
        # new file, without a schema bump: a reader of schema 1 ignores both.
        # An inventory that cannot be taken is recorded as such, not raised.
        lock, lock_not_read = try_packages_lock()
        # The recording site ({rf_center_dva, rf_size_dva, area, note,
        # source}), only for a session that was given one: a card without
        # the key is a session without a site, written as it was before the
        # key existed.
        if identity.site is not None:
            card["site"] = identity.site.as_json()
        card["environment"] = environment_record(lock, experiment_dir, not_read=lock_not_read)
        if lock is not None:
            ours(paths.packages_lock_path).write_bytes(lock)
            card["files"]["packages"] = paths.packages_lock_path.name
        ours(paths.session_json_path).write_text(
            json.dumps(card, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        write_snapshot(
            cfg,
            ours(paths.snapshot_path),
            provenance=provenance,
            command=identity.command,
            site=identity.site.as_json() if identity.site is not None else None,
        )
    except BaseException:
        # BaseException: a Ctrl-C landing here must not leave half a record
        # behind either. Removed newest first; the error is re-raised below.
        for path in reversed(written):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                log.exception("could not remove %s after the run's record failed to write", path)
        raise
