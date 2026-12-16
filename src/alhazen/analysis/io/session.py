"""Reading an alhazen run directory back into memory.

A run is five files and a manifest. This turns them into one object, and —
before handing anything over — verifies the manifest. A run whose files do not
match their recorded hashes is not a run to analyse quietly: something either
truncated a file or edited it, and which of those it was matters.

The three tables come back as pandas DataFrames with real dtypes, not as lists
of string dicts. That is not a convenience: a `csv.DictReader` row hands back
``row["success"] == "False"``, and ``"False"`` is truthy, so every consumer had
to remember to compare strings and any that forgot was quietly wrong in the
direction that looks correct.

The config snapshot is included deliberately. It is where every later step
gets the sync-line map, the screen geometry and the seed, rather than from a
notebook's own idea of what the rig was doing that day.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd
import yaml

from alhazen.data.manifest import verify_manifest
from alhazen.data.presentations import FLAGGED_SUFFIX, PRESENTATIONS_SUFFIX
from alhazen.errors import DataError

log = logging.getLogger(__name__)


@dataclass
class RunData:
    """One run: its tables, its config, and how its manifest checked out."""

    run_dir: Path
    base: str
    trials: pd.DataFrame
    events: pd.DataFrame
    frames: pd.DataFrame
    snapshot: dict[str, Any]
    manifest_problems: list[str] = field(default_factory=list)
    # One row per stimulus item that reached the screen
    # (``<base>_presentations.csv``, docs/data.md); an empty frame for a run
    # whose task declared no presentation events. Joins to ``trials`` on
    # ``trial_index`` and ``attempt`` (``presentations_with_trials``).
    presentations: pd.DataFrame = field(default_factory=pd.DataFrame)
    # True for a flagged run: its rows contradicted the session's item
    # identity, the file is ``<base>_presentations_flagged.csv`` and
    # ``presentations`` is empty. ``load_presentations(run_dir,
    # flagged=True)`` reads the rows, for whoever is finding out why.
    presentations_flagged: bool = False

    def presentations_with_trials(self, how: str = "left") -> pd.DataFrame:
        """Each presentation beside its trial's row, joined on
        ``trial_index`` and ``attempt``.

        ``how="left"`` (the default) keeps every presentation: one whose
        trial left no trials row (a paused trial) has that trial's columns
        empty. A trials column the presentation table also has is suffixed
        ``_trial``.
        """
        return join_presentations(self.presentations, self.trials, how=how)

    # -- the bits every later step asks for ----------------------------

    @property
    def config(self) -> dict[str, Any]:
        """The merged session config, as it ran."""
        return dict(self.snapshot.get("config", {}))

    @property
    def sync_event_lines(self) -> dict[str, str]:
        """Which event was wired to which physical line, from THIS run's own
        snapshot — never from a caller's idea of the rig."""
        devices = self.config.get("rig", {}).get("devices") or {}
        sync = devices.get("sync") or {}
        return dict(sync.get("event_lines") or {})

    @property
    def _sync(self) -> dict[str, Any]:
        devices = self.config.get("rig", {}).get("devices") or {}
        return dict(devices.get("sync") or {})

    @property
    def visual_trigger_event_bits(self) -> dict[str, int]:
        """Event → DOUT bit of the latched word (``sync.visual_trigger``);
        empty for a run without one, which is every run before it existed."""
        trigger = self._sync.get("visual_trigger") or {}
        return {str(k): int(v) for k, v in (trigger.get("event_bits") or {}).items()}

    @property
    def sync_recorded_bits(self) -> dict[str, int]:
        """Event → the recording's digital-word bit its output is wired to
        (``sync.recorded_bits``); empty when the rig file did not say."""
        return {str(k): int(v) for k, v in (self._sync.get("recorded_bits") or {}).items()}

    @property
    def photodiode_events(self) -> list[str]:
        display = self.config.get("rig", {}).get("display") or {}
        photodiode = display.get("photodiode") or {}
        return list(photodiode.get("events") or [])

    def event_times(self, name: str) -> list[float]:
        """Session-clock times of every event with this name, in order."""
        if self.events.empty or "event" not in self.events:
            return []
        matching = self.events.loc[self.events["event"] == name, "t"]
        return [float(t) for t in matching]

    def outcome_counts(self) -> dict[str, int]:
        if self.trials.empty or "outcome" not in self.trials:
            return {}
        return {str(name): int(n) for name, n in self.trials["outcome"].value_counts().items()}


def load_run(run_dir: Path | str, verify: bool = True) -> RunData:
    """Read a run directory.

    ``verify=False`` exists for the one legitimate case — inspecting a run
    that is known to be damaged — and says so at the call site. The default
    checks, and records what it found on the returned object rather than
    raising, so a caller can report the damage alongside everything else it
    was going to say.
    """
    run_dir = Path(run_dir)
    if not run_dir.is_dir():
        raise DataError(f"not a run directory: {run_dir}")

    trials_files = sorted(run_dir.glob("*_trials.csv"))
    if not trials_files and any(run_dir.glob("*_journal.jsonl")):
        # A session that died without a teardown: its records are in the
        # journal. Rebuilding them writes into the run, so it is asked for
        # rather than done by a reader.
        raise DataError(
            f"{run_dir} holds a journal and no *_trials.csv — its session ended without a "
            f"teardown (a crash, a kill, a power cut). Rebuild its tables first: "
            f"`alhazen recover --run {run_dir}` (alhazen.session.recover.recover_run)"
        )
    if not trials_files:
        raise DataError(
            f"{run_dir} holds no *_trials.csv — it is not an alhazen run directory "
            f"(or the session never got as far as writing one)"
        )
    base = trials_files[0].name[: -len("_trials.csv")]

    snapshot_path = run_dir / "config_snapshot.yaml"
    if not snapshot_path.exists():
        # Every later step reads the rig's configuration from here; without
        # it, an analysis would have to be told what the session did, which
        # is exactly the failure mode this layer exists to prevent.
        raise DataError(
            f"{run_dir} has no config_snapshot.yaml — analysis reads a session's own "
            f"configuration, and there is none here to read"
        )

    problems: list[str] = []
    if verify:
        manifest_path = run_dir / "manifest.yaml"
        if manifest_path.exists():
            problems = verify_manifest(run_dir, manifest_path)
            if problems:
                log.error("manifest check failed for %s: %s", run_dir, problems)
        else:
            problems = ["manifest.yaml is missing"]

    return RunData(
        run_dir=run_dir,
        base=base,
        trials=_read_csv(run_dir / f"{base}_trials.csv"),
        events=_read_csv(run_dir / f"{base}_events.csv"),
        frames=_read_csv(run_dir / f"{base}_frames.csv"),
        presentations=load_presentations(run_dir),
        presentations_flagged=any(run_dir.glob(f"*{FLAGGED_SUFFIX}"))
        and not any(run_dir.glob(f"*{PRESENTATIONS_SUFFIX}")),
        snapshot=yaml.safe_load(snapshot_path.read_text(encoding="utf-8")) or {},
        manifest_problems=problems,
    )


PRESENTATION_KEYS = ("trial_index", "attempt")


def load_presentations(run_dir: Path | str, *, flagged: bool = False) -> pd.DataFrame:
    """A run's presentation table as a DataFrame, typed for joining.

    Empty (no columns) for a run with no ``*_presentations.csv``: its task
    declared no presentation events, which is every run before the table
    existed. ``trial_index`` and ``attempt`` are integers (nullable: a trial
    that crashed before its attempt was known has none), ``item`` and
    ``role`` text, ``trial_completed`` boolean; an empty cell is NA.

    A flagged run (``*_presentations_flagged.csv``: rows that contradicted
    the session's item identity, listed in session.json's
    ``presentations.faults``) also reads as empty, with a warning.
    ``flagged=True`` reads the flagged rows instead, as they were acquired.
    """
    found = sorted(Path(run_dir).glob(f"*{FLAGGED_SUFFIX if flagged else PRESENTATIONS_SUFFIX}"))
    if not found:
        if not flagged and any(Path(run_dir).glob(f"*{FLAGGED_SUFFIX}")):
            log.warning(
                "%s: the presentation table is flagged and was not read: its rows contradict "
                "the session's item identity (session.json presentations.faults)",
                run_dir,
            )
        return pd.DataFrame()
    table = pd.read_csv(
        found[0], dtype={"item": "string", "role": "string", "trial_outcome": "string"}
    )
    for name in (*PRESENTATION_KEYS, "presentation", "code", "onset_frame", "offset_frame"):
        if name in table:
            table[name] = table[name].astype("Int64")
    for name in ("n_frames", "n_dropped", "gaze_n_missing", "lag_presentations"):
        if name in table:
            table[name] = table[name].astype("Int64")
    for name in ("n_before_session", "n_in_session"):
        if name in table:
            table[name] = table[name].astype("Int64")
    if "trial_completed" in table:
        table["trial_completed"] = table["trial_completed"].astype("boolean")
    return table


def join_presentations(
    presentations: pd.DataFrame, trials: pd.DataFrame, how: Any = "left"
) -> pd.DataFrame:
    """``presentations`` merged with ``trials`` on ``trial_index`` and
    ``attempt`` (see ``RunData.presentations_with_trials``)."""
    if presentations.empty or trials.empty or not set(PRESENTATION_KEYS) <= set(trials):
        return presentations.copy()
    right = trials.copy()
    for name in PRESENTATION_KEYS:
        right[name] = right[name].astype("Int64")
    return presentations.merge(
        right,
        on=list(PRESENTATION_KEYS),
        how=how,
        suffixes=("", "_trial"),
        validate="many_to_one",
    )


def _read_csv(path: Path) -> pd.DataFrame:
    """One table, typed, or an empty frame when the session never wrote it.

    A missing table is normal for a session that ended early, and the recorder
    writes a blank trials table when no attempt produced a row. Both read as
    empty frames; a caller that needs rows checks for itself.

    Dtypes come from pandas' own inference, which is what makes the numeric
    columns numeric and the True/False columns boolean. An empty cell becomes
    NaN rather than ``""`` — "this trial recorded no reaction time" and "this
    trial's reaction time was the empty string" are not the same claim.
    """
    if not path.exists():
        log.warning("%s is missing; treating it as empty", path.name)
        return pd.DataFrame()
    try:
        return pd.read_csv(path)
    except pd.errors.EmptyDataError:
        return pd.DataFrame()


def event_payloads(events: pd.DataFrame, name: str) -> list[dict[str, Any]]:
    """Decoded payloads of the named events.

    The recorder writes payloads as JSON so they survive a round trip; this
    is the other half of that, kept here rather than left to each caller
    guessing the encoding.
    """
    if events.empty or "event" not in events:
        return []
    payloads = []
    selected = events.loc[events["event"] == name]
    raw_payloads = selected.get("payload_json", pd.Series(None, index=selected.index))
    times = selected.get("t", pd.Series(None, index=selected.index))
    for raw, t in zip(raw_payloads, times, strict=True):
        if raw is None or (isinstance(raw, float) and pd.isna(raw)):
            raw = "{}"
        try:
            payloads.append(json.loads(str(raw)))
        except json.JSONDecodeError as error:
            raise DataError(
                f"event {name!r} at t={t} has an unreadable payload: {error}"
            ) from error
    return payloads
