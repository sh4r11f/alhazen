"""Recovering a run whose session never reached its teardown.

A session that dies without a teardown (a power cut, a killed process, a
crash inside a driver) leaves its run folder with a journal
(``alhazen.data.journal``) and no trials.csv, events.csv or frames.csv, and
a session.json that still says ``running``. ``recover_run`` rebuilds the
three tables from the journal, exactly as teardown would have written them
from the same records, totals the reward events into session.json's
``reward.delivered``, marks the run ``recovered`` and writes its manifest.
A run whose task declared presentation events gets its presentations.csv
back too, from the rows the session journalled trial by trial, and — real
data only — is recorded in the subject's exposure ledger (data/exposure.py).

    from alhazen.session.recover import recover_run
    recover_run("data/.../ses-01/run-01")

or ``alhazen recover --run <run directory>``.

A recovered run is not a complete one: it holds every trial that ended
before the crash and the reward events up to it, and nothing of the trial in
progress except its reward events. The tracker's recording, the live
monitor's saved state and the scheduler's summary are written at teardown
and are not recovered. Do not recover a run whose session is still running.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from alhazen.data.atomic import replace_atomically
from alhazen.data.exposure import ExposureError, ExposureRefused, record_run_exposure
from alhazen.data.journal import (
    JOURNAL_SUFFIX,
    events_csv_text,
    find_journal,
    frames_csv_text,
    read_journal,
    trials_csv_text,
)
from alhazen.data.manifest import write_manifest
from alhazen.data.presentations import (
    PRESENTATIONS_SUFFIX,
    PresentationEvents,
    check_presentation_events,
    check_presentation_rows,
    flagged_path,
    presentations_csv_text,
    same_fault,
)
from alhazen.errors import DataError
from alhazen.live_monitor.juice import juice_totals
from alhazen.session.identity import record_item_codes, record_run_status, utc_now

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class RecoveredRun:
    """What ``recover_run`` rebuilt."""

    run_dir: Path
    n_trials: int
    n_events: int
    n_frames: int
    # session.json's ``reward.delivered``, or None for a run with no reward line.
    reward: dict[str, Any] | None
    # Journal lines that could not be read (a last line cut short by the crash).
    problems: list[str]
    # Rows of the rebuilt presentation table; None for a run whose task
    # declared no presentation events.
    n_presentations: int | None = None
    # What became of the run in the subject's exposure ledger: "recorded",
    # "already recorded", or why it was not; None when there was no table.
    exposure: str | None = None
    # What is wrong with the rebuilt presentation table; not empty for a
    # flagged run, whose table is *_presentations_flagged.csv.
    presentation_faults: list[str] = field(default_factory=list)


def recover_run(run_dir: Path | str, *, force: bool = False) -> RecoveredRun:
    """Rebuild a crashed run's tables and reward totals from its journal.

    Refuses a run whose session.json does not say ``running`` (it ended on
    its own, or was recovered already) unless ``force`` is given, and always
    refuses one whose journal failed part-way (``journal_error``) while its
    trials table exists: its teardown's tables are the complete record. The journal itself is never
    changed.
    """
    run_dir = Path(run_dir)
    journal_path = find_journal(run_dir)
    if journal_path is None:
        raise DataError(f"{run_dir} holds no *{JOURNAL_SUFFIX}: there is nothing to recover from")
    card_path = run_dir / "session.json"
    if not card_path.exists():
        raise DataError(f"{run_dir} has no session.json: it is not a run directory")
    card = json.loads(card_path.read_text(encoding="utf-8"))
    status = card.get("status")
    if status != "running" and not force:
        raise DataError(
            f"{run_dir} is {status!r}, not 'running': its session ended on its own or it was "
            f"recovered already. Pass force=True (--force) to rebuild its tables anyway."
        )
    base = journal_path.name[: -len(JOURNAL_SUFFIX)]
    if card.get("journal_error") and (run_dir / f"{base}_trials.csv").exists():
        # Only a teardown writes this, and it wrote the tables from memory.
        # Without its trials table the journal is all there is, and is used.
        raise DataError(
            f"{run_dir}: this run's journal stopped being written during the session "
            f"({card['journal_error']}), so it holds less than the tables its teardown wrote. "
            f"Nothing was rebuilt."
        )
    try:
        contents = read_journal(journal_path)
    except ValueError as error:
        raise DataError(str(error)) from error

    replace_atomically(run_dir / f"{base}_trials.csv", trials_csv_text(contents.trials), newline="")
    replace_atomically(run_dir / f"{base}_events.csv", events_csv_text(contents.events), newline="")
    replace_atomically(run_dir / f"{base}_frames.csv", frames_csv_text(contents.frames), newline="")
    # Only for a run whose task declared presentation events: the rows are
    # the ones the session tabled trial by trial, written as teardown would.
    tabled = isinstance(card.get("presentations"), dict) or bool(contents.presentations)
    faults: list[str] = []
    table_path = run_dir / f"{base}{PRESENTATIONS_SUFFIX}"
    if tabled:
        # What the session found wrong as it ran, and the rows held again
        # to the session's mapping: a table with a fault is written under
        # the flagged name, as its teardown would have, and is not counted.
        declared = card.get("presentations") if isinstance(card.get("presentations"), dict) else {}
        mapping = declared.get("codes") if declared.get("declared") else None
        faults = list(contents.presentation_faults)
        said = {same_fault(fault) for fault in faults}
        # The rows, and the events they were made from: an offset that is
        # nobody's makes no row, and a session can die before it journals
        # what it found.
        found = check_presentation_rows(contents.presentations, mapping)
        if declared.get("onset") and declared.get("offset"):
            found += check_presentation_events(
                contents.events,
                PresentationEvents(onset=declared["onset"], offset=declared["offset"]),
                mapping,
            )
        for fault in found:
            if same_fault(fault) not in said:
                said.add(same_fault(fault))
                faults.append(fault)
        if faults:
            table_path, other = flagged_path(table_path), table_path
        else:
            other = flagged_path(table_path)
        other.unlink(missing_ok=True)
        replace_atomically(table_path, presentations_csv_text(contents.presentations), newline="")

    reward: dict[str, Any] | None = None
    fields: dict[str, Any] = {
        "recovered": utc_now(),
        "status_reason": (
            f"the session ended without a teardown; rebuilt from {journal_path.name}: "
            f"{len(contents.trials)} trial rows, {len(contents.events)} events, "
            f"{len(contents.frames)} frame intervals"
        ),
    }
    if status not in (None, "running"):
        fields["status_before_recovery"] = status
    if contents.problems:
        fields["recovery_problems"] = contents.problems
    if contents.header.get("reward"):
        ul = {int(k): float(v) for k, v in (contents.header.get("ul_per_pulse") or {}).items()}
        reward = juice_totals(contents.events, ul)
        card.setdefault("reward", {})["delivered"] = reward
        fields["reward"] = card["reward"]
    record_run_status(card_path, "recovered", **fields)
    if tabled:
        codes: dict[str, int] = {}
        for row in contents.presentations:
            if row.get("item") and isinstance(row.get("code"), int):
                codes.setdefault(str(row["item"]), row["code"])
        record_item_codes(card_path, codes, faults=faults, table=table_path.name)
        for fault in faults:
            log.error("presentation table: %s", fault)
    experiment = card.get("experiment")
    write_manifest(
        run_dir,
        run_dir / "manifest.yaml",
        experiment_version=experiment.get("version") if isinstance(experiment, dict) else None,
    )
    exposure: str | None = None
    if tabled:
        # Real data goes into the subject's exposure ledger now, as its
        # teardown would have put it; recording is idempotent per session.
        try:
            done = record_run_exposure(run_dir)
            exposure = "recorded" if done.recorded else "already recorded"
        except ExposureRefused as refused:
            exposure = f"not recorded: {refused}"
        except (ExposureError, OSError, sqlite3.Error) as error:
            exposure = f"NOT RECORDED, and it should have been: {error}"
            log.warning("exposure ledger: %s", exposure)
    for problem in contents.problems:
        log.warning("%s", problem)
    log.info(
        "recovered %s: %d trial rows, %d events, %d frame intervals",
        run_dir,
        len(contents.trials),
        len(contents.events),
        len(contents.frames),
    )
    return RecoveredRun(
        run_dir=run_dir,
        n_trials=len(contents.trials),
        n_events=len(contents.events),
        n_frames=len(contents.frames),
        reward=reward,
        problems=contents.problems,
        n_presentations=len(contents.presentations) if tabled else None,
        presentation_faults=faults,
        exposure=exposure,
    )
