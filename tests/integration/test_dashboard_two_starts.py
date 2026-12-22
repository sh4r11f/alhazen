"""Two `alhazen dashboard` processes started together for one workspace.

Real processes, ten times over: one serves, the other names (and, when it
may open a browser, opens) the address of the one that serves — never the
address in the record a dashboard killed earlier left in the folder.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

from alhazen.cli.terminal_link import pid_alive

RECORDER = """\
import sys

with open(sys.argv[1], "a", encoding="utf-8") as f:
    f.write(sys.argv[2] + chr(10))
"""
HEADERS = {"Content-Type": "application/json"}


def dead_address() -> str:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        port = taken.getsockname()[1]
    return f"http://127.0.0.1:{port}/#token=left-behind"


def start(state: Path, env: dict[str, str], *flags: str) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-m", "alhazen", "dashboard", "--state-dir", str(state), *flags],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def shut_down(url: str) -> None:
    origin, _, token = url.partition("/#token=")
    request = urllib.request.Request(
        origin + "/api/shutdown",
        data=b"{}",
        method="POST",
        headers={**HEADERS, "X-Alhazen-Token": token},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    opener.open(request, timeout=30).read()


def stop(child: subprocess.Popen) -> None:
    """End a dashboard this test could not shut down, with the interpreter a
    Windows launcher started for it."""
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(child.pid)], capture_output=True, check=False
        )
    else:
        child.kill()


@pytest.mark.parametrize("attempt", range(10))
def test_two_started_together_never_name_a_dead_address(tmp_path, attempt):
    state = tmp_path / "state"
    state.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    opened = tmp_path / "opened.txt"
    recorder = tmp_path / "recorder.py"
    recorder.write_text(RECORDER, encoding="utf-8")
    stale = dead_address()
    # What a dashboard killed in November left: a process id long gone (or
    # given to something else since) and an address nobody listens on.
    leftover = {"pid": 29460, "started": "2026-11-20T09:00:00+00:00", "url": stale}
    (state / "server.json").write_text(json.dumps(leftover), encoding="utf-8")
    # Odd attempts may open a browser, and "the browser" writes down what it
    # was asked to open; even ones pass --no-browser and must open nothing.
    browse = attempt % 2 == 1
    browser = " ".join(Path(part).as_posix() for part in (sys.executable, recorder, opened))
    env = dict(
        os.environ,
        USERPROFILE=str(home),
        HOME=str(home),
        PYTHONUNBUFFERED="1",
        # webbrowser splits this as a POSIX shell would: forward slashes.
        BROWSER=browser + " %s",
    )
    # The link is on in half of them, so both values of `link` are written.
    link = attempt % 4 < 2
    if not link:
        env["ALHAZEN_DASHBOARD_LINK"] = "0"
    flags = () if browse else ("--no-browser",)
    children = [start(state, env, *flags), start(state, env, *flags)]
    try:
        deadline = time.monotonic() + 90
        while all(child.poll() is None for child in children):
            assert time.monotonic() < deadline, "neither of the two gave way"
            time.sleep(0.05)
        loser = next(child for child in children if child.poll() is not None)
        winner = next(child for child in children if child is not loser)
        out, err = loser.communicate(timeout=30)
        record = json.loads((state / "server.json").read_text(encoding="utf-8"))
        url = record["url"]

        assert winner.poll() is None
        assert loser.returncode == 1
        # (Not `winner.pid`: on Windows an environment's python.exe is a
        # launcher, and the dashboard is the interpreter it starts.)
        assert pid_alive(record["pid"])
        assert record["link"] is link
        assert stale not in out + err
        assert "CANNOT OPEN DASHBOARD" in err and url in err
        assert "Traceback" not in err
        if browse:
            assert f"Opened the dashboard that is already running: {url}" in out
            # Both asked for a browser; each asked for the one address.
            wait_until = time.monotonic() + 20
            while time.monotonic() < wait_until:
                asked = opened.read_text(encoding="utf-8").split() if opened.exists() else []
                if len(asked) >= 2:
                    break
                time.sleep(0.05)
            assert asked and set(asked) == {url}
        else:
            assert "Opened" not in out
        shut_down(url)
        winner.wait(30)
        if not browse:
            assert not opened.exists()
    finally:
        for child in children:
            if child.poll() is None:
                stop(child)
            child.communicate()
