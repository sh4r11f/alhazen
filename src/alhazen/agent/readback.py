"""Reading back what sandboxed code wrote, without trusting it.

Everything a check reads after generated code has run (trial files, the journal, the
session log, events, pytest's report) goes through here. A name the code left behind may be
a link to a file outside the check's folder, a folder that is a link, a FIFO that never
answers or a device; none of those is read. Only a regular file whose real path lies inside
the folder it was looked for in is opened, without following links and without blocking,
and at most ``limit`` bytes of it are read.
"""

from __future__ import annotations

import fnmatch
import os
import stat
from pathlib import Path


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def find(root: Path, pattern: str) -> list[Path]:
    """Regular files under ``root`` whose name matches ``pattern``, sorted. Folders that are
    links are not entered; links, FIFOs, sockets and devices are not listed."""
    base = os.path.realpath(root)
    if os.path.islink(root) or not os.path.isdir(base):
        return []
    found: list[Path] = []
    for folder, folders, names in os.walk(base, followlinks=False):
        folders[:] = [d for d in folders if not os.path.islink(os.path.join(folder, d))]
        for name in names:
            if fnmatch.fnmatchcase(name, pattern):
                path = os.path.join(folder, name)
                try:
                    regular = stat.S_ISREG(os.lstat(path).st_mode)
                except OSError:
                    continue
                if regular and _inside(os.path.realpath(path), base):
                    found.append(Path(path))
    return sorted(found)


def read(root: Path, path: Path, limit: int, *, whole: bool = False) -> bytes | None:
    """At most ``limit`` bytes of ``path``, or None when it is not a regular file whose
    real path is inside ``root`` (a link, a path through a linked folder, a FIFO, a
    device), or cannot be read. ``whole``: None also for a file larger than ``limit``."""
    base = os.path.realpath(root)
    written = os.path.abspath(root)
    plain = os.path.abspath(path)
    if _inside(plain, written):
        expected = os.path.join(base, os.path.relpath(plain, written))
    elif _inside(plain, base):
        expected = plain
    else:
        return None
    # No component below the root may be a link: the real path is the path as written.
    if os.path.realpath(plain) != os.path.normpath(expected):
        return None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    flags |= getattr(os, "O_BINARY", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        if not stat.S_ISREG(os.lstat(plain).st_mode):
            return None
        fd = os.open(plain, flags)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or (whole and info.st_size > limit):
            return None
        chunks: list[bytes] = []
        left = limit
        while left > 0:
            chunk = os.read(fd, min(left, 1 << 20))
            if not chunk:
                break
            chunks.append(chunk)
            left -= len(chunk)
        return b"".join(chunks)
    except OSError:
        return None
    finally:
        os.close(fd)


__all__ = ["find", "read"]
