"""DataRecorder: accumulates trials and events in memory, writes at teardown.

While the session runs, the same records also go to the run's journal
(``alhazen.data.journal``) at the end of every trial, and reward events as
they happen, so a process that dies without a teardown loses at most the
trial in progress. The CSVs written at teardown are still built from memory.

Two tables, two truths:

- ``trials.csv`` — one row per trial *attempt* that produced a record.
  ``trial_index`` counts every attempt and never resets, so values are not
  guaranteed consecutive (paused/quit attempts consume an index but write no
  row).
- ``events.csv`` — one row per bus event, written even for attempts that
  never got a trials row. The two tables therefore do not join one-to-one on
  ``trial_index``, and that is documented behavior, not a bug.

Column ordering in trials.csv is deterministic: identity columns first,
everything else alphabetically, ``t_*`` timestamps last; a column appears
only if some row actually populated it.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from alhazen.core.events import Event
from alhazen.core.trial import InputFrame
from alhazen.data.atomic import replace_atomically
from alhazen.data.journal import _LEADING as _LEADING
from alhazen.data.journal import RunJournal, events_csv_text, trials_csv_text
from alhazen.data.journal import ordered_trial_columns as ordered_trial_columns
from alhazen.data.presentations import PresentationTable, flagged_path, presentations_csv_text

log = logging.getLogger(__name__)

# Written to the journal as they are recorded rather than at the trial's end:
# what reached the valve is the one record a crash must never take. The fault
# latch's two events with them: that rewards were stopped, and that the
# operator reset them.
_REWARD_EVENTS = frozenset(
    {
        "REWARD",
        "REWARD_DELIVERED",
        "REWARD_FAILED",
        "REWARD_CANCELLED",
        "REWARD_FAULT_LATCHED",
        "REWARD_FAULT_RESET",
    }
)


class GazeInputLog:
    """Each frame's gaze input, held until the journal takes it.

    The engine's per-frame input hook: one record a frame, in
    ``alhazen.data.journal.GAZE_COLUMNS`` order — the trial and frame, the
    time of the flip that showed the frame this input was read for
    (``t_flip``), the sample's own time (``t_sample``, ``InputFrame.gaze_t``:
    None with no sample, and the same value on a frame that brought no new
    one), whether there was a sample (``valid``), the position the phases
    were handed (centered px, y up, drift correction applied) and the drift
    correction in force (px, what was added to the tracker's position), then
    what ``t_sample`` is the time of (``time_base``,
    ``InputFrame.gaze_time_base``) and when the tracker backend read the
    sample (``t_read``), each None where the backend does not say.

    The input is read at the start of the frame and the flip comes after
    it; when the frame loop asked for it is not recorded. Held in memory for
    one trial: ``take`` hands the records to the journal between trials, so
    noting a frame is one append and nothing is written while frames are
    being drawn.
    """

    def __init__(self, correction: Any = None) -> None:
        # The session's GazeCorrection (devices/eyetracker/procedures.py),
        # read on every frame; None on a session that corrects nothing.
        self._correction = correction
        self._pending: list[tuple[Any, ...]] = []

    def note(self, trial_index: int, frame_index: int, t: float, inputs: InputFrame) -> None:
        dx, dy = self._correction.offset if self._correction is not None else (0.0, 0.0)
        x, y = inputs.gaze if inputs.gaze is not None else (None, None)
        self._pending.append(
            (
                trial_index,
                frame_index,
                t,
                inputs.gaze_t,
                inputs.gaze is not None,
                x,
                y,
                dx,
                dy,
                inputs.gaze_time_base if inputs.gaze is not None else None,
                inputs.gaze_read_t if inputs.gaze is not None else None,
            )
        )

    def take(self) -> list[tuple[Any, ...]]:
        """The records since the last call, which the log then forgets."""
        taken, self._pending = self._pending, []
        return taken


class DataRecorder:
    def __init__(
        self,
        trials_path: Path,
        events_path: Path,
        *,
        presentations: PresentationTable | None = None,
        presentations_path: Path | None = None,
        tracked: bool = False,
    ) -> None:
        self._trials_path = trials_path
        self._events_path = events_path
        # The presentation table, for a task that declares presentation
        # events (data/presentations.py); None, and nothing below runs, for
        # every other task.
        self._presentations = presentations
        self._presentations_path = presentations_path
        # Whether the session reads an eye tracker: without one the table's
        # gaze columns are empty rather than "every sample missing".
        self._has_gaze = tracked
        # trial_index -> attempt of the trials served and not yet tabled.
        self._served: dict[Any, Any] = {}
        self._tabled_events = 0
        self._journalled_presentations = 0
        # How many of the table's faults the journal holds.
        self._journalled_faults = 0
        self._trials: list[dict[str, Any]] = []
        self._events: list[dict[str, Any]] = []
        self._journal: RunJournal | None = None
        # How much of each list the journal already holds, and the reward
        # events it was given ahead of their turn.
        self._journalled_trials = 0
        self._journalled_events = 0
        self._journalled_frames = 0
        self._journalled_gaze = 0
        self._journalled_early: set[int] = set()

    @property
    def trials(self) -> list[dict[str, Any]]:
        return list(self._trials)

    @property
    def events(self) -> list[dict[str, Any]]:
        return list(self._events)

    def events_since(self, offset: int) -> list[dict[str, Any]]:
        """Copy only the events appended since a consumer's last update."""
        return self._events[offset:]

    def add_trial(self, record: dict[str, Any]) -> None:
        self._trials.append(dict(record))

    def on_event(self, event: Event) -> None:
        """EventBus subscriber. Payload is JSON-encoded so a consumer parses
        it with ``json.loads`` instead of eyeballing a Python repr."""
        row = {
            "trial_index": event.trial_index,
            "event": event.name,
            "t": event.t,
            "payload_json": json.dumps(event.payload, sort_keys=True),
        }
        self._events.append(row)
        if self._journal is not None and event.name in _REWARD_EVENTS:
            index = len(self._events) - 1
            self._journalled_early.add(index)
            self._journal.reward_event(index, row)

    def attach_journal(self, journal: RunJournal) -> None:
        """Start journalling, beginning with whatever was recorded before the
        run folder existed to hold a journal."""
        self._journal = journal
        self.commit()

    def begin_trial(self, trial_index: Any, attempt: Any) -> None:
        """Note a trial about to be served: its presentations are tabled at
        the next ``commit`` whether or not it leaves a trials row (a paused
        trial leaves none, and its items were still on the screen)."""
        if self._presentations is not None:
            self._served[trial_index] = attempt

    @property
    def presentations(self) -> list[dict[str, Any]]:
        """The presentation table's rows so far; empty with no table."""
        return self._presentations.rows if self._presentations is not None else []

    @property
    def presentation_codes(self) -> dict[str, int]:
        """item -> code as the session's onset events carried them."""
        return dict(self._presentations.codes_seen) if self._presentations is not None else {}

    @property
    def presentation_faults(self) -> list[str]:
        """What the session found wrong with the presentation rows so far
        (data/presentations.py); empty with no table."""
        return list(self._presentations.faults) if self._presentations is not None else []

    @property
    def presentations_written_to(self) -> Path | None:
        """Where ``write`` puts the table: its own name, or the flagged name
        for a table with a fault. None with no table."""
        if self._presentations is None or self._presentations_path is None:
            return None
        if self._presentations.flagged:
            return flagged_path(self._presentations_path)
        return self._presentations_path

    def _table_presentations(self, frames: Sequence[Any], gaze: Sequence[Sequence[Any]]) -> None:
        """The rows of every trial served since the last commit."""
        table = self._presentations
        if table is None or not self._served:
            return
        events = self._events[self._tabled_events :]
        self._tabled_events = len(self._events)
        rows = {row.get("trial_index"): row for row in self._trials}
        for trial_index, attempt in self._served.items():
            mine = [e for e in events if e["trial_index"] == trial_index]
            end = next((e for e in mine if e["event"] == "TRIAL_END"), None)
            payload = json.loads(end["payload_json"]) if end is not None else {}
            row = rows.get(trial_index)
            # The row's outcome over TRIAL_END's: frame QA can recycle a
            # trial after the engine emitted its end.
            outcome = row.get("outcome") if row is not None else payload.get("outcome")
            completed = row.get("completed") if row is not None else payload.get("completed")
            fixation = None
            fields = table.spec.fixation_fields
            if row is not None and fields is not None:
                try:
                    fixation = (float(row[fields[0]]), float(row[fields[1]]))
                except (KeyError, TypeError, ValueError):
                    fixation = None
            try:
                table.add_trial(
                    trial_index,
                    attempt=attempt,
                    outcome=str(outcome) if outcome is not None else None,
                    completed=bool(completed) if completed is not None else None,
                    ended=end is not None or row is not None,
                    events=mine,
                    frames=[
                        (r.trial_index, r.t, r.interval_s, r.dropped)
                        for r in frames
                        if r.trial_index == trial_index
                    ],
                    gaze=([r for r in gaze if r[0] == trial_index] if self._has_gaze else None),
                    fixation_dva=fixation,
                )
            except Exception as error:
                # Whatever a payload held, the session goes on and the
                # events are kept; the table is flagged, not trusted.
                log.exception("presentation table: trial %s could not be tabled", trial_index)
                table.fault(
                    f"trial {trial_index} attempt {attempt}: its presentation events could "
                    f"not be tabled ({type(error).__name__}: {error})"
                )
            for fault in table.last_faults:
                # Said once, when it happens, and the session goes on: the
                # events are the acquisition and are kept as they came.
                log.error(
                    "presentation table: %s. The run's table is flagged: it will be written "
                    "as *_presentations_flagged.csv and not counted in the exposure ledger",
                    fault,
                )
        self._served.clear()

    def commit(self, frames: Sequence[Any] = (), *, gaze: Sequence[Sequence[Any]] = ()) -> None:
        """Write what the journal does not hold yet and force it onto the
        disk. Called between trials, never while frames are being drawn.

        ``frames`` are the frame records since the last commit
        (``FrameMonitor.records_since(recorder.journalled_frames)``), and
        ``gaze`` the frames' gaze inputs since then (``GazeInputLog.take()``).
        """
        self._table_presentations(frames, gaze)
        journal = self._journal
        if journal is None:
            return
        start = self._journalled_events
        pending = [
            (index, row)
            for index, row in enumerate(self._events[start:], start=start)
            if index not in self._journalled_early
        ]
        for index, row in pending:
            journal.events(index, [row])
        self._journalled_events = len(self._events)
        self._journalled_early.clear()
        journal.frames(
            self._journalled_frames,
            [(r.trial_index, r.t, r.interval_s, r.dropped) for r in frames],
        )
        self._journalled_frames += len(frames)
        journal.gaze(self._journalled_gaze, gaze)
        self._journalled_gaze += len(gaze)
        tabled = self.presentations
        journal.presentations(
            self._journalled_presentations, tabled[self._journalled_presentations :]
        )
        faults = self.presentation_faults
        journal.presentation_faults(self._journalled_faults, faults[self._journalled_faults :])
        self._journalled_faults = len(faults)
        self._journalled_presentations = len(tabled)
        # The row last: a crash that cuts this batch short then loses the row
        # with it, never a row whose events or frame intervals are missing.
        for index in range(self._journalled_trials, len(self._trials)):
            journal.trial(index, self._trials[index])
        self._journalled_trials = len(self._trials)
        journal.commit()

    @property
    def journalled_frames(self) -> int:
        """How many frame records the journal holds."""
        return self._journalled_frames

    def write(self) -> None:
        """Write both tables. Called from the runner's teardown, which
        guarantees this is attempted even when other teardown steps fail.

        Attempt each table even if the other fails, then raise the first error.
        """
        errors: list[Exception] = []
        writes = [self._write_trials, self._write_events]
        if self._presentations is not None and self._presentations_path is not None:
            writes.append(self._write_presentations)
        for write in writes:
            try:
                write()
            except Exception as error:
                log.exception("could not write recorder table (%s)", write.__name__)
                errors.append(error)
        if errors:
            raise errors[0]

    def _write_presentations(self) -> None:
        target = self.presentations_written_to
        assert self._presentations is not None and target is not None
        replace_atomically(target, presentations_csv_text(self._presentations.rows), newline="")

    def _write_trials(self) -> None:
        replace_atomically(self._trials_path, trials_csv_text(self._trials), newline="")

    def _write_events(self) -> None:
        replace_atomically(self._events_path, events_csv_text(self._events), newline="")
