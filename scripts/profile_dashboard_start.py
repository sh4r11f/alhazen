"""Time how long `alhazen dashboard` takes to come up, on this machine.

    python scripts/profile_dashboard_start.py [--repeat 3] [--runs 400] [--keep DIR]

For each of four workspaces (0 or 5 registered experiments, no run folders or
several hundred) it starts the dashboard cold and warm and prints a table of

    address   process start -> server.json holds the url
    state     that -> the first GET /api/state is answered
    link      process start -> the dashboard's link has joined a terminal window

Cold is a start with no bytecode on disk: PYTHONPYCACHEPREFIX points at an
empty folder, so every module is compiled as it is the first time after an
install. (It does not empty the system's file cache, and says nothing about a
virus scanner reading each file as it is first opened.) Warm is the median of
`--repeat` starts after that.

Everything is made in a temporary folder, the child's home included, so the
person's own dashboard, registry and terminal windows are never touched. The
terminal window the link joins is a stand-in that answers the hello.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any

HEADERS = {"Content-Type": "application/json"}


class Window:
    """A stand-in for a terminal window offering the app channel: it says
    ready to whoever says hello, and keeps the time it did."""

    def __init__(self, run_dir: Path) -> None:
        self._server = socket.create_server(("127.0.0.1", 0))
        self.joined: float | None = None
        self._conns: list[socket.socket] = []
        run_dir.mkdir(parents=True, exist_ok=True)
        self._file = run_dir / "s_profile.json"
        record = {"pid": os.getpid(), "port": self._server.getsockname()[1], "token": "t"}
        self._file.write_text(json.dumps(record), encoding="utf-8")
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self._server.accept()
            except OSError:
                return
            self._conns.append(conn)
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        buffer = b""
        try:
            while True:
                data = conn.recv(65536)
                if not data:
                    return
                buffer += data
                *lines, buffer = buffer.split(b"\n")
                for line in lines:
                    if json.loads(line).get("t") == "hello":
                        conn.sendall(b'{"t": "ready"}\n')
                        if self.joined is None:
                            self.joined = time.perf_counter()
        except (OSError, ValueError):
            return

    def close(self) -> None:
        self._file.unlink(missing_ok=True)
        self._server.close()
        for conn in self._conns:
            conn.close()


def build(root: Path, experiments: int, runs: int) -> Path:
    """A state folder with this many registered experiments and run folders."""
    from alhazen.cli.workspace import Workspace

    state = root / f"state-{experiments}-{runs}"
    if state.exists():  # --keep, a second time
        return state
    workspace = Workspace(state)
    ids = []
    for n in range(experiments):
        name = f"exp{n}"
        folder = root / "experiments" / name
        if not folder.exists():
            subprocess.run(
                [sys.executable, "-m", "alhazen", "new", name, "--into", str(folder.parent)],
                check=True,
                capture_output=True,
            )
        ids.append(workspace.add(str(folder), python=sys.executable)["id"])
    workspace.close()
    day = 86400 / max(runs, 1) * 30
    for n in range(runs):
        key = uuid.uuid4().hex
        folder = state / "runs" / key
        (folder / "media").mkdir(parents=True)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(1.8e9 - n * day))
        record: dict[str, Any] = {
            "id": key,
            "project": ids[n % len(ids)] if ids else "0" * 16,
            "name": f"exp{n % max(experiments, 1)}",
            "mode": ("run", "test", "simulate")[n % 3],
            "task": None,
            "parameter_set": None,
            "training": None,
            "rig": "machine",
            "rig_name": "this-machine",
            "rig_source": "machine",
            "rig_config": None,
            "subject": f"s{n % 12:02d}",
            "session": 1 + n // 12,
            "seed": n,
            "status": "completed",
            "started": stamp,
            "finished": stamp,
            "returncode": 0,
            "command": [sys.executable, "run.py", "--mode", "run", "--seed", str(n)],
            "parameters": {"paradigm": {"n_per_condition": 20}, "iti": {"duration_s": 1.0}},
            "summary": {"trials": 240, "outcomes": {"CORRECT": 180, "WRONG": 40, "ABORT": 20}},
        }
        (folder / "run.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
        (folder / "console.log").write_text("session complete\n" * 50, encoding="utf-8")
    return state


def start_once(state: Path, home: Path, pycache: Path | None) -> dict[str, float]:
    env = dict(os.environ, USERPROFILE=str(home), HOME=str(home), PYTHONUNBUFFERED="1")
    env.pop("PYTHONPYCACHEPREFIX", None)
    if pycache is not None:
        env["PYTHONPYCACHEPREFIX"] = str(pycache)
    window = Window(home / ".mana-terminal" / "run")
    record = state / "server.json"
    record.unlink(missing_ok=True)
    began = time.perf_counter()
    child = subprocess.Popen(
        [sys.executable, "-m", "alhazen", "dashboard", "--state-dir", str(state), "--no-browser"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        url = None
        while url is None:
            if child.poll() is not None or time.perf_counter() - began > 300:
                raise RuntimeError("the dashboard did not start")
            with contextlib.suppress(OSError, ValueError):
                url = json.loads(record.read_text(encoding="utf-8")).get("url")
            if url is None:
                time.sleep(0.005)
        addressed = time.perf_counter()
        origin, _, token = url.partition("/#token=")
        request = urllib.request.Request(origin + "/api/state", headers={"X-Alhazen-Token": token})
        with urllib.request.urlopen(request, timeout=300) as answer:
            json.loads(answer.read())
        stated = time.perf_counter()
        while window.joined is None and time.perf_counter() - began < 60:
            time.sleep(0.005)
        joined = window.joined
        stop = urllib.request.Request(
            origin + "/api/shutdown",
            data=b"{}",
            method="POST",
            headers=HEADERS | {"X-Alhazen-Token": token},
        )
        try:
            urllib.request.urlopen(stop, timeout=30).read()
            child.wait(30)
        except Exception:  # noqa: BLE001 - it is stopped below either way
            pass
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
        window.close()
    return {
        "address": addressed - began,
        "state": stated - addressed,
        "link": (joined - began) if joined is not None else float("nan"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--repeat", type=int, default=3, help="warm starts per workspace")
    parser.add_argument("--runs", type=int, default=400, help="run folders in the full workspace")
    parser.add_argument("--keep", help="build in this folder and leave it there")
    parser.add_argument("--json", help="also write the numbers to this file")
    args = parser.parse_args()
    root = Path(args.keep or tempfile.mkdtemp(prefix="alhazen-profile-")).resolve()
    root.mkdir(parents=True, exist_ok=True)
    home = root / "home"
    home.mkdir(exist_ok=True)
    rows = []
    try:
        for experiments, runs in ((0, 0), (5, 0), (0, args.runs), (5, args.runs)):
            state = build(root, experiments, runs)
            pycache = root / f"pycache-{experiments}-{runs}"
            shutil.rmtree(pycache, ignore_errors=True)
            cold = start_once(state, home, pycache)
            warm = [start_once(state, home, pycache) for _ in range(args.repeat)]
            for label, samples in (("cold", [cold]), ("warm", warm)):
                row = {"experiments": experiments, "runs": runs, "start": label}
                for key in ("address", "state", "link"):
                    row[key] = round(statistics.median(s[key] for s in samples), 2)
                rows.append(row)
                print(row, flush=True)
    finally:
        if not args.keep:
            shutil.rmtree(root, ignore_errors=True)
    print("\n| experiments | run folders | start | address (s) | state (s) | link joined (s) |")
    print("|---|---|---|---|---|---|")
    for row in rows:
        print(
            f"| {row['experiments']} | {row['runs']} | {row['start']} | {row['address']:.2f} "
            f"| {row['state']:.2f} | {row['link']:.2f} |"
        )
    if args.json:
        Path(args.json).write_text(json.dumps(rows, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
