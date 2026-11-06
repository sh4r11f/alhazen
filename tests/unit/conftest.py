"""Unit-test fixtures shared by every module here."""

from __future__ import annotations

from typing import Any

import pytest

from alhazen.cli import credential_vault


class MemoryKeyring:
    """An operating-system credential store for tests: kept in memory, never on disk. Its
    module is named like macOS's backend so the vault treats it as a secure store."""

    priority = 5

    def __init__(self) -> None:
        self.entries: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, account: str) -> str | None:
        return self.entries.get((service, account))

    def set_password(self, service: str, account: str, value: str) -> None:
        self.entries[(service, account)] = value

    def delete_password(self, service: str, account: str) -> None:
        self.entries.pop((service, account), None)


MemoryKeyring.__module__ = "keyring.backends.macOS"


@pytest.fixture(autouse=True)
def memory_keyring(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Every test gets a fresh in-memory credential store instead of the real one, so tests
    never touch the developer's Keychain and run the same on a headless machine."""
    store = MemoryKeyring()
    monkeypatch.setattr(credential_vault, "secure_backend", lambda: store)
    return store
