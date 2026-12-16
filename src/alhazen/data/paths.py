"""Where a run's files live, created once and treated as immutable.

The overwrite refusal is the load-bearing rule: a run directory that already
holds any file belongs to an already-started run — a subject's (or animal's)
unrepeatable work — and is never silently reused. Re-running the same
subject/session/task means the next run number, not clobbering, on the same
day or any later one.

Since alhazen 2.0 every run sits under its experiment's version::

    <data_root>/v<version>/sub-<ID>/ses-<NNN>/run-<NN>_task-<name>/

so data recorded by two versions of a protocol never share a folder, and run
numbers count within one version (`session_dir`). What spans versions stays at
the unversioned root: the subject registry (participants.tsv), the experiment
database, each subject's training state. `find_runs` reads both this layout
and the pre-2.0 one, which started at ``sub-<ID>/``.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from alhazen.data import naming
from alhazen.errors import DataError

log = logging.getLogger(__name__)


def session_dir(data_root: Path | str, experiment_version: str, subject: str, session: int) -> Path:
    """The folder one subject's session keeps its runs in, under a version.

    The one place the layout above the run folder is spelled out: the run
    folder `SessionPaths.create` makes sits directly inside it, and
    `modes.session.next_run` counts the runs already there. Two copies of this
    path would let the counter look in one folder while runs are made in
    another — and then hand out a number that is already taken.
    """
    return (
        Path(data_root)
        / naming.version_dirname(experiment_version)
        / naming.subject_dirname(subject)
        / naming.session_dirname(session)
    )


@dataclass(frozen=True)
class SessionPaths:
    """All paths one run writes. Built by `create`, which is the only place
    directories are made."""

    run_dir: Path
    base: str  # sub-.._ses-.._run-.._YYYYMMDD (naming.base_name)
    # The folders `create` made because they did not exist yet, deepest
    # first: the run folder's `figures`, the run folder, and each level above
    # it that was missing (ses-, sub-, v<version>, even the data root). What
    # `discard_unused` may take away again, and nothing else.
    made: tuple[Path, ...] = ()

    @classmethod
    def create(
        cls,
        data_root: Path,
        subject: str,
        session: int,
        run: int,
        task_name: str,
        date_yyyymmdd: str | None = None,
        *,
        experiment_version: str,
    ) -> SessionPaths:
        """Make this run's folder under ``data_root``, refusing a used one.

        ``experiment_version`` is required, with no default, because it
        decides which folder the data goes in: a default would file a session
        under a version its experiment never declared. It is the version
        `config.experiment.find_experiment` read (or a caller gave
        `build_session`), already checked to be a valid folder name.
        """
        stamp = date_yyyymmdd or date.today().strftime("%Y%m%d")
        run_dir = session_dir(data_root, experiment_version, subject, session) / (
            naming.run_dirname(run, task_name)
        )
        base = naming.base_name(subject, session, run, stamp)
        _refuse_a_used_run_dir(run_dir)
        # Before any folder is made, so a refusal leaves the data root as it
        # was found. The limit is None wherever paths have no such limit.
        _refuse_a_run_dir_too_deep(run_dir, base, limit=windows_path_limit())
        figures = run_dir / "figures"
        # Noted before they are made: every level up to the first one that
        # already exists. A session refused after this (a window the wrong
        # size, a tracker that will not connect) removes exactly these again
        # (`discard_unused`), so the data root is left as it was found.
        made: list[Path] = []
        level = figures
        while not level.exists() and level.parent != level:
            made.append(level)
            level = level.parent
        figures.mkdir(parents=True, exist_ok=True)
        return cls(run_dir=run_dir, base=base, made=tuple(made))

    def discard_unused(self) -> list[Path]:
        """Remove the folders `create` made, for a session that never became
        a run — refused at its start, before its snapshot was written — and
        return the ones removed.

        A refused session used to leave its empty run folder behind, and with
        it a spent run number (`modes.session.next_run` counts folders). This
        undoes `create`, and only that: a folder `create` did not make is
        never touched, and one it made is removed only while it holds nothing
        else, deepest first, stopping at the first level that holds something
        — another run's folder, a file. If the run folder itself holds
        anything `create` did not make, nothing is removed and a WARNING says
        what is in it: alhazen never deletes a file. An OSError from the
        filesystem (a folder held open by another program) is raised, for
        the caller to report: the build logs it beside its own error, and the
        runner's teardown records it as a failed step.
        """
        made = set(self.made)
        if self.run_dir in made and self.run_dir.is_dir():
            foreign = sorted(p for p in self.run_dir.rglob("*") if p not in made)
            if foreign:
                names = ", ".join(p.relative_to(self.run_dir).as_posix() for p in foreign[:3])
                log.warning(
                    "left %s in place although its session never started: it holds %s, which "
                    "this session did not make, and alhazen never deletes a file",
                    self.run_dir,
                    names,
                )
                return []
        removed: list[Path] = []
        for folder in self.made:
            if not folder.is_dir():
                # Already gone, or never a folder: nothing of ours to remove.
                continue
            if any(folder.iterdir()):
                # Holds something else — another run, another subject — and
                # so does every level above it.
                break
            folder.rmdir()
            removed.append(folder)
        return removed

    @property
    def trials_path(self) -> Path:
        return self.run_dir / f"{self.base}_trials.csv"

    @property
    def events_path(self) -> Path:
        return self.run_dir / f"{self.base}_events.csv"

    @property
    def frames_path(self) -> Path:
        return self.run_dir / f"{self.base}_frames.csv"

    @property
    def presentations_path(self) -> Path:
        """One row per stimulus item that reached the screen
        (data/presentations.py). Written only by a session whose task
        declares presentation events."""
        return self.run_dir / f"{self.base}_presentations.csv"

    @property
    def journal_path(self) -> Path:
        """The append-only record written while the session runs, from which
        the three tables above are rebuilt if the session never reaches its
        teardown (data/journal.py)."""
        return self.run_dir / f"{self.base}_journal.jsonl"

    @property
    def data_quality_path(self) -> Path:
        """The session's eye-tracking data-quality summary: every validation's
        accuracy, precision and data loss (devices/eyetracker/data_quality.py).
        Written only by a session that ran a validation."""
        return self.run_dir / f"{self.base}_data-quality.json"

    @property
    def paradigm_path(self) -> Path:
        """Where a scheduler's end-of-session summary lands (an adaptive fit,
        per-cell counts). Written only when the scheduler has one."""
        return self.run_dir / f"{self.base}_paradigm.csv"

    @property
    def snapshot_path(self) -> Path:
        return self.run_dir / "config_snapshot.yaml"

    @property
    def session_json_path(self) -> Path:
        """The run's identity card: which experiment and version, subject,
        rig and files, in one small JSON a person or a script reads first
        (session/identity.py)."""
        return self.run_dir / "session.json"

    @property
    def rig_copy_path(self) -> Path:
        """The complete rig the session was started with: its file merged
        over any shared rig it extends, every setting written out, defaults
        included (session/identity.py, `complete_rig`). Up to alhazen 2.16
        it was the rig file copied byte for byte, which is now
        `rig_source_path`."""
        return self.run_dir / "rig.yaml"

    @property
    def rig_source_path(self) -> Path:
        """The rig file the session was started with, copied byte for byte,
        comments and all. Absent from runs recorded by alhazen 2.16 or
        earlier, whose rig.yaml is this copy."""
        return self.run_dir / "rig-source.yaml"

    @property
    def rig_merged_path(self) -> Path:
        """For a rig file that ``extends`` a shared one: the file merged over
        the shared rig, only the settings the two files write
        (session/identity.py, `merged_rig`). rig.yaml has all of it and the
        defaults too; this is kept because the run layout only gains files
        outside a major version. Absent for a rig that extends nothing."""
        return self.run_dir / "rig-merged.yaml"

    @property
    def params_copy_path(self) -> Path:
        """The params file the session was started with, copied byte for
        byte; absent when the session ran on the params model's defaults."""
        return self.run_dir / "params.yaml"

    @property
    def packages_lock_path(self) -> Path:
        """Every distribution installed in the interpreter that ran the
        session, ``name==version`` a line (data/environment.py). Absent from
        runs recorded before it was kept."""
        return self.run_dir / "packages.lock"

    @property
    def manifest_path(self) -> Path:
        return self.run_dir / "manifest.yaml"

    @property
    def log_path(self) -> Path:
        return self.run_dir / "session.log"

    @property
    def figures_dir(self) -> Path:
        return self.run_dir / "figures"


def _refuse_a_used_run_dir(run_dir: Path) -> None:
    """Refuse a run directory that holds any file at all.

    Checking for this run's own trials file was not enough. Its name carries
    the date and the directory's does not, so the same run number on a later
    day passed the check and wrote into the earlier run's folder: over its
    config_snapshot.yaml, manifest.yaml and live monitor, appending to its
    session.log — and `load_run` then paired one day's trials with the other
    day's snapshot. A run that crashed before writing its trials file (it has
    a snapshot and a log) is protected the same way.

    An EMPTY directory is not a run, and trying again with the same number
    is fine. A session refused at its start (a tracker that would not
    connect) no longer leaves one behind — it removes what `create` made
    (`SessionPaths.discard_unused`) — but one left by an older alhazen, with
    only the empty ``figures`` folder in it, is still taken as unused.
    """
    if not run_dir.exists():
        return
    found = sorted(path for path in run_dir.rglob("*") if path.is_file())
    if not found:
        return
    # A few names are enough to recognise the run; all of them would bury
    # the instruction at the end of the message.
    names = ", ".join(path.relative_to(run_dir).as_posix() for path in found[:3])
    more = f" and {len(found) - 3} more" if len(found) > 3 else ""
    raise DataError(
        f"refusing to overwrite existing run data in {run_dir} ({names}{more}) — "
        f"use the next run number"
    )


# The longest ending any writer puts after a run's base name: the ViewPixx
# tracker's messages table (devices/eyetracker/viewpixx.py). Every other file
# of a run is shorter, the fixed names (``config_snapshot.yaml``) and the live
# monitor's files under ``figures/`` included, so a run folder with room for
# this name has room for all of them. tests/unit/test_data.py checks that
# against the names `SessionPaths` gives out.
LONGEST_FILE_ENDING = "_gaze-messages.csv"

# Windows refuses a path of 260 characters or more (its MAX_PATH, which
# counts the terminating NUL, so 259 is the longest that works) unless long
# paths were switched on machine-wide.
_WINDOWS_MAX_PATH = 260
_LONG_PATHS_KEY = r"SYSTEM\CurrentControlSet\Control\FileSystem"


def windows_path_limit() -> int | None:
    """The path length this machine refuses at and beyond, or None for no limit.

    None on anything that is not Windows, and on a Windows machine whose
    registry has ``LongPathsEnabled`` set to 1. That setting is off by
    default and needs an administrator, so most Windows machines answer 260.
    """
    if sys.platform != "win32":
        return None
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _LONG_PATHS_KEY) as key:
            enabled, _kind = winreg.QueryValueEx(key, "LongPathsEnabled")
    except FileNotFoundError:
        # The value (or the key) does not exist: long paths were never
        # switched on, which is the same as off.
        return _WINDOWS_MAX_PATH
    return None if enabled == 1 else _WINDOWS_MAX_PATH


def _refuse_a_run_dir_too_deep(run_dir: Path, base: str, *, limit: int | None) -> None:
    """Refuse a run folder whose files this machine could not write.

    A path at or over ``limit`` fails at `open` with "No such file or
    directory" — and the run's tables are written at the END of a session, so
    without this check the failure arrived after the subject's work was done
    and took the trials with it. Checked here, before the session starts and
    before a folder is made, the same problem costs nothing.

    The length that counts is the absolute path of the longest file the run
    can write (`LONGEST_FILE_ENDING`), since a relative data root is resolved
    against the working directory when the file is opened.
    """
    if limit is None:
        return
    longest = os.path.abspath(run_dir / f"{base}{LONGEST_FILE_ENDING}")
    if len(longest) < limit:
        return
    over = len(longest) - (limit - 1)
    raise DataError(
        f"this run's files would have paths too long for this computer: {longest} is "
        f"{len(longest)} characters, and Windows refuses {limit} or more. Nothing was "
        f"created. Move the data root (or the experiment's folder) somewhere at least "
        f"{over} character(s) shorter, or have an administrator switch on Windows long "
        f"paths (LongPathsEnabled)."
    )


@dataclass(frozen=True)
class RunFolder:
    """One run folder found under a data root, and what its path says.

    ``experiment_version`` is None for a run recorded before alhazen 2.0,
    which sits directly under the data root (``sub-<ID>/...``) with no
    version folder above it. ``task`` is None for a run folder whose name
    carries no task segment (``run-07``).
    """

    path: Path
    experiment_version: str | None
    subject: str
    session: int
    run: int
    task: str | None


def find_runs(data_root: Path | str) -> list[RunFolder]:
    """Every run folder under ``data_root``, in both layouts, sorted by path.

    What a script that globbed ``data/sub-*/ses-*/run-*`` before 2.0 calls
    instead: that glob finds none of the runs recorded since, which sit one
    level down, under ``v<version>/``. Both layouts are read, so a data root
    holding runs from before and after the upgrade is read whole, and each
    run says which layout it came from (``experiment_version`` None: pre-2.0).

    A folder counts only when every level of its path is one alhazen writes
    (`naming`): a ``v<version>`` folder (or none, for the old layout), then
    ``sub-<ID>``, ``ses-<NNN>``, ``run-<NN>...``. Anything else under the
    root — the database, participants.tsv, a subject's training state, a
    folder of notes — is not a run and is not returned. A rehearsal's data
    lives under its own root (``<data_root>-rehearsal``), so it is found by
    calling this on that root, never mixed into the real one.
    """
    root = Path(data_root)
    if not root.is_dir():
        return []
    found: list[RunFolder] = []
    for top in sorted(root.iterdir()):
        if not top.is_dir():
            continue
        version = naming.parse_version_dirname(top.name)
        if version is not None:
            for subject_folder in sorted(top.glob("sub-*")):
                found.extend(_runs_of_subject(subject_folder, version))
        elif top.name.startswith("sub-"):
            # The pre-2.0 layout: this IS a subject folder, one level up.
            found.extend(_runs_of_subject(top, None))
    return sorted(found, key=lambda run: run.path)


def _runs_of_subject(subject_folder: Path, version: str | None) -> Iterator[RunFolder]:
    """The run folders under one ``sub-<ID>`` folder, in either layout."""
    if not subject_folder.is_dir():
        return
    subject = subject_folder.name[len("sub-") :]
    for session_folder in sorted(subject_folder.glob("ses-*")):
        number = session_folder.name[len("ses-") :]
        # ASCII digits only, as `naming.session_dirname` writes them: `isdigit`
        # alone would accept digits from other scripts, which int() then reads.
        if not (session_folder.is_dir() and number.isascii() and number.isdigit()):
            continue
        for run_folder in sorted(session_folder.glob("run-*")):
            run = naming.parse_run_dirname(run_folder.name)
            if run is None or not run_folder.is_dir():
                continue
            yield RunFolder(
                path=run_folder,
                experiment_version=version,
                subject=subject,
                session=int(number),
                run=run,
                task=naming.parse_run_task(run_folder.name),
            )


# What a rehearsal root is called, appended to the real one's directory name.
# A sibling rather than a subdirectory of ``data_root``: an analysis that
# walks ``data_root`` for runs (``data.paths.find_runs``, a glob of
# ``data_root/v*/sub-*``) finds nothing of a rehearsal either way, but a
# sibling is also obvious in a file listing, and a directory nobody can see is
# a directory somebody eventually analyses by accident. Inside it the layout is
# the real root's, version folders and all.
REHEARSAL_SUFFIX = "-rehearsal"


def rehearsal_root(data_root: Path | str) -> Path:
    """Where a rehearsal's data goes, given the rig's real data root."""
    root = Path(data_root)
    return root.parent / f"{root.name}{REHEARSAL_SUFFIX}"
