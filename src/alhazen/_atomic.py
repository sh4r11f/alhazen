"""Replacing a file so a reader sees the old one or the new one, never half.

Shared below the config and data layers: calibrations, participant records
and training state are read back by later sessions and rewritten whole, so
a failed in-place rewrite would destroy the only copy.
"""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Callable
from pathlib import Path

# On Windows a rename onto a file fails with "Access is denied" (WinError 5)
# while another process has that file open: Python's own open() does not
# share delete access, so a dashboard polling a status file can block its
# writer for the moment of a read. Such holds last milliseconds; antivirus
# and the search indexer do the same. The rename is retried for about two
# seconds; a file still held then is said to be open in another program.
_REPLACE_ATTEMPTS = 20
_REPLACE_PAUSE_S = 0.1


def replace_file(
    source: Path | str, target: Path | str, *, check: Callable[[], None] | None = None
) -> None:
    """`os.replace`, retried on Windows while another process holds the
    target open: for a writer that keeps its own temporary file (an
    owner-only one, say) and needs only the rename.

    ``check`` is called before every attempt and stops the replacement by
    raising: a program that held the target may have written it before it
    let go, and a writer that replaces only the file it read looks again.
    """
    for attempt in range(_REPLACE_ATTEMPTS):
        if check is not None:
            check()
        try:
            os.replace(source, target)
            return
        except PermissionError as exc:
            # A folder in the target's place is never let go: that is not a hold.
            if sys.platform != "win32" or os.path.isdir(target):
                raise
            if attempt == _REPLACE_ATTEMPTS - 1:
                # Still held: an editor or a spreadsheet has it, not a poll.
                # WinError 5 names the temporary file and says "Access is
                # denied", which reads as a matter of permissions.
                held = PermissionError(
                    f"{target} could not be replaced: another program has it open. "
                    "Close it there and try again; nothing was changed."
                    if os.path.exists(target)
                    else f"{source} could not be moved: another program has it, or a file "
                    "in it, open. Close it there and try again."
                )
                raise held from exc
            time.sleep(_REPLACE_PAUSE_S)


_replace = replace_file


def _line_ending(path: Path) -> str:
    """The line ending ``path`` has now: that of its first line, LF for a
    file that is not there, cannot be read or has no line end yet."""
    try:
        with path.open("rb") as f:
            first = f.readline()
    except OSError:
        return "\n"
    return "\r\n" if first.endswith(b"\r\n") else "\n"


def replace_atomically(path: Path, text: str, *, newline: str | None = None) -> None:
    """Replace ``path`` with ``text`` so a reader sees the old file or the new
    one, never half of either.

    Written and flushed to disk under a temporary name in the same folder (a
    rename is only atomic within one filesystem), then renamed over the
    target with `os.replace`, which replaces an existing file on Windows as
    well as on POSIX. On Windows the rename is retried for about two seconds
    while another process holds the target open (see `replace_file`).

    Line endings: with ``newline`` None the file keeps its own. A file that
    ends its lines with CRLF is written with CRLF again and one with LF with
    LF, whatever the platform, so a config under version control is not
    rewritten whole by one save; a new file gets LF. Any other ``newline``
    is passed to `open` as it is: ``""`` writes ``text`` byte for byte — what
    csv output needs, since it carries its own line endings already.
    """
    if newline is None:
        newline = _line_ending(path)
        text = text.replace("\r\n", "\n")
    temporary = path.with_name(f"{path.name}.tmp")
    try:
        with temporary.open("w", encoding="utf-8", newline=newline) as f:
            f.write(text)
            f.flush()
            # Onto the disk before the rename: otherwise a power cut can
            # leave the real name pointing at data that was never written.
            os.fsync(f.fileno())
        replace_file(temporary, path)
    finally:
        # Still there only if something above failed. Removed so a stray,
        # half-written file is never mistaken for the real one; the error
        # that got us here propagates unchanged.
        temporary.unlink(missing_ok=True)
