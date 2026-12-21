"""This machine's upload servers, kept in step with the account's (docs/workspace.md, "Servers").

An upload server is where the Data page uploads sessions to: a name, a protocol (SFTP,
rsync over SSH, or a folder on this machine), a host, a port, a remote base path, a login
user and the credentials it takes (a password, a private key and its passphrase). The
account keeps the list (the platform's Account page, upload_servers.py there); every
machine connected to that account keeps a copy here, which is what uploads use, so they
work offline and with no library connected at all.

**On this machine.** ``upload_servers.json`` in the dashboard's state folder, written
atomically and readable by its owner only (mode 0600, like ``library.json``, which holds
the library's token). Credentials are never written in clear: each is sealed with
AES-256-GCM under a key the operating system's credential store keeps
(credential_vault.py), and opened in memory only to log in. A computer with no such store
keeps none (saving one is refused; the password is typed at each login). A file written
by an alhazen before 3.9.7, which held credentials in clear, is rewritten sealed the first
time it is read, or without them when there is no store. The page never receives a
credential back: it sees that one is saved and may replace or clear it. A server edited
without retyping its password keeps it, unless the edit changes where it logs in (protocol,
host, port or login user): then every credential not typed again is removed, so a saved
password is never sent to a host it was not saved for.

**In step with the account.** A sync (``ServerSync``) runs in the background after every
change here, every few minutes while the dashboard runs, when the Servers page is read and
it is due, and on demand. It reads the account's servers with the machine's token (with
their credentials, which only the owner's machines may read), sends what changed here
(compare-and-set on each server's revision: a change made from an older revision is
refused, never merged) and takes what changed there. When both sides changed the same
server, nothing is overwritten: the page shows both and the person keeps one. A platform
that keeps no upload servers (an alhazen before 3.8.13, or Mana's library service) or no
connection leaves everything here; ``state()`` says which.
"""

from __future__ import annotations

import contextlib
import copy
import json
import os
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from alhazen._atomic import replace_file
from alhazen.cli.credential_vault import CredentialVault, VaultUnavailable
from alhazen.cli.upload_transport import UploadError, UploadSettings, load_settings
from alhazen.platform_client.errors import InvalidRequest
from alhazen.platform_client.library import LibraryError, ServersUnsupported
from alhazen.platform_client.upload_servers import (
    SECRET_FIELDS,
    check_id,
    clean_fields,
    clean_secrets,
    new_id,
)

FILE = "upload_servers.json"
SCHEMA = 1
DUE_S = 60
INTERVAL_S = 300
FIELDS = ("name", "protocol", "host", "port", "basePath", "username", "localPath")
# Where a server logs in: a change to any of these drops the credentials not typed again.
DESTINATION = ("protocol", "host", "port", "username")
REMOVED_NO_STORE = (
    "The saved credentials were removed: this computer has no secure credential store, so "
    "they are not kept here. Type the password when you connect"
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _write_private(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` atomically, readable by its owner only."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            if sys.platform != "win32":
                os.fchmod(stream.fileno(), 0o600)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        replace_file(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _checked(fields: Any) -> dict[str, Any]:
    try:
        return clean_fields(fields)
    except InvalidRequest as error:
        raise ValueError(str(error)) from None


def _secrets_of(body: Any) -> dict[str, str | None]:
    try:
        return clean_secrets(body)
    except InvalidRequest as error:
        raise ValueError(str(error)) from None


class ServerStore:
    """The servers in ``<state folder>/upload_servers.json`` (see the module)."""

    def __init__(self, directory: Path, vault: CredentialVault | None = None) -> None:
        self.directory = Path(directory)
        self.path = self.directory / FILE
        self.lock = threading.RLock()
        self.vault = vault if vault is not None else CredentialVault(self.directory)

    # ------------------------------------------------------------------ the file
    def _empty(self) -> dict[str, Any]:
        return {"schema": SCHEMA, "servers": {}, "default": None, "defaultSync": {}, "deleted": {}}

    def load(self) -> dict[str, Any]:
        with self.lock:
            try:
                text = self.path.read_text(encoding="utf-8")
            except FileNotFoundError:
                return self._migrated()
            try:
                data = json.loads(text)
            except ValueError as error:
                raise UploadError(f"{self.path} cannot be read: {error}") from None
            if not isinstance(data, dict) or data.get("schema") != SCHEMA:
                raise UploadError(f"{self.path} is not a servers file this alhazen can read")
            for key, value in self._empty().items():
                data.setdefault(key, copy.deepcopy(value))
            if self._unseal(data):
                # Credentials in clear from an alhazen before 3.9.7: sealed now, or dropped.
                self.save(data)
            return data

    def _unseal(self, data: dict[str, Any]) -> bool:
        """Open each server's sealed credentials into ``secrets`` (memory only). One that
        cannot be opened stays sealed in ``_unopened``, kept as it is, with the reason in
        ``_secretProblem``. True when the file still held credentials in clear."""
        legacy = False
        for sid, server in data["servers"].items():
            if not isinstance(server, dict):
                continue
            secrets = {
                k: v
                for k, v in (server.get("secrets") or {}).items()
                if k in SECRET_FIELDS and isinstance(v, str) and v
            }
            legacy = legacy or bool(secrets)
            unopened: dict[str, str] = {}
            for key, token in (server.pop("sealed", None) or {}).items():
                if key not in SECRET_FIELDS or key in secrets:
                    continue
                try:
                    secrets[key] = self.vault.reveal(str(sid), key, token)
                except VaultUnavailable as error:
                    unopened[key] = token
                    server["_secretProblem"] = str(error)
            server["secrets"] = secrets
            server["_unopened"] = unopened
        return legacy

    def save(self, data: dict[str, Any]) -> None:
        """Write ``data``: credentials sealed (credential_vault.py), never in clear. Without a
        secure store they are left out, and the server says so (``secretNote``)."""
        with self.lock:
            out = copy.deepcopy(data)
            for sid, server in out["servers"].items():
                secrets = server.pop("secrets", None) or {}
                sealed = dict(server.pop("_unopened", None) or {})
                server.pop("_secretProblem", None)
                dropped = False
                for key, value in secrets.items():
                    if key not in SECRET_FIELDS or not isinstance(value, str) or not value:
                        continue
                    try:
                        sealed[key] = self.vault.seal(str(sid), key, value)
                    except VaultUnavailable:
                        dropped = True
                if dropped:
                    server["secretNote"] = REMOVED_NO_STORE
                    data["servers"][sid]["secretNote"] = REMOVED_NO_STORE
                if sealed:
                    server["sealed"] = sealed
            _write_private(self.path, json.dumps(out, indent=2))

    def _migrated(self) -> dict[str, Any]:
        """No servers file yet: the upload settings of an alhazen before 3.8.13
        (``upload.json``, one destination) become the first server, and the default."""
        data = self._empty()
        try:
            old = load_settings(self.directory)
        except UploadError:
            return data
        if not (old.host or old.local_path):
            return data
        fields = {
            "name": old.label,
            "protocol": old.transport,
            "host": old.host,
            "port": old.port,
            "basePath": old.base_path,
            "username": old.user,
            "localPath": old.local_path,
        }
        try:
            fields = clean_fields(fields)
        except InvalidRequest:
            return data
        sid = new_id()
        data["servers"][sid] = {
            **fields,
            "id": sid,
            "secrets": {},
            "updated": _now(),
            "updatedBy": "this machine",
            "migrated": True,
            "sync": {"revision": None, "dirty": True, "secretsDirty": []},
        }
        data["default"] = sid
        data["defaultSync"] = {"revision": 0, "dirty": True}
        self.save(data)
        return data

    # ------------------------------------------------------------------ reading
    @staticmethod
    def view(server: dict[str, Any]) -> dict[str, Any]:
        """A server as a page sees it: everything but the credentials' text."""
        saved = {**(server.get("_unopened") or {}), **(server.get("secrets") or {})}
        sync = server.get("sync") or {}
        conflict = sync.get("conflict")
        return {
            **{k: server.get(k) for k in ("id", *FIELDS, "updated", "updatedBy")},
            "hasPassword": bool(saved.get("password")),
            "hasPrivateKey": bool(saved.get("privateKey")),
            "hasPassphrase": bool(saved.get("passphrase")),
            "secretProblem": server.get("_secretProblem") or server.get("secretNote"),
            "sync": {
                "revision": sync.get("revision"),
                "dirty": bool(sync.get("dirty")),
                "conflict": (
                    {
                        k: conflict.get(k)
                        for k in ("deleted", *FIELDS, "revision", "updatedBy", "at")
                    }
                    if isinstance(conflict, dict)
                    else None
                ),
            },
        }

    def list(self) -> dict[str, Any]:
        data = self.load()
        servers = sorted(
            data["servers"].values(), key=lambda s: (str(s.get("name", "")).lower(), s["id"])
        )
        default = data.get("default") if data.get("default") in data["servers"] else None
        return {
            "servers": [self.view(s) for s in servers],
            "default": default,
            "credentials": self.vault.describe(),
        }

    def get(self, sid: str) -> dict[str, Any]:
        """One server with its credentials (for a login); UploadError when there is none."""
        server = self.load()["servers"].get(sid)
        if server is None:
            raise UploadError("No such upload server on this machine: choose another")
        return copy.deepcopy(server)

    def chosen(self, sid: str | None) -> dict[str, Any]:
        """The server an upload goes to: ``sid``, else the default; UploadError naming the
        Servers page when none is set up."""
        data = self.load()
        if not data["servers"]:
            raise UploadError(
                "No upload server is set up: add one on the Servers page (it is kept with your "
                "account when a library is connected)"
            )
        if sid:
            return self.get(sid)
        default = data.get("default")
        if default not in data["servers"]:
            raise UploadError("Choose the server to upload to")
        return copy.deepcopy(data["servers"][default])

    @staticmethod
    def settings(server: dict[str, Any]) -> UploadSettings:
        """The transport settings of a server (upload_transport.UploadSettings)."""
        return UploadSettings(
            transport=server["protocol"],
            label=server["name"],
            user=server.get("username") or "",
            host=server.get("host") or "",
            port=int(server.get("port") or 22),
            base_path=server.get("basePath") or "",
            local_path=server.get("localPath") or "",
        )

    # ------------------------------------------------------------------ changing here
    def save_server(self, body: Any) -> str:
        """Add a server (no ``id``) or change one; credentials the body names are set or
        cleared (null or ""), the others kept. Returns its id."""
        if not isinstance(body, dict):
            raise ValueError("Send the server as an object")
        fields = _checked(body)
        changes = _secrets_of(body)
        if any(v is not None for v in changes.values()) and fields["protocol"] == "sftp":
            # Proved before anything is written: the store keeps the key and seals with it
            # (a locked or refusing store says so here rather than dropping the password).
            try:
                for key, value in changes.items():
                    if value is not None:
                        self.vault.seal("check", key, value)
            except VaultUnavailable as error:
                raise ValueError(str(error)) from None
        with self.lock:
            data = self.load()
            sid = body.get("id")
            if sid in (None, ""):
                sid = new_id()
                server: dict[str, Any] = {
                    "id": sid,
                    "secrets": {},
                    "sync": {"revision": None, "dirty": True, "secretsDirty": []},
                }
            else:
                try:
                    check_id(sid)
                except InvalidRequest as error:
                    raise ValueError(str(error)) from None
                if sid not in data["servers"]:
                    raise ValueError("No such upload server on this machine")
                server = data["servers"][sid]
            clash = [
                s
                for s in data["servers"].values()
                if s["id"] != sid and str(s.get("name", "")).lower() == fields["name"].lower()
            ]
            if clash:
                raise ValueError(f"Another server is already called {fields['name']}")
            moved = (
                "id" in server
                and "protocol" in server
                and any(server.get(k) != fields.get(k) for k in DESTINATION)
            )
            server.update(fields)
            secrets = server.setdefault("secrets", {})
            unopened = server.setdefault("_unopened", {})
            sync = server.setdefault("sync", {})
            dirty = set(sync.get("secretsDirty") or [])
            for key, value in changes.items():
                unopened.pop(key, None)
                if value is None:
                    secrets.pop(key, None)
                else:
                    secrets[key] = value
                dirty.add(key)
            if moved or fields["protocol"] != "sftp":
                # A new place to log in (or none): credentials saved for the old one are not
                # carried over unless typed again with the change.
                for key in SECRET_FIELDS:
                    if key in changes and fields["protocol"] == "sftp":
                        continue
                    had = secrets.pop(key, None) is not None
                    had = unopened.pop(key, None) is not None or had
                    if had:
                        dirty.add(key)
            sync.update(dirty=True, secretsDirty=sorted(dirty))
            server.update(updated=_now(), updatedBy="this machine")
            server.pop("migrated", None)
            server.pop("secretNote", None)
            server.pop("_secretProblem", None)
            data["servers"][sid] = server
            if data.get("default") not in data["servers"]:
                data["default"] = sid
                data["defaultSync"] = {**(data.get("defaultSync") or {}), "dirty": True}
            self.save(data)
            return str(sid)

    def delete_server(self, sid: Any) -> None:
        with self.lock:
            data = self.load()
            server = data["servers"].pop(sid, None) if isinstance(sid, str) else None
            if server is None:
                raise ValueError("No such upload server on this machine")
            revision = (server.get("sync") or {}).get("revision")
            if revision:
                data["deleted"][sid] = {"revision": revision, "name": server.get("name")}
            if data.get("default") == sid:
                rest = sorted(data["servers"].values(), key=lambda s: str(s["name"]).lower())
                data["default"] = rest[0]["id"] if rest else None
                data["defaultSync"] = {**(data.get("defaultSync") or {}), "dirty": bool(rest)}
            self.save(data)

    def set_default(self, sid: Any) -> None:
        with self.lock:
            data = self.load()
            if not isinstance(sid, str) or sid not in data["servers"]:
                raise ValueError("No such upload server on this machine")
            data["default"] = sid
            data["defaultSync"] = {**(data.get("defaultSync") or {}), "dirty": True}
            self.save(data)

    def resolve(self, sid: Any, keep: Any) -> None:
        """Settle a conflict: keep this machine's version (sent over the account's at the
        next sync) or the account's (taken here, credentials and all)."""
        if keep not in ("machine", "account"):
            raise ValueError('Keep "machine" or "account"')
        with self.lock:
            data = self.load()
            server = data["servers"].get(sid) if isinstance(sid, str) else None
            conflict = ((server or {}).get("sync") or {}).get("conflict")
            if server is None or not conflict:
                raise ValueError("This server has no conflict to settle")
            if keep == "machine":
                server["sync"] = {
                    "revision": conflict["revision"],
                    "dirty": True,
                    # Every credential is sent again: the account's may differ. A computer
                    # that keeps none sends none, rather than clearing the account's.
                    "secretsDirty": sorted(
                        SECRET_FIELDS if self.vault.available() else server.get("secrets") or {}
                    ),
                }
            elif conflict.get("deleted"):
                del data["servers"][sid]
                if data.get("default") == sid:
                    rest = sorted(data["servers"].values(), key=lambda s: str(s["name"]).lower())
                    data["default"] = rest[0]["id"] if rest else None
            else:
                taken = conflict.get("_full") or {}
                self._take(server, taken)
            self.save(data)

    @staticmethod
    def _take(server: dict[str, Any], p: dict[str, Any]) -> None:
        """Make ``server`` the account's version ``p`` (with its credentials)."""
        for key in FIELDS:
            server[key] = p.get(key)
        secrets: dict[str, str] = {}
        for key in SECRET_FIELDS:
            if isinstance(p.get(key), str) and p.get(key):
                secrets[key] = p[key]
        server["secrets"] = secrets
        server["_unopened"] = {}
        server.pop("_secretProblem", None)
        server.pop("secretNote", None)
        server["updated"] = _now()
        server["updatedBy"] = p.get("updatedBy") or "your account"
        server["sync"] = {"revision": p["revision"], "dirty": False, "secretsDirty": []}


def _status(error: LibraryError) -> int | None:
    return getattr(error, "status", None)


class ServerSync:
    """The sync of this machine's servers with the account (see the module). ``connection``
    gives the library's source and client, or None when no library is connected (the same
    as the rig configs' sync)."""

    def __init__(self, store: ServerStore, connection: Any) -> None:
        self.store = store
        self._connection = connection
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._state: dict[str, Any] = {
            "state": "not-connected",
            "at": None,
            "error": None,
            "platform": None,
            "connected": False,
            "notices": [],
        }
        self._tried: float | None = None
        self._worker: threading.Thread | None = None
        self._again = False
        self._stop = threading.Event()

    def state(self) -> dict[str, Any]:
        with self._state_lock:
            state = dict(self._state)
            # A sync running in the background: what it finds is not in this answer yet,
            # so a page asks again until it is.
            worker = self._worker
            state["syncing"] = self._again or (worker is not None and worker.is_alive())
        if not state["connected"]:
            try:
                connected = self._connection() is not None
            except LibraryError as error:
                return {**state, "state": "error", "error": str(error)}
            state["connected"] = connected
            if connected and state["state"] == "not-connected":
                state["state"] = "not-synced"
        return state

    def _set(self, **fields: Any) -> None:
        with self._state_lock:
            self._state.update(fields)

    def soon(self) -> None:
        with self._state_lock:
            if self._worker is not None and self._worker.is_alive():
                self._again = True
                return

            def work() -> None:
                while True:
                    self.sync()
                    with self._state_lock:
                        if not self._again:
                            return
                        self._again = False

            self._worker = threading.Thread(target=work, daemon=True, name="server-sync")
            self._worker.start()

    def due(self) -> None:
        if self._tried is None or time.monotonic() - self._tried > DUE_S:
            self.soon()

    def start(self, interval: float = INTERVAL_S) -> None:
        def loop() -> None:
            while not self._stop.wait(interval):
                self.sync()

        threading.Thread(target=loop, daemon=True, name="server-sync-timer").start()
        self.soon()

    def close(self) -> None:
        self._stop.set()

    def join(self, timeout: float = 10) -> None:
        worker = self._worker
        if worker is not None:
            worker.join(timeout)

    # ------------------------------------------------------------------ the sync
    def sync(self) -> dict[str, Any]:
        """One sync now; never raises for a platform that cannot be reached or refuses."""
        with self._lock:
            self._tried = time.monotonic()
            try:
                found = self._connection()
            except LibraryError as error:
                self._set(state="error", error=str(error), connected=False, at=_now())
                return self.state()
            if found is None:
                self._set(state="not-connected", error=None, connected=False, platform=None)
                return self.state()
            source, client = found
            self._set(connected=True, platform=getattr(source, "label", None))
            try:
                notices = self._round(client)
            except ServersUnsupported as error:
                self._set(state="unsupported", error=str(error), at=_now(), notices=[])
            except LibraryError as error:
                self._set(state="offline", error=str(error), at=_now())
            except (OSError, ValueError, UploadError) as error:
                self._set(
                    state="error", error=f"The servers could not be synced: {error}", at=_now()
                )
            else:
                self._set(state="synced", error=None, at=_now(), notices=notices)
            return self.state()

    def _round(self, client: Any) -> list[str]:
        answer = client.upload_servers()
        platform = {
            s["id"]: s
            for s in answer.get("servers") or []
            if isinstance(s, dict) and isinstance(s.get("id"), str)
        }
        notices: list[str] = []
        with self.store.lock:
            data = self.store.load()
            # Deletions made here.
            for sid, gone in list(data["deleted"].items()):
                p = platform.get(sid)
                if p is None or p.get("deleted"):
                    del data["deleted"][sid]
                    continue
                if p["revision"] != gone.get("revision"):
                    # Changed there after it was deleted here: the account's version stays
                    # and comes back here; the deletion is dropped.
                    del data["deleted"][sid]
                    data["servers"][sid] = {"id": sid, "sync": {}}
                    ServerStore._take(data["servers"][sid], p)
                    notices.append(
                        f"{p['name']} was changed on your account after it was deleted here, "
                        "so it was kept"
                    )
                    continue
                try:
                    client.upload_server_delete(sid, gone["revision"])
                except LibraryError as error:
                    if _status(error) == 404:
                        del data["deleted"][sid]
                        continue
                    if _status(error) != 409:
                        raise
                    continue  # changed meanwhile: settled at the next round
                del data["deleted"][sid]
            # Servers here.
            for sid, server in list(data["servers"].items()):
                sync = server.setdefault("sync", {})
                p = platform.get(sid)
                if sync.get("conflict"):
                    # Waits for the person; refreshed when the account moved again.
                    if p is not None and p.get("revision") != sync["conflict"].get("revision"):
                        sync["conflict"] = self._conflict(p)
                    continue
                if sync.get("dirty"):
                    self._push(client, server, p, notices)
                    continue
                if p is None:
                    if sync.get("revision"):
                        # The account no longer has it (a new store): sent again.
                        sync.update(revision=None, dirty=True, secretsDirty=list(SECRET_FIELDS))
                        self._push(client, server, None, notices)
                    continue
                if p.get("deleted"):
                    del data["servers"][sid]
                    notices.append(f"{server.get('name')} was deleted on your account")
                    continue
                if p["revision"] != sync.get("revision"):
                    ServerStore._take(server, p)
                if p.get("secretProblem"):
                    notices.append(f"{p['name']}: {p['secretProblem']}")
            # Servers made there.
            for sid, p in platform.items():
                if p.get("deleted") or sid in data["servers"] or sid in data["deleted"]:
                    continue
                data["servers"][sid] = {"id": sid, "sync": {}}
                ServerStore._take(data["servers"][sid], p)
            self._default(client, data, answer)
            self.store.save(data)
        return notices

    @staticmethod
    def _conflict(p: dict[str, Any] | None) -> dict[str, Any]:
        if p is None or p.get("deleted"):
            return {
                "deleted": True,
                "revision": (p or {}).get("revision", 0),
                "updatedBy": (p or {}).get("updatedBy"),
                "at": _now(),
            }
        return {
            **{k: p.get(k) for k in FIELDS},
            "deleted": False,
            "revision": p["revision"],
            "updatedBy": p.get("updatedBy"),
            "at": _now(),
            # The account's version whole, credentials included, for Keep the account's.
            "_full": p,
        }

    def _push(
        self,
        client: Any,
        server: dict[str, Any],
        p: dict[str, Any] | None,
        notices: list[str],
    ) -> None:
        sync = server["sync"]
        base = sync.get("revision") or 0
        if base == 0 and p is not None:
            # Never agreed with the account, yet it has this id (deleted there, or made
            # twice): the same settings are simply agreed; otherwise a conflict.
            same_secrets = not sync.get("secretsDirty") or all(
                (p.get(k) or None) == ((server.get("secrets") or {}).get(k) or None)
                for k in SECRET_FIELDS
            )
            if (
                not p.get("deleted")
                and all(p.get(k) == server.get(k) for k in FIELDS)
                and same_secrets
            ):
                sync.update(revision=p["revision"], dirty=False, secretsDirty=[])
                return
            if p.get("deleted"):
                base = p["revision"]
        body: dict[str, Any] = {k: server.get(k) for k in FIELDS}
        body["base"] = base
        secrets = server.get("secrets") or {}
        unopened = server.get("_unopened") or {}
        names = SECRET_FIELDS if not sync.get("revision") else sync.get("secretsDirty") or []
        for key in names:
            if key in unopened and key not in secrets:
                continue  # sealed here but not openable now: the account's copy is kept
            body[key] = secrets.get(key)
        try:
            answer = client.upload_server_put(server["id"], body)
        except LibraryError as error:
            if _status(error) != 409:
                raise
            sync["conflict"] = self._conflict(p)
            notices.append(
                f"{server.get('name')} was changed here and on your account: choose which to keep"
            )
            return
        saved = answer.get("server") or {}
        sync.update(revision=saved.get("revision"), dirty=False, secretsDirty=[], conflict=None)

    def _default(self, client: Any, data: dict[str, Any], answer: dict[str, Any]) -> None:
        seen = data.setdefault("defaultSync", {})
        theirs, rev = answer.get("default"), int(answer.get("defaultRev") or 0)
        mine = data.get("default")
        if seen.get("dirty") and mine in data["servers"]:
            if (data["servers"][mine].get("sync") or {}).get("dirty"):
                return  # sent once the server itself is on the account
            if theirs == mine:
                data["defaultSync"] = {"revision": rev, "dirty": False}
                return
            try:
                after = client.upload_server_default(mine, rev)
            except LibraryError as error:
                if _status(error) not in (404, 409):
                    raise
                after = None
            if after is not None:
                data["defaultSync"] = {
                    "revision": int(after.get("defaultRev") or 0),
                    "dirty": False,
                }
                return
        if rev != seen.get("revision") and theirs in data["servers"]:
            data["default"] = theirs
        data["defaultSync"] = {"revision": rev, "dirty": False}
