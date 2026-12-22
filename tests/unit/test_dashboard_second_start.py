"""A second `alhazen dashboard` for a workspace another one holds.

It must name and open only an address that answers and belongs to the
holder. Seen on a rig: two were started within a second, the second read the
record a dashboard killed weeks before had left (the first had the lock but
had not written its own yet) and opened that dead address.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import threading
import time

import pytest

from alhazen.cli import dashboard
from alhazen.cli.dashboard import (
    DashboardServer,
    WorkspaceInUse,
    record_holder,
    serve,
    wait_for_holder,
    workspace_lock,
)
from alhazen.cli.workspace import Workspace


def arguments(state_dir, **more):
    values = dict(state_dir=str(state_dir), project=[], port=0, no_browser=False, no_link=True)
    return argparse.Namespace(**{**values, **more})


def dead_address() -> str:
    """An address nobody listens on: a port taken and given back."""
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        port = taken.getsockname()[1]
    return f"http://127.0.0.1:{port}/#token=left-behind"


def leave_record(directory, pid: int, url: str | None = None) -> None:
    record = {"pid": pid, "started": "2026-11-20T09:00:00+00:00", "alhazen": "4.0.0"}
    if url is not None:
        record["url"] = url
    (directory / "server.json").write_text(json.dumps(record), encoding="utf-8")


@pytest.fixture
def opened(monkeypatch):
    urls: list[str] = []
    monkeypatch.setattr(dashboard.webbrowser, "open", urls.append)
    return urls


@pytest.fixture
def short_wait(monkeypatch):
    monkeypatch.setattr(dashboard, "HOLDER_WAIT_S", 1.0)


@pytest.fixture
def served(tmp_path):
    """A dashboard serving `tmp_path` from this process, once asked to: the
    lock is held from the start, the address comes when `up()` is called."""
    state = tmp_path / "state"
    stack = workspace_lock(state)
    stack.__enter__()
    servers: list[DashboardServer] = []

    def up() -> str:
        server = DashboardServer(Workspace(state))
        servers.append(server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        record_holder(state, url=server.url, link=False)
        return server.url

    yield state, up
    for server in servers:
        server.shutdown()
        server.server_close()
        server.workspace.close()
    stack.__exit__(None, None, None)


def test_the_holder_replaces_a_leftover_record_as_soon_as_it_has_the_lock(tmp_path):
    leave_record(tmp_path, 29460, dead_address())
    with workspace_lock(tmp_path):
        record = json.loads((tmp_path / "server.json").read_text())

        assert record["pid"] == os.getpid()
        assert "url" not in record


def test_a_leftover_record_with_a_reused_pid_is_never_opened(served, opened, short_wait):
    state, _up = served
    # Left by a dashboard that was killed; its process id now belongs to a
    # live process (this one) that is no dashboard.
    stale = dead_address()
    leave_record(state, os.getpid(), stale)

    with pytest.raises(WorkspaceInUse) as refusal:
        serve(arguments(state))

    assert opened == []
    assert refusal.value.url is None
    assert stale not in str(refusal.value)
    assert "gave no address that answers within 1 s" in str(refusal.value)


def test_it_waits_for_the_holders_own_address_and_opens_that(served, opened):
    state, up = served
    stale = dead_address()
    leave_record(state, os.getpid(), stale)
    urls: list[str] = []
    threading.Timer(0.5, lambda: urls.append(up())).start()

    with pytest.raises(WorkspaceInUse) as refusal:
        serve(arguments(state))

    assert opened == urls and urls
    assert refusal.value.url == urls[0]
    assert urls[0] in str(refusal.value) and stale not in str(refusal.value)


def test_a_holder_that_never_gets_as_far_as_an_address(served, opened, short_wait, capsys):
    state, _up = served
    began = time.monotonic()

    with pytest.raises(WorkspaceInUse) as refusal:
        serve(arguments(state))

    assert 1.0 <= time.monotonic() - began < 10
    assert opened == []
    assert refusal.value.url is None
    assert f"process {os.getpid()}" in str(refusal.value)
    assert "nothing was opened" in str(refusal.value)
    assert "Opened" not in capsys.readouterr().out


@pytest.mark.parametrize("answers", [True, False])
def test_no_browser_opens_nothing_in_any_branch(served, opened, short_wait, capsys, answers):
    state, up = served
    url = up() if answers else None

    with pytest.raises(WorkspaceInUse) as refusal:
        serve(arguments(state, no_browser=True))

    assert opened == []
    assert "Opened" not in capsys.readouterr().out
    # It still says where the running one is, when there is one.
    assert refusal.value.url == url


def test_the_rig_config_asked_for_is_carried_to_the_running_one(served, opened):
    state, up = served
    url = up()

    with pytest.raises(WorkspaceInUse):
        serve(arguments(state, rig_config="bench"))

    assert opened == [url.replace("/#", "/?rig=bench#")]


def test_a_dashboard_of_another_workspace_at_the_address_is_not_the_holder(served, tmp_path):
    state, up = served
    url = up()
    other = tmp_path / "other"
    with workspace_lock(other):
        leave_record(other, os.getpid(), url)

        found, _ = wait_for_holder(other, time.monotonic() + 0.5)

    assert found == "silent"


def test_a_lock_let_go_while_waiting_is_reported_free(tmp_path):
    (tmp_path / "server.lock").touch()

    assert wait_for_holder(tmp_path, time.monotonic() + 5) == ("free", None)


def test_the_record_says_whether_the_dashboard_has_its_link(tmp_path):
    record_holder(tmp_path, url="http://127.0.0.1:1/#token=t", link=True)
    assert json.loads((tmp_path / "server.json").read_text())["link"] is True

    record_holder(tmp_path)
    assert "link" not in json.loads((tmp_path / "server.json").read_text())
