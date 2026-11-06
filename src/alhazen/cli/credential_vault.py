"""Saved upload credentials, encrypted under a key the operating system keeps.

An upload server's password, private key and key passphrase (upload_servers.py) are written to
``upload_servers.json`` only as ciphertext: AES-256-GCM, one fresh 96-bit nonce per value, and
the server's id and the field's name as associated data, so a value cannot be moved to another
server or field without failing to open. The 256-bit key is made the first time a credential is
saved and is kept by the operating system's credential store, never on disk beside the file:
the macOS Keychain, the Windows Credential Manager, or a Secret Service keyring (GNOME Keyring,
KWallet) on Linux, through ``keyring``. One key per dashboard state folder (the entry's name is
a digest of the folder's path).

A computer with none of those stores (a headless Linux rig, a backend that keeps passwords in a
plain file such as ``keyrings.alt``) keeps no credentials at all: saving one is refused with a
message that says what to do instead, and the password is typed on the page at each login,
which never stores it.

The decision this module hides is how a credential is protected at rest. Callers seal text
into an opaque token and open it again; a store that cannot be reached, or no longer holds the
key, is one error (``VaultUnavailable``) they can explain.
"""

from __future__ import annotations

import base64
import hashlib
import os
import threading
from pathlib import Path
from typing import Any

SERVICE = "alhazen-dashboard"
PREFIX = "v1:"
_NONCE = 12
# keyring backends that keep secrets in an operating-system store. Anything else (the fail and
# null backends, keyrings.alt's plaintext and "encrypted" file backends) is refused.
_SECURE = {
    "keyring.backends.macOS": "the macOS Keychain",
    "keyring.backends.Windows": "the Windows Credential Manager",
    "keyring.backends.SecretService": "the Secret Service keyring",
    "keyring.backends.libsecret": "the Secret Service keyring",
    "keyring.backends.kwallet": "KWallet",
}
NO_STORE = (
    "This computer has no secure credential store (the macOS Keychain, the Windows Credential "
    "Manager or a Secret Service keyring), so passwords and keys are not saved here. Leave "
    "them empty and type the password when you connect, or use an SSH key from ~/.ssh or an "
    "SSH agent"
)


class VaultUnavailable(Exception):
    """A credential cannot be sealed or opened here: no secure store, the store refused, or it
    no longer holds the key the value was sealed with."""


def _module_name(backend: Any) -> str:
    return type(backend).__module__


def _is_secure(backend: Any) -> bool:
    module = _module_name(backend)
    if not any(module == m or module.startswith(m + ".") for m in _SECURE):
        return False
    try:
        return float(getattr(backend, "priority", 0)) > 0
    except Exception:  # noqa: BLE001 - a backend whose priority probe fails is not viable
        return False


_cached: list[Any] = []
_cache_lock = threading.Lock()


def secure_backend() -> Any | None:
    """The operating system's credential store through keyring, or None when this computer
    has none (keyring missing, or only insecure or failing backends)."""
    with _cache_lock:
        if _cached:
            return _cached[0]
        found = None
        try:
            import keyring
            from keyring.backends.chainer import ChainerBackend

            chosen = keyring.get_keyring()
            candidates = list(chosen.backends) if isinstance(chosen, ChainerBackend) else [chosen]
            found = next((b for b in candidates if _is_secure(b)), None)
        except Exception:  # noqa: BLE001 - no usable store is an answer, not a crash
            found = None
        _cached.append(found)
        return found


def store_name(backend: Any) -> str:
    module = _module_name(backend)
    for prefix, name in _SECURE.items():
        if module == prefix or module.startswith(prefix + "."):
            return name
    return "the system credential store"


class CredentialVault:
    """The credential key of the dashboard state folder ``directory``."""

    def __init__(self, directory: Path, backend: Any = None) -> None:
        digest = hashlib.sha256(str(Path(directory).resolve()).encode("utf-8")).hexdigest()
        self.account = f"upload-credentials-{digest[:32]}"
        self._backend = backend
        self._key: bytes | None = None
        self._lock = threading.Lock()

    def backend(self) -> Any | None:
        return self._backend if self._backend is not None else secure_backend()

    def available(self) -> bool:
        return self.backend() is not None

    def describe(self) -> dict[str, Any]:
        """What the Servers page says about where credentials are kept."""
        backend = self.backend()
        if backend is None:
            return {"available": False, "store": None, "message": NO_STORE + "."}
        return {"available": True, "store": store_name(backend), "message": None}

    def _load_key(self, create: bool) -> bytes:
        with self._lock:
            if self._key is not None:
                return self._key
            backend = self.backend()
            if backend is None:
                raise VaultUnavailable(NO_STORE)
            name = store_name(backend)
            try:
                text = backend.get_password(SERVICE, self.account)
            except Exception as error:  # noqa: BLE001 - the store's own errors vary by OS
                raise VaultUnavailable(
                    f"{name} could not be read ({type(error).__name__})"
                ) from None
            if text is None:
                if not create:
                    raise VaultUnavailable(
                        f"{name} no longer holds the key the saved credentials were encrypted "
                        "with: type them again"
                    )
                from cryptography.hazmat.primitives.ciphers.aead import AESGCM

                fresh = base64.b64encode(AESGCM.generate_key(bit_length=256)).decode("ascii")
                try:
                    backend.set_password(SERVICE, self.account, fresh)
                    text = backend.get_password(SERVICE, self.account)
                except Exception as error:  # noqa: BLE001
                    raise VaultUnavailable(
                        f"{name} refused to keep the credential key ({type(error).__name__})"
                    ) from None
                if text != fresh:
                    raise VaultUnavailable(f"{name} did not keep the credential key")
            try:
                key = base64.b64decode(text.encode("ascii"), validate=True)
            except Exception:  # noqa: BLE001
                key = b""
            if len(key) != 32:
                raise VaultUnavailable(f"The credential key in {name} is not a valid key")
            self._key = key
            return key

    @staticmethod
    def _aad(server_id: str, field: str) -> bytes:
        return f"alhazen-upload-server:{server_id}:{field}".encode()

    def seal(self, server_id: str, field: str, text: str) -> str:
        """``text`` encrypted for server ``server_id``'s ``field`` (the key made when none)."""
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        key = self._load_key(create=True)
        nonce = os.urandom(_NONCE)
        sealed = AESGCM(key).encrypt(nonce, text.encode("utf-8"), self._aad(server_id, field))
        return PREFIX + base64.urlsafe_b64encode(nonce + sealed).decode("ascii")

    def reveal(self, server_id: str, field: str, token: str) -> str:
        """The text sealed in ``token`` for that server and field; VaultUnavailable when it
        cannot be opened here."""
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        if not isinstance(token, str) or not token.startswith(PREFIX):
            raise VaultUnavailable("A saved credential is not in a format this alhazen reads")
        try:
            raw = base64.urlsafe_b64decode(token[len(PREFIX) :].encode("ascii"))
        except Exception:  # noqa: BLE001
            raise VaultUnavailable("A saved credential is damaged: type it again") from None
        key = self._load_key(create=False)
        try:
            plain = AESGCM(key).decrypt(raw[:_NONCE], raw[_NONCE:], self._aad(server_id, field))
        except (InvalidTag, ValueError):
            raise VaultUnavailable(
                "A saved credential cannot be opened with this computer's key: type it again"
            ) from None
        return plain.decode("utf-8")
