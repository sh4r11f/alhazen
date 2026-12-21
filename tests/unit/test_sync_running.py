"""A sync that runs in the background says so, so a page asks again until it has ended."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest

from alhazen.cli import machine_rig as mr
from alhazen.cli.machine_rig_sync import RigSync
from alhazen.cli.upload_servers import ServerStore, ServerSync
from alhazen.platform_client.library import LibraryError


def engines(tmp_path: Path, connection: Any) -> list[Any]:
    return [
        ServerSync(ServerStore(tmp_path / "servers"), connection),
        RigSync(mr.MachineRigs(tmp_path / "rigs"), connection),
    ]


@pytest.mark.parametrize("which", [0, 1], ids=["servers", "rigs"])
def test_a_background_sync_is_said_to_run_until_it_has_ended(tmp_path: Path, which: int) -> None:
    asked, go = threading.Event(), threading.Event()
    calls: list[int] = []

    def connection() -> Any:
        calls.append(1)
        if len(calls) > 1:
            return None  # the page's own question, while the sync waits
        asked.set()
        assert go.wait(10)
        raise LibraryError("the platform cannot be reached")

    engine = engines(tmp_path, connection)[which]
    engine.soon()
    assert asked.wait(10)
    running = engine.state()
    assert running["syncing"] is True
    assert running["error"] is None, "nothing of this sync is known yet"
    go.set()
    engine._worker.join(10)
    ended = engine.state()
    assert ended["syncing"] is False
    assert "cannot be reached" in ended["error"]
