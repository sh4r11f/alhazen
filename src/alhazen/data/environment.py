"""The software a run was recorded with: session.json's ``environment`` and
the run folder's ``packages.lock``.

``packages.lock`` is every distribution installed in the interpreter that
ran the session, one ``name==version`` per line, sorted. It is an inventory
of what was installed, not proof of what was imported: a module can come
from a path the inventory does not cover (an editable checkout, PYTHONPATH,
the experiment folder), and nothing here checks. When the experiment has a
``uv.lock`` its hash is recorded beside it, so a reader can tell which lock
the environment was meant to match.

The inventory is a courtesy to the record. If the interpreter's metadata
cannot be listed the run starts anyway, with no ``packages.lock`` and the
reason in ``environment.packages.not_read``.

Nothing here names the machine or a folder on it.
"""

from __future__ import annotations

import hashlib
import logging
import platform
import sys
from importlib import metadata
from pathlib import Path
from typing import Any

PACKAGES_LOCK_NAME = "packages.lock"
PROJECT_LOCK_NAME = "uv.lock"
WHAT = "installed distributions; not proof of which versions were imported"

log = logging.getLogger(__name__)


def installed_packages() -> list[str]:
    """``name==version`` for every installed distribution, names normalised
    as PEP 503 has them, sorted and without repeats. A distribution whose
    metadata cannot be read is left out; a failure to list any raises."""
    found: set[str] = set()
    for dist in metadata.distributions():
        try:
            name = dist.metadata["Name"] if dist.metadata is not None else None
            version = dist.version
        except Exception:
            log.debug("a distribution's metadata could not be read", exc_info=True)
            continue
        if not name or not version:
            continue
        found.add(f"{str(name).lower().replace('_', '-').replace('.', '-')}=={version}")
    return sorted(found)


def packages_lock() -> bytes:
    """The bytes of ``packages.lock``."""
    return ("\n".join(installed_packages()) + "\n").encode("utf-8")


def try_packages_lock() -> tuple[bytes | None, str | None]:
    """``packages.lock``'s bytes, or ``(None, why)`` when the installed
    distributions cannot be listed. Never raises: the inventory is not worth
    a session."""
    try:
        return packages_lock(), None
    except Exception as e:
        log.warning("the installed packages could not be listed for the record", exc_info=True)
        return None, f"{type(e).__name__}: {e}"


def environment_record(
    lock: bytes | None, experiment_dir: Path | None = None, *, not_read: str | None = None
) -> dict[str, Any]:
    """session.json's ``environment`` for a run whose ``packages.lock`` holds
    ``lock``; with ``lock`` None there is no such file and ``not_read`` says
    why."""
    project_lock: dict[str, Any] | None = None
    if experiment_dir is not None:
        candidate = Path(experiment_dir) / PROJECT_LOCK_NAME
        try:
            project_lock = {
                "file": PROJECT_LOCK_NAME,
                "sha256": hashlib.sha256(candidate.read_bytes()).hexdigest(),
            }
        except OSError:
            project_lock = None
    return {
        "python": platform.python_version(),
        "implementation": platform.python_implementation(),
        "platform": sys.platform,
        "os": f"{platform.system()} {platform.release()}",
        "machine": platform.machine(),
        "packages": (
            {
                "file": PACKAGES_LOCK_NAME,
                "sha256": hashlib.sha256(lock).hexdigest(),
                "n": lock.count(b"\n"),
                "what": WHAT,
            }
            if lock is not None
            else {"file": None, "not_read": not_read or "not listed"}
        ),
        "project_lock": project_lock,
    }
