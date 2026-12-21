"""The names of the EDF files on an EyeLink Host PC, and what is still there.

Every connect opens its EDF on the Host PC under a name no earlier session
of this rig used, so that a recording left there (a transfer that failed, a
session that died) is never replaced by the next one. This module makes
those names and keeps, under the rig's data root, one record per Host file
that has not been retrieved.

What SR Research's SDK can and cannot say
-----------------------------------------
``open_data_file()`` (pylink ``openDataFile()``) "opens an EDF file, closes
any existing file", and a file already on the Host PC under that name is
replaced without an error. Psychtoolbox's ``Eyelink('OpenFile')`` documents
it ("If a file of the name 'filename' already exists, it will be
overwritten!") and records SR Research's answer that opening only a file
that does not exist "is currently impossible to implement" with any Host PC
software. The documented API has no call that lists the Host PC's files or
asks whether one exists; ``receive_data_file()`` would copy one, which is
not a question a starting session may ask of another run's recording.

So nothing here asks the Host PC, and ``openDataFile()`` is never used as a
check. A name is known to be unused only as far as this data root's own
records go:

- it is derived from the wall clock to the second, so two connects of one
  rig differ whenever its clock moves forward;
- it is reserved by creating its record exclusively, and compared, ignoring
  case as the Host PC's filesystem does, with every file still recorded as
  on the Host PC and with the configured name every session opened before;
  a name that is taken moves on to the next one.

What that does not cover: a file put on the Host PC by other software, by
another machine or data root sharing the Host PC (records are per data
root), or by this rig before its records were deleted, when the clock is
also wrong or set back.

The file name's limits are the documented ones (EyeLink Programmer's Guide:
"up to 8 characters in length and containing letters, numbers, and
underscores (_) only", plus the extension). Names made here are 8 letters
and digits or fewer, in upper case, plus ``.EDF``.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from alhazen._atomic import replace_file

log = logging.getLogger(__name__)

# Session names count seconds from here (2020-01-01T00:00:00Z) in six
# base-36 digits, which last until 2088.
NAME_EPOCH_S = 1_577_836_800
TOKEN_CHARS = 6
PREFIX_CHARS = 2
_DIGITS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
# How many names in a row may be taken before a connect gives up.
MAX_NAME_TRIES = 1000

# The directory of records, beside the review 2.3 markers
# (<data_root>/eyelink/<edf_host_filename>.on-host.json).
RECORDS_DIR = "host-files"
LEGACY_SUFFIX = ".on-host.json"

OPEN = "open"
NOT_RETRIEVED = "not retrieved"

# What a review 2.3 marker says of a transfer that left part of the file.
_LEGACY_PARTIAL = re.compile(r"holds (\d+) bytes where the Host PC sent (\d+)")


class NoFreeHostFileName(Exception):
    """No name could be made that this rig's records do not already hold."""


def _wall_time() -> float:
    return time.time()


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def same_host_name(a: str, b: str) -> bool:
    """The Host PC's filesystem does not tell case apart."""
    return a.casefold() == b.casefold()


def name_prefix(configured: str) -> str:
    """The first two characters of ``edf_host_filename``'s stem, upper case."""
    return configured.rpartition(".")[0][:PREFIX_CHARS].upper()


def _token(seconds: int) -> str:
    if not 0 <= seconds < len(_DIGITS) ** TOKEN_CHARS:
        raise NoFreeHostFileName(
            "this computer's clock is outside the years an EDF name can be made for (2020 to "
            "2088): set the clock"
        )
    out = ""
    for _ in range(TOKEN_CHARS):
        seconds, digit = divmod(seconds, len(_DIGITS))
        out = _DIGITS[digit] + out
    return out


def session_name(configured: str, seconds: int) -> str:
    """The Host name for a session opened ``seconds`` after NAME_EPOCH_S."""
    return f"{name_prefix(configured)}{_token(seconds)}.EDF"


def unrecorded_session_name(configured: str) -> str:
    """A session's name on a rig that keeps no records (no data root)."""
    seconds = int(_wall_time()) - NAME_EPOCH_S
    name = session_name(configured, seconds)
    return session_name(configured, seconds + 1) if same_host_name(name, configured) else name


def check_names(configured: str) -> list[str]:
    """The names a check may open: shorter than any session's, so never one."""
    prefix = name_prefix(configured)
    return [f"{prefix}CHK.EDF", *(f"{prefix}CHK{n}.EDF" for n in range(10))]


@dataclass(frozen=True)
class HostFile:
    """One EDF recorded as still on the Host PC."""

    name: str
    state: str
    when: str
    why: str
    destination: Path | None
    record: Path
    legacy: bool
    host_ip: str | None = None

    def describe(self, host_ip: str) -> str:
        """What a starting session says of it: its name, and where it belongs."""
        at = self.host_ip or host_ip
        if self.destination is not None:
            where = (
                f"Recover it: copy it from the Host PC to {self.destination}, which clears "
                f"this by itself"
            )
        else:
            where = (
                f"Where it belongs is not recorded: copy it from the Host PC to the run it "
                f"was recorded for, then delete {self.record}"
            )
        return (
            f"EyeLink EDF {self.name!r} from an earlier run is still on the Host PC at {at} "
            f"({self.state}, {self.when}: {self.why}). It is left as it is, and this session "
            f"records under another name. {where}; or, if that recording is not wanted, "
            f"delete {self.record}."
        )


def _read(path: Path) -> dict[str, Any]:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


def _size(path: Path) -> int | None:
    try:
        return path.stat().st_size
    except OSError:
        return None


def edf_fault(destination: Path, size_said: int | None) -> str | None:
    """What is wrong with the EDF at ``destination``, or None.

    The one integrity check there is, used for a transfer and for a copy
    made by hand: the file exists, holds something and, where the Host PC
    said the EDF's size (``size_said``), is that size.
    """
    try:
        size = destination.stat().st_size
    except FileNotFoundError:
        return f"{destination} does not exist"
    except OSError as e:
        return f"{destination} cannot be read ({e})"
    if size == 0:
        return f"{destination} is empty"
    if size_said is not None and size != size_said:
        return (
            f"{destination} holds {size} bytes where the Host PC sent {size_said}: "
            f"a partial copy, do not analyse it"
        )
    return None


class HostFileLedger:
    """The records of one rig's data root (``<data_root>/eyelink``).

    ``configured`` is the rig's ``edf_host_filename``. Records made here are
    ``host-files/<HOST NAME>.json``; the markers review 2.3 wrote
    (``<name>.on-host.json``, one per configured name) are read where they
    are, never rewritten, and count as files still on the Host PC.
    """

    def __init__(self, directory: Path, configured: str, host_ip: str) -> None:
        self._dir = Path(directory)
        self._records = self._dir / RECORDS_DIR
        self._configured = configured
        self._host_ip = host_ip

    def record_path(self, name: str) -> Path:
        return self._records / f"{name.upper()}.json"

    # --- what is still on the Host PC -----------------------------------

    def pending(self) -> list[HostFile]:
        """Every file recorded as on the Host PC, oldest record first."""
        found: list[HostFile] = []
        for path in self._paths(self._dir, f"*{LEGACY_SUFFIX}"):
            found.append(self._host_file(path, path.name[: -len(LEGACY_SUFFIX)], legacy=True))
        for path in self._paths(self._records, "*.json"):
            found.append(self._host_file(path, path.name[: -len(".json")], legacy=False))
        return sorted(found, key=lambda f: (f.when, f.name))

    @staticmethod
    def _paths(directory: Path, pattern: str) -> list[Path]:
        try:
            return sorted(p for p in directory.glob(pattern) if p.is_file())
        except OSError:
            return []

    def _host_file(self, path: Path, name_in_path: str, *, legacy: bool) -> HostFile:
        record = _read(path)
        destination = record.get("destination")
        return HostFile(
            name=str(record.get("host_file") or name_in_path),
            state=str(record.get("state") or NOT_RETRIEVED),
            when=str(record.get("when") or "time unknown"),
            why=str(record.get("why") or "no reason recorded"),
            destination=Path(destination) if destination else None,
            record=path,
            legacy=legacy,
            host_ip=record.get("host_ip") or None,
        )

    def not_recovered(self, host_file: HostFile) -> str | None:
        """Why the file does not count as copied to its run, or None if it does.

        The check is the transfer's own (``edf_fault``): a file at the
        recorded destination that holds something and, where the Host PC
        said the EDF's size, is that size. What a failed transfer itself
        left there (part of the file) is not a recovery. With no destination
        recorded, or one that cannot be read, the check cannot be made and
        the record stays.
        """
        if host_file.destination is None:
            return "where it belongs is not recorded"
        record = _read(host_file.record)
        expected, left = record.get("expected_bytes"), record.get("left_bytes")
        partial = _LEGACY_PARTIAL.search(str(record.get("why") or ""))
        if host_file.legacy and partial:
            left, expected = int(partial.group(1)), int(partial.group(2))
        said = expected if isinstance(expected, int) and expected > 0 else None
        fault = edf_fault(host_file.destination, said)
        if fault is not None:
            return fault
        if said is None and isinstance(left, int) and _size(host_file.destination) == left:
            return (
                f"{host_file.destination} holds the {left} bytes the failed transfer left "
                f"there, not a copy made since"
            )
        return None

    def recovered(self, host_file: HostFile) -> bool:
        return self.not_recovered(host_file) is None

    def clear_recovered(self) -> None:
        """Remove the record of each file that has been copied to its run."""
        for host_file in self.pending():
            if self.recovered(host_file):
                log.info(
                    "EyeLink: %s now holds EDF %r, which an earlier run left on the Host PC; "
                    "its record %s is cleared",
                    host_file.destination,
                    host_file.name,
                    host_file.record,
                )
                self._remove(host_file.record)

    def _taken(self) -> list[str]:
        """Names a new file may not have: the one every session opened
        before, and each file still on the Host PC."""
        return [self._configured, *(f.name for f in self.pending())]

    # --- a name for this connect ----------------------------------------

    def reserve(self, destination: Path | None) -> str:
        """Make this session's Host name and its record (state ``open``).

        The record is created exclusively, so a name is given out once for
        as long as its record exists. OSError when the record cannot be
        written.
        """
        taken = self._taken()
        seconds = int(_wall_time()) - NAME_EPOCH_S
        self._records.mkdir(parents=True, exist_ok=True)
        for step in range(MAX_NAME_TRIES):
            name = session_name(self._configured, seconds + step)
            if any(same_host_name(name, other) for other in taken):
                continue
            try:
                handle = os.open(self.record_path(name), os.O_WRONLY | os.O_CREAT | os.O_EXCL)
            except FileExistsError:
                continue
            os.close(handle)
            try:
                self.write(name, OPEN, destination, "a session opened it and has not closed it")
            except OSError:
                self._remove(self.record_path(name))
                raise
            return name
        raise NoFreeHostFileName(
            f"{MAX_NAME_TRIES} EDF names in a row are already recorded under {self._records}"
        )

    def check_name(self) -> str:
        """The name a check opens. Nothing is written."""
        taken = self._taken()
        for name in check_names(self._configured):
            if not any(same_host_name(name, other) for other in taken):
                return name
        raise NoFreeHostFileName(
            f"every name a check may open ({check_names(self._configured)[0]} and ten more) is "
            f"recorded as a file still on the Host PC"
        )

    # --- this connect's own record --------------------------------------

    def write(
        self,
        name: str,
        state: str,
        destination: Path | None,
        why: str,
        *,
        expected_bytes: int | None = None,
    ) -> None:
        """Write ``name``'s record whole (a temporary file, then a rename)."""
        path = self.record_path(name)
        record = {
            "format": 2,
            "host_file": name,
            "host_ip": self._host_ip,
            "configured": self._configured,
            "state": state,
            "destination": str(destination) if destination is not None else None,
            "why": why,
            "when": _now_iso(),
            "opened": _read(path).get("opened") or _now_iso(),
            "expected_bytes": expected_bytes,
            # What the failed transfer left at the destination, so that it
            # is not later taken for a copy made by hand.
            "left_bytes": _size(destination) if destination is not None else None,
        }
        temporary = path.with_name(path.name + ".writing")
        temporary.write_text(json.dumps(record, sort_keys=True) + "\n", encoding="utf-8")
        replace_file(temporary, path)

    def clear(self, name: str) -> None:
        """Remove ``name``'s own record, and no other."""
        self._remove(self.record_path(name))

    @staticmethod
    def _remove(path: Path) -> None:
        try:
            path.unlink(missing_ok=True)
        except OSError as e:
            log.error(
                "EyeLink: could not remove %s (%s); delete it by hand, or every later session "
                "on this rig warns of it",
                path,
                e,
            )
