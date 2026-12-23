"""Unit-test fixtures shared by every module here."""

from __future__ import annotations

import os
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


@pytest.fixture
def bench_rig(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let the simulated devices pass for a bench's hardware.

    Run and training mode refuse a stand-in the launch did not choose
    (alhazen.devices.stand_ins, docs/rigs.md §5), and no test here has a
    monitor, a tracker or a DAQ. A test that is about what those modes do
    once they are running — and not about the refusal — asks for this, which
    makes every device read as real for its duration. Never for a test of
    the gate itself.
    """
    from alhazen.devices import stand_ins

    monkeypatch.setattr(
        stand_ins, "STAND_IN_BACKENDS", {device: frozenset() for device in stand_ins.RIG_DEVICES}
    )
    monkeypatch.setattr(stand_ins, "_declares_stand_in", lambda device, obj: False)


# Set in the CI job that installs bubblewrap: there a test that needs the sandbox fails,
# with the reason, when the sandbox is missing or does not work. Elsewhere it is skipped.
REQUIRE_SANDBOX = "ALHAZEN_REQUIRE_SANDBOX"


def pytest_runtest_setup(item: pytest.Item) -> None:
    if item.get_closest_marker("sandbox") is None:
        return
    from alhazen.agent.isolated import Checker

    checker, reason = Checker.detect()
    if checker is not None:
        return
    if os.environ.get(REQUIRE_SANDBOX, "").strip() not in ("", "0"):
        pytest.fail(f"{REQUIRE_SANDBOX} is set, and the sandbox cannot be used: {reason}")
    pytest.skip(f"no process sandbox on this host: {reason}")
