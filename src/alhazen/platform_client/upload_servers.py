"""Upload servers: where a person's sessions are uploaded to, kept with their account.

The Account page lists named servers (a host, a port, a remote base path, a login user and
the credentials it takes); every machine connected to the account gets them on its
dashboard's Servers page, where they can be edited too (docs/workspace.md, "Servers"). A
dashboard uploads a session to one of them from its Data page.

One SQLite file (``upload_servers.sqlite3``, beside ``tokens.sqlite3``), one row per
(person, server). Credentials (a password, a private key and its passphrase) are sealed
under the store's secret (sealed.py), like AI provider keys and GitHub tokens.

**A new destination drops them.** A change of protocol, host, port or login user clears every
credential the change does not type again (the same rule as the dashboard's copy), so editing
a server's host on the Account page cannot make a machine send the old password to the new
host.

**Who sees a secret.** A secret is write-only for people: a page saves, replaces or
clears it and sees only that one is saved. Its text leaves the store only to a machine of
its owner (``secrets=True``, asked with the machine's token, or the local platform's own
token), which needs it to log in. It is never written to a log, a URL or an error.

**Edits from two sides.** Every row has a revision, raised by each change. A change says
which revision it was made from (``base``); one made from an older revision is refused
(Conflict), never merged, so neither the page nor a machine overwrites a change it has not
seen. A deletion keeps a tombstone (``deleted``) with its revision, so a machine that kept
an older copy learns that it was deleted rather than sending it back. The default server
is a revisioned choice of its own.
"""

from __future__ import annotations

import contextlib
import re
import secrets as _secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from alhazen.platform_client.errors import Conflict, InvalidRequest, NotFound
from alhazen.platform_client.sealed import SecretUnavailable, StoreSecret

FILE = "upload_servers.sqlite3"
PROTOCOLS = ("sftp", "rsync", "local")
MAX_SERVERS = 20
SECRET_FIELDS = ("password", "privateKey", "passphrase")
MAX_PASSWORD = 1024
MAX_KEY = 16 * 1024

_ID = re.compile(r"s[0-9a-f]{12}")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,39}")
_USER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}")
_REMOTE_PATH = re.compile(r"/[A-Za-z0-9._/@+-]*")
_KEY = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.+-----END [A-Z0-9 ]*PRIVATE KEY-----", re.S
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS upload_servers (
  uid TEXT NOT NULL,
  sid TEXT NOT NULL,
  name TEXT NOT NULL,
  protocol TEXT NOT NULL,
  host TEXT NOT NULL DEFAULT '',
  port INTEGER NOT NULL DEFAULT 22,
  base_path TEXT NOT NULL DEFAULT '',
  username TEXT NOT NULL DEFAULT '',
  local_path TEXT NOT NULL DEFAULT '',
  password BLOB,
  private_key BLOB,
  passphrase BLOB,
  revision INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0,
  created INTEGER NOT NULL,
  updated INTEGER NOT NULL,
  updated_by TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (uid, sid)
);
CREATE TABLE IF NOT EXISTS upload_server_default (
  uid TEXT PRIMARY KEY,
  sid TEXT,
  revision INTEGER NOT NULL,
  updated INTEGER NOT NULL,
  updated_by TEXT NOT NULL DEFAULT ''
);
"""


def new_id() -> str:
    """A server's id: ``s`` and 12 hex digits, made by whichever side creates it."""
    return "s" + _secrets.token_hex(6)


def check_id(sid: Any) -> str:
    if not isinstance(sid, str) or not _ID.fullmatch(sid):
        raise InvalidRequest("A server id is s followed by 12 hex digits")
    return sid


def clean_fields(body: Any) -> dict[str, Any]:
    """The server's settings from ``body`` (camelCase, as the pages and the dashboard send
    them), checked: the name, the protocol and what that protocol needs. Raises
    InvalidRequest with a reason a person can act on; never mentions a secret's value."""
    if not isinstance(body, dict):
        raise InvalidRequest("Send the server as a JSON object")

    def text(key: str) -> str:
        value = body.get(key, "")
        if value is None:
            value = ""
        if not isinstance(value, str):
            raise InvalidRequest(f"{key} must be text")
        return value.strip()

    name = text("name")
    if not _NAME.fullmatch(name):
        raise InvalidRequest(
            "Name the server (up to 40 letters, digits, spaces, '.', '_' or '-', starting with "
            "a letter or digit)"
        )
    protocol = text("protocol") or "sftp"
    if protocol not in PROTOCOLS:
        raise InvalidRequest("The protocol is sftp, rsync or local")
    port = body.get("port", 22)
    if isinstance(port, str) and port.strip().isdigit():
        port = int(port.strip())
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise InvalidRequest("The port is a number from 1 to 65535")
    host, user, base, local = text("host"), text("username"), text("basePath"), text("localPath")
    if protocol == "local":
        if not local or len(local) > 400 or "\0" in local:
            raise InvalidRequest("Give the folder on the machine to copy into")
        host, user, base, port = "", "", "", 22
    else:
        if not _HOST.fullmatch(host):
            raise InvalidRequest("The host must be a host name, such as archive.example.org")
        if not _USER.fullmatch(user):
            raise InvalidRequest("The login user may hold only letters, digits, '.', '_' and '-'")
        base = base.rstrip("/") or ("/" if base else "")
        if not _REMOTE_PATH.fullmatch(base) or ".." in base.split("/"):
            raise InvalidRequest(
                "The remote base path must be absolute, without '..' or spaces, such as "
                "/path/to/remote/data"
            )
        local = ""
    return {
        "name": name,
        "protocol": protocol,
        "host": host,
        "port": port,
        "basePath": base,
        "username": user,
        "localPath": local,
    }


def clean_secrets(body: Any) -> dict[str, str | None]:
    """The credentials a change sets: per field, the new text, or None to clear it. A field
    the body does not carry is not in the answer and stays as it is."""
    if not isinstance(body, dict):
        return {}
    out: dict[str, str | None] = {}
    for key in SECRET_FIELDS:
        if key not in body:
            continue
        value = body[key]
        if value is None or value == "":
            out[key] = None
            continue
        if not isinstance(value, str):
            raise InvalidRequest(f"{key} must be text")
        if key == "privateKey":
            value = value.strip() + "\n"
            if len(value) > MAX_KEY or not _KEY.search(value):
                raise InvalidRequest(
                    "The private key must be the key file's text (-----BEGIN … PRIVATE KEY-----)"
                )
        elif len(value) > MAX_PASSWORD or "\0" in value:
            raise InvalidRequest(f"The {key} is too long")
        out[key] = value
    return out


_COLUMNS = {"password": "password", "privateKey": "private_key", "passphrase": "passphrase"}


class UploadServers:
    """The upload servers at ``path`` (``<store>/upload_servers.sqlite3``)."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.secret = StoreSecret(self.path.parent)
        self._local = threading.local()
        self._write = threading.Lock()
        with self._db() as db:
            db.executescript(_SCHEMA)
        with contextlib.suppress(OSError):
            self.path.chmod(0o600)

    def _db(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=30000")
            self._local.conn = conn
        return conn

    # ------------------------------------------------------------------ reading
    def _row(self, row: sqlite3.Row | tuple[Any, ...], secrets: bool) -> dict[str, Any]:
        (
            sid,
            name,
            protocol,
            host,
            port,
            base,
            user,
            local,
            pw,
            key,
            phrase,
            rev,
            deleted,
            created,
            updated,
            by,
        ) = row
        view: dict[str, Any] = {
            "id": sid,
            "name": name,
            "protocol": protocol,
            "host": host,
            "port": port,
            "basePath": base,
            "username": user,
            "localPath": local,
            "hasPassword": pw is not None,
            "hasPrivateKey": key is not None,
            "hasPassphrase": phrase is not None,
            "revision": rev,
            "deleted": bool(deleted),
            "created": created,
            "updated": updated,
            "updatedBy": by,
        }
        if secrets and not deleted:
            problems = []
            for field, sealed in (("password", pw), ("privateKey", key), ("passphrase", phrase)):
                if sealed is None:
                    view[field] = None
                    continue
                try:
                    view[field] = self.secret.open(bytes(sealed))
                except SecretUnavailable:
                    view[field] = None
                    problems.append(field)
            if problems:
                view["secretProblem"] = (
                    "The saved credentials cannot be read on this platform (its secret.key "
                    "changed): save them again"
                )
        return view

    _SELECT = (
        "SELECT sid, name, protocol, host, port, base_path, username, local_path, password, "
        "private_key, passphrase, revision, deleted, created, updated, updated_by "
        "FROM upload_servers"
    )

    def list(self, uid: str, *, secrets: bool = False, deleted: bool = False) -> dict[str, Any]:
        """``uid``'s servers by name, the default and its revision. ``secrets``: with the
        credentials' text (a machine of the owner only, see the module); ``deleted``: with
        the tombstones of deleted servers (what a machine's sync needs)."""
        rows = self._db().execute(
            self._SELECT + " WHERE uid = ? ORDER BY lower(name), sid", (str(uid),)
        )
        servers = [self._row(r, secrets) for r in rows]
        if not deleted:
            servers = [s for s in servers if not s["deleted"]]
        default = (
            self._db()
            .execute(
                "SELECT sid, revision, updated, updated_by FROM upload_server_default "
                "WHERE uid = ?",
                (str(uid),),
            )
            .fetchone()
        )
        live = {s["id"] for s in servers if not s["deleted"]}
        return {
            "servers": servers,
            "default": default[0] if default and default[0] in live else None,
            "defaultRev": default[1] if default else 0,
            "defaultBy": default[3] if default else None,
        }

    def get(self, uid: str, sid: str, *, secrets: bool = False) -> dict[str, Any]:
        row = (
            self._db()
            .execute(self._SELECT + " WHERE uid = ? AND sid = ?", (str(uid), check_id(sid)))
            .fetchone()
        )
        if row is None or row[12]:
            raise NotFound("No such upload server")
        return self._row(row, secrets)

    # ------------------------------------------------------------------ changing
    def put(self, uid: str, sid: str, body: Any, *, by: str) -> dict[str, Any]:
        """Create (``base`` 0) or change server ``sid`` from revision ``base``; credentials
        the body names are replaced or cleared, the others kept. Conflict when ``base`` is
        not the server's revision now."""
        check_id(sid)
        if not isinstance(body, dict):
            raise InvalidRequest("Send the server as a JSON object")
        base = body.get("base")
        if isinstance(base, bool) or not isinstance(base, int) or base < 0:
            raise InvalidRequest("Say which revision the change was made from (base)")
        fields = clean_fields(body)
        changes = clean_secrets(body)
        sealed = {k: (self.secret.seal(v) if v is not None else None) for k, v in changes.items()}
        now = int(time.time())
        with self._write:
            db = self._db()
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute(
                    "SELECT revision, deleted, protocol, host, port, username FROM upload_servers "
                    "WHERE uid = ? AND sid = ?",
                    (str(uid), sid),
                ).fetchone()
                current = row[0] if row else 0
                if base != current:
                    raise Conflict(
                        f"{fields['name']} was changed elsewhere since this version "
                        f"(revision {current}, this change is from {base}); reload it first"
                    )
                if row is None or row[1]:
                    count = db.execute(
                        "SELECT COUNT(*) FROM upload_servers WHERE uid = ? AND deleted = 0",
                        (str(uid),),
                    ).fetchone()[0]
                    if count >= MAX_SERVERS:
                        raise InvalidRequest(f"At most {MAX_SERVERS} upload servers per account")
                self._unique_name(db, uid, sid, fields["name"])
                if row is None:
                    db.execute(
                        "INSERT INTO upload_servers (uid, sid, name, protocol, host, port, "
                        "base_path, username, local_path, revision, deleted, created, updated, "
                        "updated_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 0, ?, ?, ?)",
                        (
                            str(uid),
                            sid,
                            fields["name"],
                            fields["protocol"],
                            fields["host"],
                            fields["port"],
                            fields["basePath"],
                            fields["username"],
                            fields["localPath"],
                            now,
                            now,
                            by,
                        ),
                    )
                else:
                    if row[1]:
                        # Made again under a deleted server's id: nothing of the old one stays.
                        db.execute(
                            "UPDATE upload_servers SET password = NULL, private_key = NULL, "
                            "passphrase = NULL, created = ? WHERE uid = ? AND sid = ?",
                            (now, str(uid), sid),
                        )
                    db.execute(
                        "UPDATE upload_servers SET name = ?, protocol = ?, host = ?, port = ?, "
                        "base_path = ?, username = ?, local_path = ?, revision = revision + 1, "
                        "deleted = 0, updated = ?, updated_by = ? WHERE uid = ? AND sid = ?",
                        (
                            fields["name"],
                            fields["protocol"],
                            fields["host"],
                            fields["port"],
                            fields["basePath"],
                            fields["username"],
                            fields["localPath"],
                            now,
                            by,
                            str(uid),
                            sid,
                        ),
                    )
                if (
                    row is not None
                    and not row[1]
                    and tuple(row[2:6])
                    != (
                        fields["protocol"],
                        fields["host"],
                        fields["port"],
                        fields["username"],
                    )
                ):
                    # It now logs in somewhere else: credentials saved for the old place are
                    # dropped unless this change types them again, so a saved password is
                    # never sent to a host it was not saved for.
                    for key, column in _COLUMNS.items():
                        if key not in sealed:
                            db.execute(
                                f"UPDATE upload_servers SET {column} = NULL "
                                "WHERE uid = ? AND sid = ?",
                                (str(uid), sid),
                            )
                for key, value in sealed.items():
                    db.execute(
                        f"UPDATE upload_servers SET {_COLUMNS[key]} = ? WHERE uid = ? AND sid = ?",
                        (value, str(uid), sid),
                    )
                if fields["protocol"] == "local":
                    db.execute(
                        "UPDATE upload_servers SET password = NULL, private_key = NULL, "
                        "passphrase = NULL WHERE uid = ? AND sid = ?",
                        (str(uid), sid),
                    )
                first = db.execute(
                    "SELECT sid FROM upload_server_default WHERE uid = ?", (str(uid),)
                ).fetchone()
                if first is None or first[0] is None:
                    self._set_default(db, uid, sid, by, now)
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
        return self.get(uid, sid)

    def _unique_name(self, db: sqlite3.Connection, uid: str, sid: str, name: str) -> None:
        clash = db.execute(
            "SELECT 1 FROM upload_servers WHERE uid = ? AND sid != ? AND deleted = 0 "
            "AND lower(name) = lower(?)",
            (str(uid), sid, name),
        ).fetchone()
        if clash:
            raise InvalidRequest(f"Another server is already called {name}")

    def delete(self, uid: str, sid: str, base: Any, *, by: str) -> None:
        """Delete server ``sid`` as of revision ``base`` (Conflict when it changed since):
        its credentials go, a tombstone with a new revision stays."""
        check_id(sid)
        if isinstance(base, bool) or not isinstance(base, int):
            raise InvalidRequest("Say which revision you are deleting (base)")
        now = int(time.time())
        with self._write:
            db = self._db()
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute(
                    "SELECT revision, deleted, name FROM upload_servers WHERE uid = ? AND sid = ?",
                    (str(uid), sid),
                ).fetchone()
                if row is None or row[1]:
                    raise NotFound("No such upload server")
                if row[0] != base:
                    raise Conflict(
                        f"{row[2]} was changed elsewhere since this version; reload it first"
                    )
                db.execute(
                    "UPDATE upload_servers SET deleted = 1, revision = revision + 1, "
                    "password = NULL, private_key = NULL, passphrase = NULL, updated = ?, "
                    "updated_by = ? WHERE uid = ? AND sid = ?",
                    (now, by, str(uid), sid),
                )
                current = db.execute(
                    "SELECT sid FROM upload_server_default WHERE uid = ?", (str(uid),)
                ).fetchone()
                if current and current[0] == sid:
                    other = db.execute(
                        "SELECT sid FROM upload_servers WHERE uid = ? AND deleted = 0 "
                        "ORDER BY lower(name) LIMIT 1",
                        (str(uid),),
                    ).fetchone()
                    self._set_default(db, uid, other[0] if other else None, by, now)
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise

    def _set_default(
        self, db: sqlite3.Connection, uid: str, sid: str | None, by: str, now: int
    ) -> None:
        db.execute(
            "INSERT INTO upload_server_default (uid, sid, revision, updated, updated_by) "
            "VALUES (?, ?, 1, ?, ?) ON CONFLICT(uid) DO UPDATE SET sid = excluded.sid, "
            "revision = upload_server_default.revision + 1, updated = excluded.updated, "
            "updated_by = excluded.updated_by",
            (str(uid), sid, now, by),
        )

    def set_default(self, uid: str, sid: Any, base: Any, *, by: str) -> dict[str, Any]:
        """Make ``sid`` the default as of default revision ``base`` (Conflict when the
        default was chosen elsewhere since)."""
        check_id(sid)
        if isinstance(base, bool) or not isinstance(base, int):
            raise InvalidRequest("Say which default you are replacing (base)")
        now = int(time.time())
        with self._write:
            db = self._db()
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute(
                    "SELECT deleted FROM upload_servers WHERE uid = ? AND sid = ?",
                    (str(uid), sid),
                ).fetchone()
                if row is None or row[0]:
                    raise NotFound("No such upload server")
                current = db.execute(
                    "SELECT revision FROM upload_server_default WHERE uid = ?", (str(uid),)
                ).fetchone()
                if (current[0] if current else 0) != base:
                    raise Conflict("The default server was changed elsewhere; reload first")
                self._set_default(db, uid, sid, by, now)
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
        return self.list(uid)
