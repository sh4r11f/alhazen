"""The dashboard's library: every copy in its owner's library, downloaded on demand.

The page lists the copies a person keeps on an Experiment Platform host or in Mana
(``alhazen library connect`` stores where; platform_client.library holds the protocol
and the disk rules). A copy that is not on this machine shows as not downloaded; running it
needs a download first: fetch its current revision, write it to ``<copies>/<copy id>``,
build its environment from its lock file with uv, and register it like any experiment, so
its Run, Data and History pages are the usual ones.

Before anything is downloaded the disk is checked (platform_client.library.write_copy):
a folder already at the revision is used as it is, and a folder holding another revision
and session data is never overwritten unasked. Copies already on disk with data and a
built environment are registered when the library is refreshed, so their data shows.

The decision this module hides is how a download runs beside the page: one background job
per copy, its stage and outcome kept in memory for the page to poll, its uv output in
``<state>/library/logs/<id>.log``. The list itself is read in the background too: the first
time the page asks after a connection appears or changes (``library.json`` written while the
dashboard runs, as Mana's kit does when it joins an open dashboard), so the page never has to
know that a refresh is due, and a failure is kept for the page to show.

Every registered experiment also gets its place in the library (``local`` in the page's
answer): ``local`` (only on this machine), ``library`` (a copy in the account, listed for
its owner only or not listed), ``shared`` (listed for people the owner chose) or
``published`` (on the marketplace), read from the copies the platform lists (a downloaded
copy by the marker in its folder, an uploaded one by its key, outgoing.experiment_key).
An experiment only on this machine can be uploaded (:meth:`Library.upload`): its last
commit, or its files with uncommitted changes when the person asks, become a copy and a
private listing in the account; uploading again adds a version to the same listing. That
needs a platform that says it takes uploads (``library.upload`` in its answer); Mana's
library service does not yet, and the page says so.

When the dashboard closes it tells the platform (:meth:`Library.report_closed`): which
machine, which alhazen, and the sessions run since it started. That is best effort with a
short deadline; a platform that cannot be reached never holds the shutdown up.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from alhazen.devices.vpixx import VPIXX_ARCHIVE_DIR, vpixx_archive
from alhazen.platform_client import library, outgoing
from alhazen.platform_client.library import (
    CopyConflict,
    LibraryClient,
    LibraryError,
    LibrarySource,
)
from alhazen.platform_client.safety import is_id

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - exercised on the 3.10 CI job
    import tomli as tomllib

# A copy's environment build is the slow part (PsychoPy and its wheels); past this the
# job is reported failed and uv is stopped.
SYNC_TIMEOUT_S = 1800
# Installing pypixxlib from its local archive (a small pure-Python package).
SDK_TIMEOUT_S = 300
# A failed background read of the list is tried again when the page next asks, at most
# this often (the Refresh button asks at once).
RETRY_S = 60
# How long a remote page's request waits for the first read of the library (seconds).
FIRST_READ_S = 10.0
# How old the list may be for a remote page, which must stop seeing a copy taken out of the
# library: older than this, it is read again.
REMOTE_READ_S = 60
# How long a closing dashboard waits for the platform to take its report.
REPORT_TIMEOUT_S = 5.0
# How long an upload may take to reach the platform (a large experiment on a slow link).
UPLOAD_TIMEOUT_S = 600.0
# The line a session ends its console with (session/runner.py, _log_session_end).
# The first parenthesis holds the counts (a FAILED line's exception text follows it).
SESSION_END = re.compile(r"session end: (\w+)[^\n(]*\(([^()\n]*)\)")
OUTCOME_COUNT = re.compile(r"([A-Za-z0-9_.-]+) (\d+)")
STAGES = ("checking", "fetching", "writing", "building", "registering")


def find_uv() -> str | None:
    """The uv executable: the one running this dashboard under ``uv run`` (it sets UV),
    else on PATH, else where its installer puts it."""
    candidates = [os.environ.get("UV"), shutil.which("uv")]
    home = Path.home()
    candidates += [
        str(home / ".local" / "bin" / "uv"),
        str(home / ".local" / "bin" / "uv.exe"),
        str(home / ".cargo" / "bin" / "uv"),
    ]
    for c in candidates:
        if c and Path(c).is_file():
            return c
    return None


def declared_extras(root: Path, wanted: tuple[str, ...]) -> list[str]:
    """The extras in ``wanted`` that the experiment declares (an experiment without a
    psychopy extra syncs without it rather than failing). PsychoPy is a core dependency of
    alhazen from 3.8.15, so the extra matters only to copies pinned earlier, which all declare
    it; a newer experiment may leave it out."""
    try:
        project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return []
    declared = (project.get("project") or {}).get("optional-dependencies") or {}
    return [x for x in wanted if x in declared]


def default_sync(root: Path, extras: list[str], log: Path) -> None:
    """``uv sync --locked`` in the copy's folder, into its own ``.venv``, then pypixxlib
    from VPixx's Software Tools when this machine has it (install_vpixx_sdk)."""
    uv = find_uv()
    if uv is None:
        raise LibraryError(
            "uv is needed to build the experiment's environment and was not found. Install it "
            "(https://docs.astral.sh/uv/) and download again."
        )
    command = [uv, "sync", "--locked", *[a for x in extras for a in ("--extra", x)]]
    env = {
        k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT")
    }
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("ab") as out:
        out.write(f"\n$ {' '.join(command[1:])}  (in {root})\n".encode())
        out.flush()
        try:
            done = subprocess.run(
                command,
                cwd=root,
                env=env,
                stdout=out,
                stderr=subprocess.STDOUT,
                timeout=SYNC_TIMEOUT_S,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise LibraryError(
                f"Building the environment took longer than {SYNC_TIMEOUT_S // 60} min"
            ) from None
    if done.returncode != 0:
        tail = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-6:]
        raise LibraryError("Building the environment failed: " + " / ".join(tail))
    install_vpixx_sdk(uv, root / ".venv", env, log)


def install_vpixx_sdk(
    uv: str,
    venv: Path,
    env: dict[str, str],
    log: Path,
    directory: Path | None = None,
) -> bool:
    """Install pypixxlib into ``venv`` from the archive VPixx's Software Tools left on
    this machine, when there is one. Returns whether it was installed.

    pypixxlib is not on PyPI, so no uv.lock names it, and ``uv sync --locked`` builds an
    environment without it (and removes it from one that had it). On a VPixx rig every
    session that opens the TRACKPixx3, a DATAPixx3 reward gate or DATAPixx3 sync lines
    then failed with "pypixxlib is not installed". Software Tools on the machine is the
    sign that it is a VPixx machine, so the SDK is installed whenever its archive is
    there. A failure is written to the build log and does not fail the download: an
    experiment that drives no VPixx device runs without it, and one that does says
    exactly how to install it when it opens the device.
    """
    archive = vpixx_archive(VPIXX_ARCHIVE_DIR if directory is None else directory)
    if archive is None:
        return False
    command = [uv, "pip", "install", "--python", str(venv), str(archive)]
    with log.open("ab") as out:
        out.write(f"\n$ {' '.join(command[1:])}  (VPixx SDK, not on PyPI)\n".encode())
        out.flush()
        try:
            done = subprocess.run(
                command,
                env=env,
                stdout=out,
                stderr=subprocess.STDOUT,
                timeout=SDK_TIMEOUT_S,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            out.write(f"pypixxlib was not installed: {error}\n".encode())
            return False
        if done.returncode != 0:
            out.write(f"pypixxlib was not installed (uv exited {done.returncode})\n".encode())
            return False
    return True


Sync = Callable[[Path, list[str], Path], None]


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


class Library:
    """The library of one dashboard workspace. ``client`` and ``sync`` are replaceable
    (tests pass fakes); by default they follow ``library.json`` and run uv."""

    def __init__(
        self,
        workspace: Any,
        *,
        client_factory: Callable[[LibrarySource], LibraryClient] = LibraryClient,
        sync: Sync = default_sync,
    ) -> None:
        self.workspace = workspace
        self.directory = Path(workspace.directory)
        self._client_factory = client_factory
        self._sync = sync
        self._lock = threading.RLock()
        self._forks: dict[str, dict[str, Any]] = {}
        self._fetched: float | None = None
        self._error: str | None = None
        self._jobs: dict[str, dict[str, Any]] = {}
        self._threads: list[threading.Thread] = []
        # Which connection the list belongs to, whether a background read is under way and
        # when the last one was tried; the run jobs every connection seen so far named.
        self._seen: str | None = None
        self._refreshing = 0
        self._tried: float | None = None
        self._run_jobs: dict[str, None] = {}
        # What the platform lets this dashboard do besides reading (its ``library`` answer),
        # the upload job of each experiment, and each folder's experiment key (git is asked
        # once per folder; a refresh asks again).
        self._caps: dict[str, Any] = {}
        self._uploads: dict[str, dict[str, Any]] = {}
        self._keys: dict[str, str] = {}
        # Copies on disk the list did not name and was read again for (remote_view).
        self._asked_for: set[str] = set()

    # ------------------------------------------------------------------ reading
    def source(self) -> LibrarySource | None:
        return library.load_source(self.directory)

    def get(self) -> dict[str, Any]:
        """What the page shows: the connection, every copy with its disk state, jobs."""
        try:
            source = self.source()
        except LibraryError as error:
            return {"configured": True, "error": str(error), "items": []}
        if source is None:
            return {"configured": False, "items": []}
        due = self._due(source)
        # Read the state before a background read starts, so the answer that starts one
        # says so: read after, a fast read could already have finished and this answer
        # would report neither the dropped list nor the read it started.
        with self._lock:
            forks = dict(self._forks)
            jobs = {k: dict(v) for k, v in self._jobs.items()}
            fetched, problem = self._fetched, self._error
            refreshing = self._refreshing > 0 or due
        if due:
            self._refresh_in_background()
        registered = {str(Path(p["path"]).resolve()): p["id"] for p in self.workspace.projects}
        items = [
            self._item(source, fid, fork, registered, jobs.get(fid)) for fid, fork in forks.items()
        ]
        items.sort(key=lambda x: (-(x["updatedAt"] or 0), x["title"].lower()))
        with self._lock:
            caps, uploads = dict(self._caps), {k: dict(v) for k, v in self._uploads.items()}
        places = self._places(source, forks, caps) if fetched is not None else {}
        # A copy uploaded from a folder registered here is that experiment: it is on this
        # machine already (not "not downloaded"), and opening it opens the folder.
        from_here = {p["copy"]: pid for pid, p in places.items() if p.get("via") == "upload"}
        for item in items:
            if item["id"] in from_here:
                item.update(project=from_here[item["id"]], uploaded=True)
        return {
            "upload": self._upload_offer(fetched, caps),
            "local": places,
            "uploads": uploads,
            "configured": True,
            "source": {
                "label": source.label,
                "origin": source.origin,
                "copies": str(source.copies_dir),
                "expires": source.expires,
            },
            "fetched": fetched,
            "error": problem,
            "refreshing": refreshing,
            "items": items,
        }

    def read_state(self) -> dict[str, Any]:
        """When the copies were last read from the platform (seconds, None before the first
        read of this connection) and why the last read failed, without reading anything."""
        with self._lock:
            return {"fetched": self._fetched, "error": self._error}

    def remote_view(self, wait: float = FIRST_READ_S) -> dict[str, Any]:
        """What a remote page may see of this machine's experiments: ``projects``, the ids of
        those in the connected library (downloaded from it, or uploaded to it from here), and
        ``connected`` and ``problem``, why none can be told. Until the list has been read
        nothing is known to be in it, so its first read is waited for."""
        try:
            source = self.source()
        except LibraryError as error:
            return {"connected": True, "problem": str(error), "projects": set()}
        if source is None:
            return {"connected": False, "problem": None, "projects": set()}
        if self._due(source):
            self._refresh_in_background()
        until = time.monotonic() + wait
        while True:
            with self._lock:
                forks, fetched, problem = self._forks, self._fetched, self._error
                reading = self._refreshing > 0
            if fetched is not None or not reading or time.monotonic() > until:
                break
            time.sleep(0.02)
        if fetched is None:
            problem = problem or "Your library is still being read."
            return {"connected": True, "problem": problem, "projects": set()}
        ids, unlisted = self._in_library(source, forks)
        if time.time() - fetched > REMOTE_READ_S and self._may_retry():
            self._refresh_in_background()
        self._read_again_for(unlisted)
        return {"connected": True, "problem": None, "projects": ids}

    def _in_library(
        self, source: LibrarySource, forks: dict[str, dict[str, Any]]
    ) -> tuple[set[str], set[str]]:
        """The registered experiments that are in the library, and the copies registered here
        that the list does not name."""
        uploaded = _uploaded(forks)
        ids: set[str] = set()
        unlisted: set[str] = set()
        for project in list(self.workspace.projects):
            root = Path(str(project.get("path") or ""))
            copy = (library.read_marker(root) or {}).get("id")
            copy = copy if isinstance(copy, str) else None
            if copy in forks or (uploaded and self._key(source, root) in uploaded):
                ids.add(project["id"])
            elif copy is not None:
                unlisted.add(copy)
        return ids, unlisted

    def _read_again_for(self, unlisted: set[str]) -> None:
        """Read the list again for a copy it does not name: one put on this machine since the
        last read. Once for each copy: one still not named after that has left the library."""
        with self._lock:
            if self._refreshing or not unlisted - self._asked_for:
                return
        if not self._may_retry():
            return
        with self._lock:
            self._asked_for |= unlisted
        self._refresh_in_background()

    def _may_retry(self) -> bool:
        """False for RETRY_S after a read that failed."""
        with self._lock:
            failed, tried = self._error is not None, self._tried
        return not failed or tried is None or time.monotonic() - tried >= RETRY_S

    def registered(self, copy_id: Any) -> bool:
        """Whether the folder copy ``copy_id`` is downloaded to is registered already, so a
        download updates an experiment and adds none."""
        source = self.source()
        if source is None or not is_id(copy_id):
            return False
        root = source.copy_dir(copy_id).resolve()
        return any(Path(p["path"]).resolve() == root for p in list(self.workspace.projects))

    def _due(self, source: LibrarySource) -> bool:
        """Note the connection the page sees; True when its list should be read now: a
        connection not read yet (new, or changed since: the old list is dropped), or a
        failed read older than RETRY_S."""
        with self._lock:
            for job in source.run_jobs:
                self._run_jobs.setdefault(job, None)
            if source.fingerprint != self._seen:
                if self._seen is not None:
                    self._forks, self._fetched, self._error = {}, None, None
                self._seen, self._tried = source.fingerprint, None
                self._asked_for = set()
            if self._refreshing:
                return False
            if self._tried is None:
                return True
            return self._fetched is None and time.monotonic() - self._tried > RETRY_S

    def _refresh_in_background(self) -> None:
        with self._lock:
            if self._refreshing:
                return
            # Counted before the thread starts, so the answer that started it says so.
            self._refreshing += 1
            self._tried = time.monotonic()

        def work() -> None:
            # Any failure is kept in _error by refresh, for the page to show.
            with contextlib.suppress(Exception):
                self.refresh(counted=True)

        thread = threading.Thread(target=work, daemon=True, name="library-refresh")
        self._threads.append(thread)
        thread.start()

    def _item(
        self,
        source: LibrarySource,
        fork_id: str,
        fork: dict[str, Any],
        registered: dict[str, str],
        job: dict[str, Any] | None,
    ) -> dict[str, Any]:
        head = fork.get("head") if isinstance(fork.get("head"), dict) else None
        root = source.copy_dir(fork_id)
        disk = library.inspect_copy(root, head.get("id") if head else None)
        origin = fork.get("origin") or {}
        return {
            "id": fork_id,
            "title": str(fork.get("title") or fork_id),
            "from": None if origin.get("scratch") else origin.get("title"),
            "by": origin.get("publisherName") or None,
            "revision": head.get("id") if head else None,
            "downloadable": bool(head and head.get("path")),
            "updatedAt": fork.get("updatedAt"),
            "project": registered.get(str(root.resolve())),
            "disk": disk.as_json(),
            "job": job,
        }

    # ------------------------------------------------------------------ refreshing
    def refresh(self, *, counted: bool = False) -> dict[str, Any]:
        """Ask the platform for the copies again, then register copies already on disk
        that hold data and have an environment (so their data shows). Any failure is kept
        for the page (``error``) as well as raised."""
        if not counted:
            with self._lock:
                self._refreshing += 1
                self._tried = time.monotonic()
        try:
            self._refresh()
        finally:
            with self._lock:
                self._refreshing -= 1
        return self.get()

    def _refresh(self) -> None:
        try:
            source = self.source()
            if source is None:
                raise LibraryError("No library is connected (alhazen library connect)")
            with self._lock:
                for job in source.run_jobs:
                    self._run_jobs.setdefault(job, None)
            forks, caps = _read(self._client_factory(source))
        except LibraryError as error:
            with self._lock:
                self._error, self._asked_for = str(error), set()
            raise
        except Exception as error:  # noqa: BLE001 - the page must hear of every failure
            message = f"The library could not be read: {error}"
            with self._lock:
                self._error, self._asked_for = message, set()
            raise LibraryError(message) from error
        self._accept(source, forks, caps)

    def _accept(
        self,
        source: LibrarySource,
        forks: dict[str, dict[str, Any]],
        caps: dict[str, Any] | None = None,
    ) -> None:
        """Keep ``forks`` as the list of ``source`` (and ``caps``, what else it offers),
        and register copies already on disk that hold data and have an environment."""
        with self._lock:
            self._forks, self._fetched, self._error = forks, time.time(), None
            self._caps = dict(caps or {})
            self._keys = {}  # a folder may have moved to another repository meanwhile
            self._seen = source.fingerprint
        registered = {str(Path(p["path"]).resolve()) for p in self.workspace.projects}
        for fork_id, fork in forks.items():
            root = source.copy_dir(fork_id)
            if str(root.resolve()) in registered:
                continue
            head = fork.get("head") if isinstance(fork.get("head"), dict) else {}
            disk = library.inspect_copy(root, (head or {}).get("id"))
            if disk.state != "absent" and disk.environment and disk.data.sessions:
                try:
                    self.workspace.add(str(root))
                except (ValueError, OSError) as error:
                    with self._lock:
                        self._jobs[fork_id] = {
                            "status": "failed",
                            "stage": "registering",
                            "message": f"Could not register the copy on disk: {error}",
                            "at": time.time(),
                        }

    # ------------------------------------------------------------------ uploading
    def _upload_offer(self, fetched: float | None, caps: dict[str, Any]) -> dict[str, Any]:
        """Whether the page may offer Upload, and why not when it may not."""
        if fetched is None:
            return {"available": False, "reason": "The library has not been read yet."}
        if not caps.get("upload"):
            return {
                "available": False,
                "reason": "Not available with this library: its platform does not take "
                "uploads from a dashboard yet.",
            }
        return {"available": True, "reason": "", "maxBytes": caps.get("maxUploadBytes")}

    def _key(self, source: LibrarySource, root: Path) -> str:
        path = str(root)
        with self._lock:
            known = self._keys.get(path)
        if known is None:
            known = outgoing.experiment_key(
                root, outgoing.git_place(root), source.machine or platform.node()
            )
            with self._lock:
                self._keys[path] = known
        return known

    def _places(
        self, source: LibrarySource, forks: dict[str, dict[str, Any]], caps: dict[str, Any]
    ) -> dict[str, dict[str, Any]]:
        """Where each registered experiment is in the library, by project id: ``state``
        (local, library, shared, published), the copy (``copy``, ``via`` download or
        upload), its listing's ``version`` and a ``link`` to it on the platform."""
        uploaded = _uploaded(forks)
        out: dict[str, dict[str, Any]] = {}
        for project in list(self.workspace.projects):
            root = Path(str(project.get("path") or ""))
            marker = library.read_marker(root)
            fid: str | None = None
            via: str | None = None
            if marker and marker.get("id") in forks:
                fid, via = str(marker["id"]), "download"
            else:
                found = uploaded.get(self._key(source, root))
                if found is not None:
                    fid, via = found, "upload"
            if fid is None:
                out[project["id"]] = {"state": "local"}
                continue
            shown = forks[fid].get("listing")
            listing: dict[str, Any] = shown if isinstance(shown, dict) else {}
            visibility = listing.get("visibility")
            state = {"public": "published", "people": "shared"}.get(str(visibility), "library")
            out[project["id"]] = {
                "state": state,
                "copy": fid,
                "via": via,
                "title": str(forks[fid].get("title") or fid),
                "listed": visibility in ("private", "people", "public"),
                "version": listing.get("version") or None,
                "link": self._link(source, caps, fid, listing.get("key")),
            }
        return out

    @staticmethod
    def _link(
        source: LibrarySource, caps: dict[str, Any], fork_id: str, listing_key: Any
    ) -> str | None:
        """The listing's (else the copy's) page on the platform, when the platform says its
        pages can be linked (a Mana address carries a credential in its path). A local
        platform's link carries its token in the fragment, as `alhazen platform local`
        prints it: the fragment never leaves the browser."""
        if not caps.get("links"):
            return None
        if isinstance(listing_key, str) and listing_key:
            query = urllib.parse.urlencode({"ehv": "exp", "ehid": listing_key})
        else:
            query = urllib.parse.urlencode({"ehv": "fork", "ehid": fork_id})
        fragment = (
            "#" + urllib.parse.urlencode({"token": source.token})
            if source.auth == "alhazen-token"
            else ""
        )
        return f"{source.url}/?{query}{fragment}"

    def _project(self, project_id: str) -> dict[str, Any]:
        for project in self.workspace.projects:
            if project["id"] == project_id:
                return dict(project)
        raise ValueError("Experiment is not registered")

    def upload_preview(self, project_id: str, include_uncommitted: bool = False) -> dict[str, Any]:
        """What an upload of the experiment would send (outgoing.Snapshot.as_json), with
        whether it fits (``tooLarge``, ``maxBytes``, ``archiveBytes``)."""
        project = self._project(project_id)
        source = self.source()
        try:
            snap = outgoing.snapshot(
                Path(project["path"]),
                include_uncommitted=include_uncommitted,
                machine=(source.machine if source else None) or "",
            )
        except outgoing.SnapshotError as error:
            return {"error": str(error)}
        size = len(snap.archive())
        with self._lock:
            limit = self._caps.get("maxUploadBytes")
        out = snap.as_json()
        out.update(
            archiveBytes=size,
            maxBytes=limit,
            tooLarge=bool(isinstance(limit, int) and size > limit),
        )
        return out

    def upload(self, project_id: str, include_uncommitted: bool = False) -> dict[str, Any]:
        """Start (in the background) uploading the experiment to the connected library.
        Returns its job; the page follows it in ``uploads``."""
        project = self._project(project_id)
        source = self.source()
        if source is None:
            raise LibraryError("No library is connected (alhazen library connect)")
        with self._lock:
            if not self._caps.get("upload"):
                raise LibraryError(
                    f"Uploading is not available with {source.label}: its platform does not "
                    "take uploads from a dashboard yet"
                )
            running = self._uploads.get(project_id)
            if running and running.get("status") == "running":
                raise LibraryError("That experiment is already being uploaded")
            job = {"status": "running", "stage": "packing", "message": "", "at": time.time()}
            self._uploads[project_id] = job
        thread = threading.Thread(
            target=self._send_upload,
            args=(source, project, bool(include_uncommitted)),
            daemon=True,
            name=f"library-upload-{project_id}",
        )
        self._threads.append(thread)
        thread.start()
        return dict(job)

    def _upload_stage(self, project_id: str, **fields: Any) -> None:
        with self._lock:
            self._uploads[project_id] = {
                **self._uploads.get(project_id, {}),
                **fields,
                "at": time.time(),
            }

    def _send_upload(
        self, source: LibrarySource, project: dict[str, Any], include_uncommitted: bool
    ) -> None:
        pid = project["id"]
        try:
            # ``machine`` only seeds the experiment key (a hash, computed here); no machine or
            # host name is sent: the platform names the machine from its token's record.
            snap = outgoing.snapshot(
                Path(project["path"]),
                include_uncommitted=include_uncommitted,
                machine=source.machine or "",
            )
            archive = snap.archive()
            with self._lock:
                limit = self._caps.get("maxUploadBytes")
            if isinstance(limit, int) and len(archive) > limit:
                raise LibraryError(
                    f"The experiment's files come to {len(archive) / 1e6:.1f} MB; "
                    f"{source.label} takes at most {limit / 1e6:.0f} MB"
                )
            self._upload_stage(pid, stage="sending")
            client = self._client_factory(source)
            if hasattr(client, "timeout"):
                client.timeout = UPLOAD_TIMEOUT_S
            answer = client.upload(
                archive,
                {
                    "key": snap.key,
                    "title": str(project.get("title") or project.get("name") or "Experiment"),
                    "kind": snap.kind,
                    "commit": snap.commit,
                    "dirty": str(len(snap.changes)),
                },
            )
        except (outgoing.SnapshotError, LibraryError, OSError, ValueError) as error:
            self._upload_stage(pid, status="failed", message=str(error))
            return
        except Exception as error:  # noqa: BLE001 - a background job must report every failure
            self._upload_stage(pid, status="failed", message=f"Unexpected error: {error!r}")
            raise
        version = answer.get("version") or ""
        words = {
            "created": f"Uploaded to {source.label} as v{version}. Only you can see it.",
            "updated": f"Uploaded a new version, v{version}.",
            "unchanged": f"Already in {source.label}: the files are the same as v{version}.",
            # A listing shared or published on the platform changes only when its owner
            # publishes there (uploads.py): the upload is a new revision of the copy.
            "uploaded": (
                f"Uploaded v{version}; publish to update. Your listing on {source.label} is "
                f"shared, so it keeps showing v{answer.get('listed') or 'the published version'} "
                "until you publish this version there."
            ),
        }.get(str(answer.get("status")), f"Uploaded to {source.label}.")
        withheld = answer.get("withheld") or []
        # The list now holds the new copy, so the experiment's place changes. Read before
        # the upload is said to be done: the page stops asking once it is.
        with contextlib.suppress(LibraryError):
            self.refresh()
        self._upload_stage(
            pid,
            status="done",
            stage="done",
            message=words,
            copy=answer.get("id"),
            version=version,
            kind=snap.kind,
            withheld=(
                [{"path": p, "reason": r} for p, r in snap.withheld]
                + [w for w in withheld if isinstance(w, dict)]
            )[:50],
        )

    # ------------------------------------------------------------------ connecting
    def connect(self, url: str, token: str, label: str | None = None) -> dict[str, Any]:
        """Connect to a library from the page: the platform's address and a machine token
        (or a local platform's ``#token=`` link). The connection is checked by listing the
        copies before it is saved, so a wrong token never replaces a working connection."""
        if not isinstance(url, str) or not url.strip():
            raise LibraryError("Give the platform's address")
        current = None
        try:
            current = self.source()
        except LibraryError:
            current = None  # an unreadable file is replaced by the new connection
        fields: dict[str, Any] = {"label": (label or "").strip()[:60] or "Library"}
        if current is not None:
            fields.update(copies=current.copies, extras=current.extras, machine=current.machine)
        source = LibrarySource.from_url(url, (token or "").strip() or None, **fields)
        forks, caps = _read(self._client_factory(source))
        library.save_source(self.directory, source)
        self._accept(source, forks, caps)
        with self._lock:
            self._tried = time.monotonic()
        return self.get()

    # ------------------------------------------------------------------ the AI assistant
    def ai_status(self) -> dict[str, Any]:
        """What the page's AI panel needs before it offers a prompt box: ``{available,
        reason, provider, model, platform}``. Never raises: every way the assistant can be
        unavailable (no library, a platform without it, no key saved, unreachable) is a
        reason the page shows."""
        try:
            source = self.source()
        except LibraryError as error:
            return {"available": False, "reason": str(error)}
        if source is None:
            return {
                "available": False,
                "reason": "Connect your library on the Experiments page: the assistant uses the "
                "AI key saved in your platform account.",
            }
        try:
            status = self._client_factory(source).ai_status()
        except LibraryError as error:
            return {"available": False, "reason": str(error), "platform": source.label}
        if not status.get("ready"):
            return {
                "available": False,
                "reason": f"No AI provider key is saved in your {source.label} account yet. "
                "Add one under Account > AI providers on the platform.",
                "platform": source.label,
            }
        return {
            "available": True,
            "reason": "",
            "provider": str(status.get("provider", "")),
            "model": str(status.get("model", "")),
            "platform": source.label,
        }

    def ai_chat(self, messages: Any, context: Any) -> dict[str, Any]:
        """Relay one exchange of the support chat to the platform. The platform bounds
        and answers it; a refusal comes back as a LibraryError with its message."""
        if not isinstance(messages, list) or not all(
            isinstance(m, dict)
            and isinstance(m.get("text"), str)
            and m.get("role") in ("user", "assistant")
            for m in messages
        ):
            raise ValueError("Messages are a list of {role: user|assistant, text}")
        source = self.source()
        if source is None:
            raise LibraryError("No library is connected, so there is no AI key to use")
        clean = [{"role": str(m["role"]), "text": str(m["text"])} for m in messages]
        facts = context if isinstance(context, dict) else {}
        return self._client_factory(source).ai_chat(clean, facts)

    def disconnect(self) -> dict[str, Any]:
        library.forget_source(self.directory)
        with self._lock:
            self._forks, self._fetched, self._error = {}, None, None
            self._seen, self._tried, self._caps = None, None, {}
        return self.get()

    # ------------------------------------------------------------------ closing
    def report_closed(
        self,
        *,
        started: str,
        sessions: list[dict[str, Any]],
        reason: str,
        timeout: float = REPORT_TIMEOUT_S,
    ) -> str:
        """Tell the connected platform this dashboard closed: the machine, its alhazen, when
        it ran, the sessions run meanwhile and the run jobs it served. Never raises and never
        waits much longer than ``timeout``; what happened is returned (empty when no library
        is connected), printed by the caller and appended to ``<state>/library/reports.log``."""
        from alhazen import __version__

        try:
            source = self.source()
        except LibraryError as error:
            return self._log_report(None, f"Not reported: {error}")
        if source is None:
            return ""  # nothing is connected, so there is no one to tell
        with self._lock:
            jobs = list(dict.fromkeys([*self._run_jobs, *source.run_jobs]))
        event = {
            "event": "dashboard-closed",
            # The name the person gave this machine, never its host name (the platform names
            # the machine from its token anyway).
            "machine": source.machine or "this machine",
            "alhazen": __version__,
            "startedAt": started,
            "closedAt": _now(),
            "reason": reason,
            "jobs": jobs,
            "sessions": sessions,
        }
        outcome: list[str] = []

        def send() -> None:
            try:
                client = self._client_factory(source)
                if hasattr(client, "timeout"):
                    client.timeout = timeout
                client.report(event)
                n = len(sessions)
                outcome.append(
                    f"Told {source.label} the dashboard closed "
                    f"({n} session{'' if n == 1 else 's'} since it started)."
                )
            except Exception as error:  # noqa: BLE001 - a report must never stop a shutdown
                outcome.append(f"Could not tell {source.label} the dashboard closed: {error}")

        thread = threading.Thread(target=send, daemon=True, name="library-report")
        thread.start()
        thread.join(timeout + 1)
        message = (
            outcome[0]
            if outcome
            else f"{source.label} did not answer within {timeout:g} s; the report was not sent."
        )
        return self._log_report(event, message)

    def _log_report(self, event: dict[str, Any] | None, message: str) -> str:
        try:
            folder = self.directory / "library"
            folder.mkdir(parents=True, exist_ok=True)
            with (folder / "reports.log").open("a", encoding="utf-8") as out:
                out.write(json.dumps({"at": _now(), "message": message, "event": event}) + "\n")
        except OSError:
            pass  # the message is still printed; the log is a convenience
        return message

    # ------------------------------------------------------------------ downloading
    def download(self, fork_id: str, replace: bool = False) -> dict[str, Any]:
        """Start (in the background) getting copy ``fork_id`` ready to run. Returns its job."""
        source = self.source()
        if source is None:
            raise LibraryError("No library is connected (alhazen library connect)")
        with self._lock:
            fork = self._forks.get(fork_id)
            if fork is None:
                raise LibraryError("That copy is not in the library (refresh the list)")
            running = self._jobs.get(fork_id)
            if running and running.get("status") == "running":
                raise LibraryError("That copy is already being downloaded")
            job = {
                "status": "running",
                "stage": "checking",
                "message": "",
                "at": time.time(),
                "replace": bool(replace),
            }
            self._jobs[fork_id] = job
        thread = threading.Thread(
            target=self._run,
            args=(source, fork_id, dict(fork), replace),
            daemon=True,
            name=f"library-{fork_id}",
        )
        self._threads.append(thread)
        thread.start()
        return dict(job)

    def _stage(self, fork_id: str, **fields: Any) -> None:
        with self._lock:
            self._jobs[fork_id] = {**self._jobs.get(fork_id, {}), **fields, "at": time.time()}

    def _run(
        self, source: LibrarySource, fork_id: str, fork: dict[str, Any], replace: bool
    ) -> None:
        try:
            result = self._prepare(source, fork_id, fork, replace)
        except CopyConflict as conflict:
            self._stage(
                fork_id, status="conflict", message=str(conflict), disk=conflict.state.as_json()
            )
        except (LibraryError, ValueError, OSError) as error:
            self._stage(fork_id, status="failed", message=str(error))
        except Exception as error:  # noqa: BLE001 - a background job must report every failure
            self._stage(fork_id, status="failed", message=f"Unexpected error: {error!r}")
            raise
        else:
            self._stage(fork_id, status="done", stage="done", message=result)

    def _prepare(
        self, source: LibrarySource, fork_id: str, fork: dict[str, Any], replace: bool
    ) -> str:
        head = fork.get("head") if isinstance(fork.get("head"), dict) else None
        if not head or not head.get("path"):
            raise LibraryError("This copy has no revision yet")
        root = source.copy_dir(fork_id)
        disk = library.inspect_copy(root, head["id"])
        action = "unchanged"
        if disk.state != "current":
            self._stage(fork_id, stage="fetching")
            archive = self._client_factory(source).archive(head["path"])
            self._stage(fork_id, stage="writing")
            root.parent.mkdir(parents=True, exist_ok=True)
            action = library.write_copy(
                root,
                archive,
                copy_id=fork_id,
                bundle_id=head["id"],
                title=str(fork.get("title") or fork_id),
                source=source.label,
                replace=replace,
            ).action
        if action in ("written", "updated") or library.environment_python(root) is None:
            self._stage(fork_id, stage="building")
            self._sync(
                root,
                declared_extras(root, source.extras),
                self.directory / "library" / "logs" / f"{fork_id}.log",
            )
        self._stage(fork_id, stage="registering")
        project = self.workspace.add(str(root))
        words = {
            "unchanged": "Already on this machine at this revision",
            "adopted": "The folder already held this revision",
            "written": "Downloaded",
            "updated": "Updated the experiment's files; the data beside them is unchanged",
        }[action]
        return f"{words}. Registered as {project.get('title') or project.get('name')}."

    def close(self, timeout: float = 1.0) -> None:
        for thread in self._threads:
            thread.join(timeout)


def _uploaded(forks: dict[str, dict[str, Any]]) -> dict[str, str]:
    """The copies made by an upload, by the key of the experiment uploaded."""
    found: dict[str, str] = {}
    for copy_id, fork in forks.items():
        upload = (fork.get("origin") or {}).get("upload")
        if isinstance(upload, dict) and isinstance(upload.get("key"), str):
            found[upload["key"]] = copy_id
    return found


def _read(client: Any) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """The copies and what else the platform offers (``LibraryClient.library``); a client
    that only lists copies offers nothing more."""
    if hasattr(client, "library"):
        forks, caps = client.library()
        return forks, caps
    return client.forks(), {}


# ---------------------------------------------------------------------- the closing report
def session_summaries(workspace: Any, since: str) -> list[dict[str, Any]]:
    """The sessions launched from this dashboard since ``since`` (an ISO time), as a closing
    report lists them: experiment, the library copy it is (when it is one), task, mode,
    start, end, how it ended, and the outcome counts its console's last line gives."""
    try:
        start = _parse_time(since)
    except ValueError:
        return []
    with workspace.lock:
        runs = [dict(r) for r in workspace.runs.values()]
    out = []
    for run in sorted(runs, key=lambda r: str(r.get("started") or "")):
        try:
            if _parse_time(str(run.get("started"))) < start:
                continue
        except ValueError:
            continue
        cwd = Path(str(run.get("cwd") or ""))
        marker = library.read_marker(cwd) if run.get("cwd") else None
        status, outcomes = _session_end(
            Path(workspace.directory) / "runs" / str(run.get("id")) / "console.log"
        )
        out.append(
            {
                "experiment": run.get("name"),
                "copy": (marker or {}).get("id"),
                "revision": (marker or {}).get("bundle"),
                "task": run.get("task"),
                "mode": run.get("mode"),
                "startedAt": run.get("started"),
                "endedAt": run.get("finished"),
                "status": run.get("status"),
                "session": status,
                "outcomes": outcomes,
            }
        )
    return out


def _parse_time(text: str) -> float:
    from datetime import datetime

    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def _session_end(console: Path) -> tuple[str | None, dict[str, int]]:
    """How a session's console says it ended (complete, cancelled, FAILED) and its rows'
    outcome counts; (None, {}) for a console without that line."""
    try:
        with console.open("rb") as stream:
            stream.seek(0, 2)
            stream.seek(max(0, stream.tell() - 64 * 1024))
            tail = stream.read().decode("utf-8", errors="replace")
    except OSError:
        return None, {}
    found = list(SESSION_END.finditer(tail))
    if not found:
        return None, {}
    status, counts = found[-1].groups()
    return status, {name: int(n) for name, n in OUTCOME_COUNT.findall(counts)}


# ---------------------------------------------------------------------- the command line
def default_state_dir() -> Path:
    return Path.home() / ".alhazen" / "dashboard"


def add_parser(sub: Any) -> None:
    parser = sub.add_parser("library", help="connect a dashboard to your library on a platform")
    actions = parser.add_subparsers(dest="library_action", required=True)
    connect = actions.add_parser("connect", help="store where the dashboard reads your library")
    connect.add_argument(
        "url", help="the platform's address; a local platform's URL carries #token="
    )
    connect.add_argument(
        "--token",
        default=None,
        help="the machine token the platform's Machines page showed (a shell may keep it in its "
        "history; --token-file or $ALHAZEN_LIBRARY_TOKEN do not)",
    )
    connect.add_argument(
        "--token-file", default=None, help="file holding the token (else $ALHAZEN_LIBRARY_TOKEN)"
    )
    connect.add_argument(
        "--machine", default=None, help="this machine's name in reports (default: its host name)"
    )
    connect.add_argument("--label", default=None, help="the library's name on the page")
    connect.add_argument(
        "--copies", default=None, help="where downloads go (default: ~/alhazen-experiments)"
    )
    connect.add_argument(
        "--extras",
        default="psychopy",
        help="optional dependency groups to install when an experiment declares them, "
        "comma-separated (default: psychopy; empty for none)",
    )
    connect.add_argument("--state-dir", default=None, help="the dashboard's state folder")
    connect.add_argument(
        "--check", action="store_true", help="list the copies once to check the connection"
    )
    show = actions.add_parser("show", help="say which library the dashboard reads")
    show.add_argument("--state-dir", default=None)
    forget = actions.add_parser("disconnect", help="forget the library connection")
    forget.add_argument("--state-dir", default=None)


def run(args: argparse.Namespace) -> int:
    state = Path(args.state_dir).expanduser() if args.state_dir else default_state_dir()
    try:
        if args.library_action == "connect":
            token = args.token
            if args.token_file:
                token = Path(args.token_file).expanduser().read_text(encoding="utf-8").strip()
            token = token or os.environ.get("ALHAZEN_LIBRARY_TOKEN")
            fields: dict[str, Any] = {}
            if args.label:
                fields["label"] = args.label
            if args.machine:
                fields["machine"] = args.machine
            fields["extras"] = tuple(x.strip() for x in args.extras.split(",") if x.strip())
            if args.copies:
                fields["copies"] = Path(args.copies).expanduser().absolute()
            source = LibrarySource.from_url(args.url, token, **fields)
            if args.check:
                count = len(LibraryClient(source).forks())
                print(
                    f"{source.label} at {source.origin}: {count} cop{'y' if count == 1 else 'ies'}"
                )
            path = library.save_source(state, source)
            print(f"Connected: {source.label} at {source.origin} ({path})")
            print(f"Downloads go to {source.copies_dir}")
        elif args.library_action == "show":
            current = library.load_source(state)
            print(
                "No library connected"
                if current is None
                else f"{current.label} at {current.origin}; downloads go to {current.copies_dir}"
            )
        else:
            print("Disconnected" if library.forget_source(state) else "No library was connected")
    except (LibraryError, OSError) as error:
        print(f"LIBRARY: {error}", file=sys.stderr)
        return 1
    return 0
