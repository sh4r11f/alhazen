"""Recording systems: the neural or physiological recorder running alongside.

alhazen does not record neural data and does not try to. What it does is make
a session *findable* and *alignable* afterwards:

- **findable**: every run directory gets a ``recording_pointer.yaml`` naming
  the external recording this session belongs to. Most acquisition software
  cannot be annotated programmatically, and a session whose neural files
  nobody can identify six months later is a session that was not recorded;
- **alignable**: the TTL sync lines put the same events in both
  records, and ``alhazen.analysis.sync`` fits the clocks afterwards.

``check()`` is what ``check-rig`` calls: it answers "is the recorder where it
says it is", before the subject is in the chair rather than after.

**Verified, when the rig asks** (``recording.verify``). A reachable data
folder is not a recording. SpikeGLX can be acquiring with saving off, or
saving under yesterday's run name, and the session would never know. With
``verify`` set, SpikeGLX's command server is asked what it is doing
(:func:`query_status`): at the start, for this run, and from a background
thread while the session runs. Between trials the session reads the last
answer; it never waits for one. What comes back is written down as it is,
and a recording is called verified only on a full set of answers saying so:
a query that fails, or cannot be made, is ``unavailable``, never a pass.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import yaml

from alhazen.config.models import RecordingConfig, SessionInfo
from alhazen.errors import SessionError

log = logging.getLogger(__name__)

POINTER_FILENAME = "recording_pointer.yaml"
POINTER_SCHEMA_VERSION = 1


@runtime_checkable
class RecordingSystem(Protocol):
    def check(self) -> str | None:
        """None when healthy, else a sentence saying what is wrong."""
        ...

    def annotate_session(self, info: SessionInfo, run_dir: Path) -> None:
        """Record which external recording this run belongs to.

        Always writes the pointer file, whatever else the system supports —
        that file is what ties behavior to neural data in the manifest.
        """
        ...


def write_pointer(
    run_dir: Path,
    info: SessionInfo,
    system: str,
    expected: str,
    extra: dict[str, Any] | None = None,
) -> Path:
    """Write the run's ``recording_pointer.yaml``.

    Deliberately not clever: subject, session, run, task, the recording system
    and where its files are expected to be. It is written *before* the session
    runs, so a session that crashes still says what it was recording against —
    and the manifest hashes it along with everything else.
    """
    path = run_dir / POINTER_FILENAME
    path.write_text(
        yaml.safe_dump(
            {
                "schema_version": POINTER_SCHEMA_VERSION,
                "written": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "system": system,
                "expected": expected,
                "subject": info.subject,
                "session": info.session,
                "run": info.run,
                "task": info.task_name,
                **(extra or {}),
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    log.info("recording pointer written: %s -> %s", path.name, expected)
    return path


# The four things a recorder can be found doing. Only the first is a
# recording.
SAVING = "saving"
ACQUIRING_NOT_SAVING = "acquiring_not_saving"
NOT_ACQUIRING = "not_acquiring"
UNAVAILABLE = "unavailable"
# A stored answer older than this many poll periods is no longer an answer:
# the thread that asks is stuck, and the last thing it heard may be untrue.
STALE_AFTER_POLLS = 3.0
# And never sooner than this after the last answer: a thread that was only
# slow to be scheduled has not lost the recorder.
STALE_GRACE_S = 5.0


@dataclass(frozen=True)
class RecordingStatus:
    """What the recorder said when it was last asked.

    ``state`` is one of the four above. ``verified`` is True only when every
    answer needed was given and says this session is being saved: acquiring,
    saving, a run name, a gate and trigger that have a file, and the run the
    rig expects (and, once a session has started, the run and gate it
    started on). ``reason`` says why not, in words.

    ``file_base`` is ``<run>_g<gate>_t<trigger>``: what every file of the
    recording in progress begins with. ``data_dir`` is the recorder's own
    name for its data directory, on its own machine.
    """

    state: str
    verified: bool
    reason: str | None = None
    run_name: str | None = None
    gate: int | None = None
    trigger: int | None = None
    data_dir: str | None = None
    queried: str = ""
    # What this machine saw of the named file (files_on_share), with
    # "growing" once two looks can be compared. None: nothing was looked at.
    files: dict[str, Any] | None = None
    # Which local files those were (_SeenFile), so that a later look can
    # tell the same file from another of the same name. Held in memory
    # only: never written, never part of the answer's identity.
    seen: tuple[_SeenFile, ...] = field(default=(), compare=False, repr=False)

    @property
    def file_base(self) -> str | None:
        if not self.run_name or self.gate is None or self.trigger is None:
            return None
        if self.gate < 0 or self.trigger < 0:
            return None
        return f"{self.run_name}_g{self.gate}_t{self.trigger}"

    def identity(self) -> tuple[Any, ...]:
        """What makes two answers the same answer; a change in it is news."""
        return (
            self.state,
            self.verified,
            self.run_name,
            self.gate,
            self.trigger,
            self.data_dir,
        )

    def recording(self) -> tuple[Any, ...]:
        """Which file the recorder said it is writing, and where."""
        return (self.run_name, self.gate, self.trigger, self.data_dir)

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "verified": self.verified,
            "reason": self.reason,
            "run_name": self.run_name,
            "gate": self.gate,
            "trigger": self.trigger,
            "file_base": self.file_base,
            "data_dir": self.data_dir,
            "queried": self.queried,
            # What "verified" rests on, said in the record itself, and
            # beside it whatever was seen of the file.
            "evidence": "the recorder's replies; verified does not mean a file was seen",
            "files_on_share": self.files,
        }


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def unavailable(reason: str) -> RecordingStatus:
    """No answer. Never a pass, whatever the recorder is in fact doing."""
    return RecordingStatus(state=UNAVAILABLE, verified=False, reason=reason, queried=_now())


# The SDK call behind each question, for the reason given when one is
# missing or fails.
_CALLS = {
    "is_running": "isRunning",
    "is_saving": "isSaving",
    "run_name": "getRunName",
    "last_gt": "getLastGT",
    "data_dir": "getDataDir",
}
# How many times one query asks again when the recorder changed under it.
_SNAPSHOT_ATTEMPTS = 2


class _NoAnswer(Exception):
    """One question got no usable answer; carries why, for the status."""


def _ask(connection: Any, method: str) -> Any:
    """One question, at the boundary to the vendor bindings: whatever goes
    wrong there (a wrapper without the call, an older SDK without the
    function, a dead socket) is "no answer", never an error in the session."""
    call = _CALLS[method]
    ask = getattr(connection, method, None)
    if ask is None:
        raise _NoAnswer(
            f"this connection cannot ask {call}: the SpikeGLX bindings in use do not "
            f"support it. Install the current SpikeGLX-CPP-SDK bindings"
        )
    try:
        return ask()
    except AttributeError as error:
        raise _NoAnswer(
            f"the SpikeGLX bindings do not support {call} ({error}). Install the "
            f"current SpikeGLX-CPP-SDK bindings"
        ) from error
    except Exception as error:  # the vendor boundary: nothing escapes as a crash
        raise _NoAnswer(f"{call} did not answer: {error}") from error


def _flag(connection: Any, method: str) -> bool:
    value = _ask(connection, method)
    if not isinstance(value, bool):
        raise _NoAnswer(f"{_CALLS[method]} answered {value!r}, which is not true or false")
    return value


def _text(connection: Any, method: str) -> str:
    """A string reply, stripped. Not a string (None included) is no answer;
    an empty one is an answer, and the caller decides what it means."""
    value = _ask(connection, method)
    if not isinstance(value, str):
        raise _NoAnswer(f"{_CALLS[method]} answered {value!r}, which is not text")
    if any(ord(char) < 32 for char in value):
        raise _NoAnswer(f"{_CALLS[method]} answered {value!r}, which is not a name")
    return value.strip()


def _gate_trigger(connection: Any) -> tuple[int, int]:
    value = _ask(connection, "last_gt")
    malformed = _NoAnswer(f"getLastGT answered {value!r}, which is not a gate and a trigger")
    try:
        gate, trigger = value
    except (TypeError, ValueError):
        raise malformed from None
    for index in (gate, trigger):
        if isinstance(index, bool) or not isinstance(index, int) or index < -1:
            raise malformed
    return gate, trigger


_HEAD_BYTES = 64


@dataclass(frozen=True)
class _SeenFile:
    """One local data binary as it was at one look. Internal evidence for
    comparing two looks; none of it is written anywhere but ``where`` (its
    place inside the run folder) and ``size``."""

    where: str
    device: int
    inode: int
    size: int
    head: bytes

    def continues(self, earlier: _SeenFile) -> bool:
        """Whether this is ``earlier``, the same file, appended to or
        untouched. A filesystem that gives no inode cannot show it."""
        return (
            self.inode != 0
            and (self.where, self.device, self.inode)
            == (earlier.where, earlier.device, earlier.inode)
            and self.size >= earlier.size
            and self.head[: len(earlier.head)] == earlier.head
        )


# What SpikeGLX names a stream's files after ``<run>_g<N>_t<M>.``: the
# data binary and its metadata. Anything else in the folder (notes, a
# sorter's output) is not the recording.
_STREAM_FILE = re.compile(r"(nidq|imec\d+\.(ap|lf)|obx\d+\.obx)\.(bin|meta)")


def files_on_share(share: Path, run_name: str, gate: int, trigger: int) -> dict[str, Any]:
    """What this machine can itself see of the file the recorder named, in
    the run's folder under ``share`` (and one folder down, for a folder per
    probe). Only SpikeGLX's own files for that trigger count:
    ``binaries``, one entry per data binary with its place inside the run
    folder and its size, and ``metadata``, how many ``.meta`` files sit
    beside them. Nothing above the run folder leaves this function."""
    return _look(share, run_name, gate, trigger)[0]


def _look(
    share: Path, run_name: str, gate: int, trigger: int
) -> tuple[dict[str, Any], tuple[_SeenFile, ...]]:
    """``files_on_share`` and, for the monitor's own use, which files those
    were."""
    base = f"{run_name}_g{gate}_t{trigger}."
    seen: list[_SeenFile] = []
    metadata = 0
    try:
        folder = share / f"{run_name}_g{gate}"
        if not folder.is_dir():
            return {"looked": True, "run_folder_found": False, "binaries": [], "metadata": 0}, ()
        for path in sorted((*folder.glob(f"{base}*"), *folder.glob(f"*/{base}*"))):
            match = _STREAM_FILE.fullmatch(path.name[len(base) :])
            if match is None or path.is_symlink() or not path.is_file():
                continue
            if match.group(3) == "meta":
                metadata += 1
                continue
            with path.open("rb") as handle:
                found = os.fstat(handle.fileno())
                head = handle.read(_HEAD_BYTES)
            seen.append(
                _SeenFile(
                    where=path.relative_to(folder).as_posix(),
                    device=found.st_dev,
                    inode=found.st_ino,
                    size=found.st_size,
                    head=head,
                )
            )
    except OSError as error:
        return {"looked": False, "error": type(error).__name__}, ()
    # A list, not a mapping by name: two probes' folders may each hold a
    # file of the same name, and both are said.
    binaries = [{"file": file.where, "bytes": file.size} for file in seen]
    return (
        {"looked": True, "run_folder_found": True, "binaries": binaries, "metadata": metadata},
        tuple(seen),
    )


def query_status(
    connection: Any,
    expected_run: str | None = None,
    baseline: RecordingStatus | None = None,
    run_glob: str | None = None,
    share: Path | None = None,
) -> RecordingStatus:
    """Ask a SpikeGLX command-server connection what it is doing.

    The calls are the SDK's documented ones: ``isRunning`` ("currently
    acquiring data"), ``isSaving`` ("currently running AND saving data"),
    ``getRunName``, ``getLastGT`` ("{-1,-1} if no files written yet") and
    ``getDataDir``. Any that fails, is not supported by the bindings, or
    answers something that is not what the call returns makes the whole
    answer ``unavailable``: half an answer is not evidence.

    The calls are made one after another, so the recorder can change
    between them. ``isRunning``, ``isSaving``, the run name and the gate
    and trigger are therefore asked a second time after the rest; if any
    differs the whole query is made once more, and a recorder still
    changing is ``unavailable``: answers from two different moments are not
    put together.

    ``expected_run`` and ``run_glob`` are what the rig file declares: the
    exact run name, and the pattern the run's folder ``<run>_g<gate>`` must
    match. ``baseline`` is what a session was verified on at its start;
    saving under another run name or gate than that is saving, and it is
    not this session's recording. The trigger may move on: a triggered run
    writes a new file per trigger.

    ``verified`` rests on the recorder's replies alone. ``share``, this
    machine's view of the recorder's data directory, adds what can be seen
    of the named file (``files_on_share``), reported beside the replies and
    never in their place.
    """
    try:
        for _attempt in range(_SNAPSHOT_ATTEMPTS):
            first = _snapshot(connection)
            again = _snapshot(connection)
            if first == again:
                break
        else:
            return unavailable(
                "the recorder changed while it was being asked "
                f"(first {_said(first)}, then {_said(again)}): "
                "answers from different moments are not put together"
            )
    except _NoAnswer as error:
        return unavailable(str(error))
    running, saving, run_name, (gate, trigger), data_dir = again
    found = RecordingStatus(
        state=SAVING if running and saving else ACQUIRING_NOT_SAVING if running else NOT_ACQUIRING,
        verified=False,
        run_name=run_name or None,
        gate=gate,
        trigger=trigger,
        data_dir=data_dir or None,
        queried=_now(),
    )
    if saving and not running:
        # isSaving is documented as running AND saving; the two disagreeing
        # is not something to interpret.
        return replace(
            found,
            state=UNAVAILABLE,
            reason="the recorder says it is saving and not acquiring: answers that contradict",
        )
    if not running:
        return replace(found, reason="the recorder is not acquiring")
    if not saving:
        return replace(
            found, reason="the recorder is acquiring and NOT saving: nothing is being written"
        )
    if not run_name:
        return replace(found, reason="the recorder is saving and gave no run name")
    if "/" in run_name or "\\" in run_name:
        return replace(found, reason=f"the recorder gave {run_name!r}, which is not a run name")
    if gate < 0 or trigger < 0:
        return replace(found, reason="the recorder says it is saving and has written no file yet")
    if not data_dir:
        return replace(found, reason="the recorder is saving and gave no data directory")
    if share is not None:
        files, seen = _look(share, run_name, gate, trigger)
        found = replace(found, files=files, seen=seen)
    if expected_run is not None and run_name != expected_run:
        return replace(
            found,
            reason=f"the recorder is saving run {run_name!r}, and this rig expects "
            f"{expected_run!r}",
        )
    if run_glob is not None and not fnmatchcase(f"{run_name}_g{gate}", run_glob):
        return replace(
            found,
            reason=f"the recorder is saving into {run_name}_g{gate}, which this rig's "
            f"run_glob {run_glob!r} does not match",
        )
    if baseline is not None and (run_name, gate) != (baseline.run_name, baseline.gate):
        return replace(
            found,
            reason=f"the recorder is saving {run_name}_g{gate}, and this session "
            f"started on {baseline.run_name}_g{baseline.gate}",
        )
    if baseline is not None and data_dir != baseline.data_dir:
        # Compared with the recorder's own earlier reply, never with this
        # machine's name for the share: the same run name somewhere else is
        # another recording.
        return replace(
            found,
            reason=f"the recorder is saving {run_name}_g{gate} into {data_dir!r}, and this "
            f"session started on it in {baseline.data_dir!r}",
        )
    return replace(found, verified=True)


_Snapshot = tuple[bool, bool, str, tuple[int, int], str]


def _snapshot(connection: Any) -> _Snapshot:
    """The answers that must all be of one moment."""
    return (
        _flag(connection, "is_running"),
        _flag(connection, "is_saving"),
        _text(connection, "run_name"),
        _gate_trigger(connection),
        _text(connection, "data_dir"),
    )


def _said(answers: _Snapshot) -> str:
    running, saving, run_name, (gate, trigger), data_dir = answers
    return f"running={running} saving={saving} {run_name!r} g{gate} t{trigger} in {data_dir!r}"


class RecordingMonitor:
    """Asks the recorder on a thread of its own, and keeps the last answer.

    The session reads ``latest()``, which takes a lock for the length of an
    assignment and nothing else: no socket is touched on the session's
    thread, so a recorder that is slow, or gone, costs a frame nothing. The
    connection is the thread's alone, opened by it and reopened after a
    failure.
    """

    def __init__(
        self,
        connect: Callable[[], Any],
        poll_s: float,
        expected_run: str | None = None,
        baseline: RecordingStatus | None = None,
        run_glob: str | None = None,
        share: Path | None = None,
    ) -> None:
        self._connect = connect
        self._poll_s = poll_s
        self._expected_run = expected_run
        self._baseline = baseline
        self._run_glob = run_glob
        self._share = share
        self._lock = threading.Lock()
        self._latest = baseline if baseline is not None else unavailable("not asked yet")
        self._asked_at = time.monotonic()
        self._polls = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._connection: Any = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="recording-monitor", daemon=True)
        self._thread.start()

    def poll_once(self) -> RecordingStatus:
        """One question and its answer, stored. The thread's body; a test
        calls it directly."""
        try:
            if self._connection is None:
                self._connection = self._connect()
            status = query_status(
                self._connection, self._expected_run, self._baseline, self._run_glob, self._share
            )
        except Exception as error:  # the vendor boundary: the thread outlives it
            status = unavailable(f"the recorder could not be reached: {error}")
        status = _with_growth(status, self._latest)
        if status.state == UNAVAILABLE:
            # A connection that failed once is not asked again: a new one is
            # opened for the next question.
            self._drop_connection()
        with self._lock:
            self._latest = status
            self._asked_at = time.monotonic()
            self._polls += 1
        return status

    def _run(self) -> None:
        while not self._stop.is_set():
            self.poll_once()
            self._stop.wait(self._poll_s)
        self._drop_connection()

    def _drop_connection(self) -> None:
        connection, self._connection = self._connection, None
        if connection is not None:
            try:
                connection.close()
            except Exception:  # closing a dead connection must not kill the thread
                log.debug("closing the recorder connection failed", exc_info=True)

    def latest(self) -> RecordingStatus:
        """The last answer, without waiting for a new one. An answer that
        has not been renewed for several poll periods is reported as
        unavailable: the recorder may have changed since."""
        with self._lock:
            status, age = self._latest, time.monotonic() - self._asked_at
        if age > max(STALE_AFTER_POLLS * self._poll_s, self._poll_s + STALE_GRACE_S):
            return unavailable(
                f"the recorder has not answered for {age:.1f} s (asked every "
                f"{self._poll_s:g} s); its last answer was {status.state}"
            )
        return status

    @property
    def polls(self) -> int:
        with self._lock:
            return self._polls

    def close(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            # Bounded: a thread stuck in a dead socket is a daemon and is
            # left behind rather than holding the session's teardown.
            thread.join(timeout=2.0)


def _with_growth(status: RecordingStatus, before: RecordingStatus) -> RecordingStatus:
    """Two looks at the same data binary say whether it grew between them.

    Only for the same reported recording (run, gate, trigger and
    directory), and only for a file shown to be the same one both times:
    the same place in the run folder, the same device and inode, not
    smaller, and still beginning with the bytes it began with. A file that
    was moved, replaced or truncated, or one whose place holds two
    candidates, is not compared. ``growing`` is True when such a file is
    larger, False when none is, and absent when continuity could be shown
    for no file. It is what this machine saw, kept apart from what the
    recorder said: it never changes ``verified``."""
    now = status.files
    if not now or not now.get("looked") or not before.files or not before.files.get("looked"):
        return status
    if status.recording() != before.recording():
        return status
    earlier: dict[str, list[_SeenFile]] = {}
    for file in before.seen:
        earlier.setdefault(file.where, []).append(file)
    same: list[tuple[_SeenFile, _SeenFile]] = []
    for file in status.seen:
        then = earlier.get(file.where, [])
        if len(then) == 1 and file.continues(then[0]):
            same.append((then[0], file))
    if not same:
        return status
    grown = [file.where for then, file in same if file.size > then.size]
    return replace(
        status,
        files={**now, "growing": bool(grown), "grown": grown, "compared": len(same)},
    )


class SimulatedRecording:
    """No recorder attached. Writes the pointer and remembers the calls.

    Used on a rig with no recording system and in tests. It still writes a
    pointer, because a session run without a recorder should say so rather
    than leave the question open.
    """

    # A fake implementation: a session on it measures nothing (devices/stand_ins.py).
    is_stand_in = True

    def __init__(self, cfg: RecordingConfig | None = None) -> None:
        self._cfg = cfg
        self.annotations: list[tuple[SessionInfo, Path]] = []

    def check(self) -> str | None:
        return None

    def annotate_session(self, info: SessionInfo, run_dir: Path) -> None:
        self.annotations.append((info, run_dir))
        write_pointer(
            run_dir,
            info,
            system="simulated",
            expected="(no recording system attached)",
        )


class SpikeGLXRecording:
    """A SpikeGLX acquisition host, identified by where its files land.

    SpikeGLX has no supported API for starting a run from another program, so
    this does not try: the experimenter starts SpikeGLX, and alhazen records
    *which* run this session expects to be paired with. ``check()`` verifies
    that the data directory is reachable, which is the failure that actually
    happens — a network share that did not mount, discovered after a session
    rather than before.
    """

    # Real hardware, also when handed to build_session as an object (devices/stand_ins.py).
    is_stand_in = False

    def __init__(self, cfg: RecordingConfig, connect: Callable[[], Any] | None = None) -> None:
        self._cfg = cfg
        # How a command-server connection is opened. A test hands in a fake;
        # otherwise the SDK's own (devices/spikes.py), imported only when a
        # question is actually asked.
        self._connect = connect or self._sdk_connection
        self._monitor: RecordingMonitor | None = None
        self._start: RecordingStatus | None = None
        self._reported: RecordingStatus | None = None
        self._reads = 0
        self._unverified_reads = 0
        self._changes = 0

    def _sdk_connection(self) -> Any:
        from alhazen.devices.spikes import _SglxConnection

        return _SglxConnection(self._cfg.host, self._cfg.port)

    @property
    def verifies(self) -> bool:
        return self._cfg.verify != "off"

    def check(self) -> str | None:
        data_dir = Path(self._cfg.data_dir)
        if not data_dir.exists():
            return (
                f"SpikeGLX data directory {data_dir} is not reachable — check that the "
                f"acquisition host's share is mounted before starting a session"
            )
        if not data_dir.is_dir():
            return f"SpikeGLX data_dir {data_dir} exists but is not a directory"
        return None

    def verify_now(self) -> RecordingStatus:
        """Ask once, on the caller's thread, with a connection of its own.
        For before a session (check-rig, the build) and its first moment:
        never for the frame loop, which reads ``latest_status``."""
        try:
            connection = self._connect()
        except Exception as error:  # the vendor boundary: no answer, not a crash
            return unavailable(f"the recorder could not be reached: {error}")
        try:
            return query_status(
                connection,
                self._cfg.expected_run,
                run_glob=self._cfg.run_glob,
                share=Path(self._cfg.data_dir),
            )
        finally:
            try:
                connection.close()
            except Exception:
                log.debug("closing the recorder connection failed", exc_info=True)

    @property
    def requires(self) -> bool:
        """Whether an unverified recording refuses the session's start."""
        return self._cfg.verify == "require"

    def refuse_unless_verified(self, status: RecordingStatus, when: str) -> None:
        """Under ``verify: require``, a session that is not being saved does
        not start. Only ever before trial 1."""
        if self._cfg.verify == "require" and not status.verified:
            raise SessionError(
                f"recording.verify is 'require' and the recording is not verified {when}: "
                f"{status.reason} (state: {status.state}). Start saving in SpikeGLX, or "
                f"set recording.verify to 'record' to run and have this written down"
            )

    def annotate_session(self, info: SessionInfo, run_dir: Path) -> None:
        # The glob rather than a concrete path: the run's own name is chosen
        # in SpikeGLX by the experimenter, and guessing it would produce a
        # pointer that is confidently wrong. What alhazen knows is the
        # directory and the naming convention this rig uses.
        expected = str(Path(self._cfg.data_dir) / self._cfg.run_glob)
        extra: dict[str, Any] = {
            "data_dir": str(self._cfg.data_dir),
            "run_glob": self._cfg.run_glob,
        }
        status: RecordingStatus | None = None
        if self.verifies:
            # This run's own pass: asked now, for this subject, session and
            # run, and written into the same file that names them. A pass
            # taken by check-rig earlier belongs to no session.
            status = self.verify_now()
            self._start = self._reported = status
            extra["verification"] = {
                "mode": self._cfg.verify,
                "expected_run": self._cfg.expected_run,
                "asked_for": f"sub-{info.subject} ses-{info.session} run-{info.run}",
                **status.to_dict(),
            }
            log.log(
                logging.INFO if status.verified else logging.WARNING,
                "recording at session start: %s%s",
                f"verified, saving {status.file_base}" if status.verified else "NOT verified",
                "" if status.verified else f" ({status.reason})",
            )
        write_pointer(run_dir, info, system="spikeglx", expected=expected, extra=extra)
        if status is not None:
            # After the pointer: a refused session's folder still says what
            # the recorder was doing when it was refused.
            self.refuse_unless_verified(status, "at session start")
            self._monitor = RecordingMonitor(
                self._connect,
                self._cfg.poll_s,
                self._cfg.expected_run,
                baseline=status if status.verified else None,
                run_glob=self._cfg.run_glob,
                share=Path(self._cfg.data_dir),
            )
            self._monitor.start()

    def latest_status(self) -> RecordingStatus | None:
        """The last answer the background thread got; None when this rig
        does not verify. Returns at once."""
        return self._monitor.latest() if self._monitor is not None else None

    def status_change(self) -> RecordingStatus | None:
        """Read between trials: the latest answer when it differs from the
        one last reported, else None. Counts every read, and every read that
        found the recording unverified."""
        status = self.latest_status()
        if status is None:
            return None
        self._reads += 1
        if not status.verified:
            self._unverified_reads += 1
        if self._reported is not None and status.identity() == self._reported.identity():
            return None
        self._reported = status
        self._changes += 1
        return status

    def summary(self) -> dict[str, Any] | None:
        """What to keep of the whole session; None when nothing was asked."""
        if self._start is None:
            return None
        latest = self.latest_status()
        return {
            "mode": self._cfg.verify,
            "start": self._start.to_dict(),
            "end": latest.to_dict() if latest is not None else None,
            "polls": self._monitor.polls if self._monitor is not None else 0,
            "between_trial_reads": self._reads,
            "unverified_reads": self._unverified_reads,
            "changes": self._changes,
        }

    def close(self) -> None:
        monitor, self._monitor = self._monitor, None
        if monitor is not None:
            monitor.close()


def make_recording(cfg: RecordingConfig) -> RecordingSystem:
    """Construct the recorder a rig config names. Shared by session build and
    ``check-rig``, so a clean check exercises the real constructor."""
    if cfg.backend == "spikeglx":
        return SpikeGLXRecording(cfg)
    return SimulatedRecording(cfg)
