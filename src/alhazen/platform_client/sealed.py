"""The store's one secret, and sealing small values with it.

Saved credentials (a person's AI provider keys, ai/keys.py; the tokens that read their private
GitHub repositories, source_tokens.py) are encrypted at rest with Fernet (``cryptography``,
which alhazen already installs through paramiko) under one per-store secret: ``secret.key``
beside the store's databases, 32 random bytes in Fernet's encoding, mode 0600, made the first
time something is sealed. The secret and the databases are the owner's only and travel
together: a backup copies the store folder whole.

Two hardening rules: the secret is created with mode 0600 from its first byte (never written
world-readable and narrowed afterwards), and an existing one readable by others is narrowed
when it is read. A deployment that keeps backups of the store folder should keep the secret
elsewhere: ``ALHAZEN_STORE_SECRET_FILE`` names a key file outside the store (made there, 0600,
when missing), so a copy of the databases alone opens nothing.

The decision this module hides is how a value is protected at rest. Callers seal text into
an opaque token and open it again; they never see the secret, and a missing or changed secret
is one error (``SecretUnavailable``) they can explain in their own words.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import stat
import sys
import threading
from pathlib import Path
from typing import Any

from alhazen.platform_client.errors import StoreError

SECRET_FILE = "secret.key"
SECRET_ENV = "ALHAZEN_STORE_SECRET_FILE"


class SecretUnavailable(StoreError):
    """A sealed value cannot be opened: the store's secret is missing, not a secret, or not
    the one it was sealed with."""


def _fernet(secret: bytes) -> Any:
    try:
        from cryptography.fernet import Fernet
    except ImportError as error:  # pragma: no cover - cryptography ships with paramiko
        raise StoreError(
            "Storing credentials needs the cryptography package: pip install cryptography"
        ) from error
    return Fernet(secret)


class StoreSecret:
    """The secret of the store folder ``root`` (``<root>/secret.key``)."""

    _locks: dict[Path, threading.Lock] = {}
    _locks_guard = threading.Lock()

    def __init__(self, root: Path) -> None:
        elsewhere = os.environ.get(SECRET_ENV, "").strip()
        self.path = Path(elsewhere).expanduser() if elsewhere else Path(root) / SECRET_FILE
        with StoreSecret._locks_guard:
            self._lock = StoreSecret._locks.setdefault(self.path.resolve(), threading.Lock())

    def exists(self) -> bool:
        return self.path.is_file()

    def _read(self, create: bool) -> bytes:
        with self._lock:
            try:
                data = self.path.read_bytes().strip()
            except FileNotFoundError:
                if not create:
                    raise SecretUnavailable(f"The store's {SECRET_FILE} is missing") from None
                from cryptography.fernet import Fernet

                data = Fernet.generate_key()
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_name(self.path.name + ".tmp-" + secrets.token_hex(4))
                # Owner-only from creation: O_EXCL with mode 0600, never narrowed afterwards.
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                try:
                    with os.fdopen(fd, "wb") as stream:
                        stream.write(data + b"\n")
                        stream.flush()
                        os.fsync(stream.fileno())
                    tmp.replace(self.path)
                except BaseException:
                    with contextlib.suppress(OSError):
                        tmp.unlink()
                    raise
            else:
                self._narrow()
            if len(data) < 32:
                raise SecretUnavailable(f"The store's {SECRET_FILE} is not a valid secret")
            return data

    def _narrow(self) -> None:
        """A secret others can read (made by hand, or by an alhazen before 3.9.7) is made the
        owner's only."""
        if sys.platform == "win32":
            return
        with contextlib.suppress(OSError):
            mode = stat.S_IMODE(self.path.stat().st_mode)
            if mode & 0o077:
                self.path.chmod(0o600)

    def seal(self, text: str) -> bytes:
        """``text`` encrypted under the secret (made now when the store has none)."""
        return bytes(_fernet(self._read(create=True)).encrypt(text.encode("utf-8")))

    def open(self, token: bytes) -> str:
        """The text sealed in ``token``; SecretUnavailable when the secret is missing or is
        not the one it was sealed with."""
        from cryptography.fernet import InvalidToken

        try:
            return str(_fernet(self._read(create=False)).decrypt(bytes(token)).decode("utf-8"))
        except InvalidToken as error:
            raise SecretUnavailable(
                f"The value was sealed with another {SECRET_FILE} than this store's"
            ) from error
        except ValueError as error:  # a corrupt secret file Fernet cannot use
            raise SecretUnavailable(f"The store's {SECRET_FILE} is not a valid secret") from error
