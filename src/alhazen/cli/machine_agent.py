"""The machine agent: lets a platform's buttons open, run and shut down this machine's dashboard.

``alhazen machine agent`` runs on a rig and keeps running. With the machine token of the
library connection (``alhazen library connect``; ``library.json`` in the dashboard's state
folder) it asks the platform every few seconds for jobs addressed to this machine
(``POST /api/machines/agent/poll``, the platform's machine_jobs) and does them, one at a
time, reporting each step back (``POST /api/machines/agent/jobs/<id>``). It does only a fixed
list of things, all through the dashboard of that state folder and its loopback API:

- ``dashboard``: start the dashboard when it is not running and open its page in this
  machine's browser;
- ``run``: start the dashboard when needed, have it download the library copy (its current
  revision; the dashboard's own download: the folder checks, ``uv sync --locked``, registering)
  and open that experiment's Run page, with the named rig config chosen (``?rig=``). Starting a
  session stays a person's action at the rig. A folder holding another revision and saved
  sessions is never overwritten: the job fails with that reason and the dashboard's Experiments
  page opens, where the person decides;
- ``shutdown``: shut the dashboard down (its ``POST /api/shutdown``), which it refuses while a
  session runs.

It never runs a command it was sent: a job names one of those kinds, a copy id and a rig config
name, each checked here again. It sends the platform its own version, the system's family
(macOS, Linux, Windows), whether the dashboard is open and the job it is working on; never a
host name or a path. The dashboard's address it reports has no token.

``alhazen machine start-at-login`` writes what makes the agent start with the person's session
(a launchd agent on macOS, a systemd user unit on Linux, a scheduled task on Windows) and prints
the command that turns it on; ``--apply`` runs that command too. Nothing is installed silently.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import platform
import re
import shlex
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from alhazen import __version__
from alhazen.platform_client import library
from alhazen.platform_client.library import (
    AgentUnsupported,
    LibraryClient,
    LibraryError,
    LibrarySource,
)
from alhazen.platform_client.safety import is_id

KINDS = ("dashboard", "run", "shutdown")
RIG_CONFIG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
JOB_ID = re.compile(r"^j[0-9a-f]{16}$")
HOLDER_RECORD = "server.json"
AGENT_DIR = "agent"
# How long a dashboard may take to come up, a copy to be downloaded and built, and a
# shutdown to finish.
START_TIMEOUT_S = 90.0
DOWNLOAD_TIMEOUT_S = 40 * 60.0
SHUTDOWN_TIMEOUT_S = 30.0
# Waits between polls: what the platform asks for, within these bounds; after a failure the
# wait doubles up to the last.
MIN_WAIT_S, MAX_WAIT_S, MAX_BACKOFF_S = 2.0, 60.0, 120.0
# Exit codes of `alhazen machine agent`: no usable connection, the token refused, a platform
# without machine jobs. A login item restarts the agent on any other exit.
EXIT_NO_CONNECTION, EXIT_REFUSED, EXIT_UNSUPPORTED = 2, 3, 4


class AgentError(Exception):
    """A job could not be done; the message is said to the person on the platform."""


def system_name() -> str:
    name = platform.system()
    return {"Darwin": "macOS", "Linux": "Linux", "Windows": "Windows"}.get(name, "Other")


def default_state_dir() -> Path:
    return Path.home() / ".alhazen" / "dashboard"


# ---------------------------------------------------------------------- the dashboard
Opener = Callable[..., Any]


class Dashboard:
    """The dashboard of one state folder, as the agent drives it: found by its holder record
    (``server.json``: its process and its page's address with the page token), reached on the
    loopback with that token, started as ``python -m alhazen dashboard --state-dir ...``.
    ``opener``, ``popen``, ``browser`` and ``sleep`` are replaceable (tests pass fakes)."""

    def __init__(
        self,
        state_dir: Path,
        *,
        python: str | None = None,
        opener: Opener | None = None,
        popen: Callable[..., Any] = subprocess.Popen,
        browser: Callable[[str], Any] = webbrowser.open,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.state_dir = Path(state_dir)
        self.python = python or sys.executable
        self._open = opener or urllib.request.urlopen
        self._popen = popen
        self._browser = browser
        self._sleep = sleep
        self._clock = clock

    # ------------------------------------------------------------------ finding it
    def address(self) -> tuple[str, str] | None:
        """(origin, page token) from the holder record, or None when no dashboard holds the
        state folder (or one is still binding its port)."""
        try:
            record = json.loads((self.state_dir / HOLDER_RECORD).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        url = record.get("url") if isinstance(record, dict) else None
        if not isinstance(url, str):
            return None
        m = re.match(r"^(http://127\.0\.0\.1:\d{1,5})/?#token=([A-Za-z0-9_\-]{16,200})$", url)
        return (m.group(1), m.group(2)) if m else None

    def request(
        self, method: str, path: str, body: dict[str, Any] | None = None, timeout: float = 30
    ) -> dict[str, Any]:
        """One request of the dashboard's API. AgentError when it is not running or refuses
        (with its reason)."""
        found = self.address()
        if found is None:
            raise AgentError("The dashboard is not running")
        origin, token = found
        headers = {"X-Alhazen-Token": token, "Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(origin + path, data=data, headers=headers, method=method)
        try:
            with self._open(req, timeout=timeout) as response:
                raw = response.read(8 * 1024 * 1024)
        except urllib.error.HTTPError as error:
            reason = ""
            with contextlib.suppress(ValueError, OSError, AttributeError, TypeError):
                got = json.loads(error.read(64 * 1024))
                reason = str(got.get("error") or "") if isinstance(got, dict) else ""
            refusal = AgentError(reason or f"The dashboard answered {error.code}")
            refusal.status = error.code  # type: ignore[attr-defined]
            raise refusal from None
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            why = getattr(error, "reason", None) or error
            raise AgentError(f"The dashboard cannot be reached: {why}") from None
        try:
            answer = json.loads(raw or b"{}")
        except ValueError as error:
            raise AgentError("The dashboard did not answer with JSON") from error
        return answer if isinstance(answer, dict) else {}

    def is_open(self) -> bool:
        """True when a dashboard holds the state folder and answers on its address."""
        if self.address() is None:
            return False
        try:
            self.request("GET", "/api/state", timeout=5)
        except AgentError:
            return False
        return True

    # ------------------------------------------------------------------ starting it
    def start(self) -> None:
        """Start the dashboard in the background (no browser; the agent opens the page it
        wants) and wait until it answers. Its output goes to ``<state>/agent/dashboard.log``."""
        folder = self.state_dir / AGENT_DIR
        folder.mkdir(parents=True, exist_ok=True)
        log_path = folder / "dashboard.log"
        command = [
            self.python,
            "-m",
            "alhazen",
            "dashboard",
            "--state-dir",
            str(self.state_dir),
            "--no-browser",
        ]
        options: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stderr": subprocess.STDOUT,
            "cwd": str(self.state_dir),
        }
        if sys.platform == "win32":
            options["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
                subprocess, "DETACHED_PROCESS", 0
            )
        else:
            options["start_new_session"] = True
        with log_path.open("ab") as log:
            log.write(f"\n--- started by the machine agent at {time.ctime()}\n".encode())
            log.flush()
            process = self._popen(command, stdout=log, **options)
        deadline = self._clock() + START_TIMEOUT_S
        while self._clock() < deadline:
            if self.is_open():
                return
            if process.poll() is not None:
                raise AgentError("The dashboard did not start: " + _tail(log_path))
            self._sleep(0.5)
        raise AgentError(f"The dashboard did not answer within {int(START_TIMEOUT_S)} s")

    def ensure_open(self) -> bool:
        """Make sure the dashboard runs; True when it was started now."""
        if self.is_open():
            return False
        self.start()
        return True

    def open_page(self, query: dict[str, str] | None = None) -> tuple[str, bool]:
        """Open the dashboard's page (``query``: which experiment and page) in this machine's
        browser. Returns (the address without its token, whether a browser was opened)."""
        found = self.address()
        if found is None:
            raise AgentError("The dashboard is not running")
        origin, token = found
        q = urllib.parse.urlencode({k: v for k, v in (query or {}).items() if v})
        page = origin + "/" + ("?" + q if q else "")
        try:
            opened = bool(self._browser(page + "#token=" + token))
        except Exception:  # noqa: BLE001 - no browser on this session: the job still reports
            opened = False
        return page, opened

    def wait_closed(self) -> bool:
        deadline = self._clock() + SHUTDOWN_TIMEOUT_S
        while self._clock() < deadline:
            if not self.is_open():
                return True
            self._sleep(0.5)
        return False


def _tail(path: Path, limit: int = 300) -> str:
    try:
        lines = [x for x in path.read_text(encoding="utf-8", errors="replace").splitlines() if x]
    except OSError:
        return "no log"
    return " / ".join(lines[-3:])[-limit:] or "no output"


# ---------------------------------------------------------------------- the jobs
Report = Callable[..., None]


def check_job(job: Any) -> dict[str, Any]:
    """The job as the agent will do it, or AgentError: a known kind, a copy id for a run and
    a rig config name, nothing else."""
    if (
        not isinstance(job, dict)
        or not isinstance(job.get("id"), str)
        or not JOB_ID.match(job["id"])
    ):
        raise AgentError("Not a job")
    kind = job.get("kind")
    if kind not in KINDS:
        raise AgentError(f"This agent does not do {str(kind)[:40]!r}")
    out: dict[str, Any] = {"id": job["id"], "kind": kind}
    if kind == "run":
        if not is_id(job.get("copy")):
            raise AgentError("The job names no copy")
        rig = job.get("rigConfig")
        if rig not in (None, "") and (not isinstance(rig, str) or not RIG_CONFIG.match(rig)):
            raise AgentError("The job's rig config is not a config name")
        out.update(
            copy=job["copy"],
            rigConfig=rig or None,
            title=str(job.get("title") or job["copy"])[:120],
        )
    return out


def do_job(
    job: dict[str, Any],
    dash: Dashboard,
    report: Report,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> tuple[str, str | None]:
    """Do one checked job; returns (message, dashboard address) or raises AgentError.
    ``report(stage=..., message=...)`` says how it is going."""
    if job["kind"] == "dashboard":
        report(stage="dashboard")
        started = dash.ensure_open()
        report(stage="opening")
        page, opened = dash.open_page()
        said = "Started the dashboard" if started else "The dashboard was already open"
        return said + (
            "; its page is open in the browser there."
            if opened
            else "; no browser could be opened there."
        ), page
    if job["kind"] == "shutdown":
        if not dash.is_open():
            return "No dashboard was open on the machine.", None
        report(stage="stopping")
        state = dash.request("GET", "/api/state")
        if state.get("active"):
            raise AgentError(
                "A session is running in the dashboard; it was not stopped. Stop "
                "the session on its Run page first."
            )
        dash.request("POST", "/api/shutdown", {})
        if not dash.wait_closed():
            raise AgentError("The dashboard is still running after it was asked to shut down")
        return "Shut down the dashboard.", None
    return _run(job, dash, report, sleep, clock)


def _item(listing: dict[str, Any], copy: str) -> dict[str, Any] | None:
    for item in listing.get("items") or []:
        if isinstance(item, dict) and item.get("id") == copy:
            return item
    return None


def _run(
    job: dict[str, Any],
    dash: Dashboard,
    report: Report,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> tuple[str, str | None]:
    copy, title, rig = job["copy"], job["title"], job["rigConfig"]
    report(stage="dashboard")
    dash.ensure_open()
    report(stage="refreshing")
    listing = dash.request("POST", "/api/library/refresh", {}, timeout=120)
    if listing.get("configured") is False:
        raise AgentError("The dashboard on the machine has no library connected")
    first = _item(listing, copy)
    if first is None:
        raise AgentError(f"{title} is not in the library this machine reads")
    item: dict[str, Any] = first
    found_disk = item.get("disk")
    disk: dict[str, Any] = found_disk if isinstance(found_disk, dict) else {}
    ready = bool(item.get("project")) and (item.get("uploaded") or disk.get("state") == "current")
    said = "Already on the machine at this revision"
    if not ready:
        try:
            dash.request("POST", "/api/library/download", {"id": copy, "replace": False})
        except AgentError as error:
            if "already being downloaded" not in str(error):
                raise
        deadline = clock() + DOWNLOAD_TIMEOUT_S
        stage = None
        while True:
            sleep(2.0)
            item = _item(dash.request("GET", "/api/library"), copy) or {}
            found_job = item.get("job")
            got: dict[str, Any] = found_job if isinstance(found_job, dict) else {}
            if got.get("stage") and got.get("stage") != stage:
                stage = got["stage"]
                report(stage=stage if stage != "done" else "registering")
            status = got.get("status")
            if status == "done":
                said = str(got.get("message") or "Downloaded")
                break
            if status == "conflict":
                with contextlib.suppress(AgentError):
                    dash.open_page({"view": "experiments"})
                raise AgentError(
                    "The folder on the machine holds another revision and saved sessions, so "
                    "nothing was changed. Choose Update the files, keep the data on the "
                    "dashboard's Experiments page (open there now), or run the folder as it is."
                )
            if status == "failed":
                raise AgentError(str(got.get("message") or "The download failed"))
            if clock() > deadline:
                raise AgentError(
                    "The copy was not ready within 40 minutes; the dashboard carries on with it"
                )
        if not item.get("project"):
            item = _item(dash.request("GET", "/api/library"), copy) or item
    project = item.get("project")
    if not isinstance(project, str) or not project:
        raise AgentError(f"{title} is on the machine but the dashboard did not register it")
    report(stage="opening")
    page, opened = dash.open_page({"project": project, "view": "run", "rig": rig or ""})
    where = (
        "Its Run page is open in the browser there"
        if opened
        else ("No browser could be opened there; open the dashboard on the machine")
    )
    return (f"{said.rstrip('.')}. {where}" + (f", with rig config {rig}." if rig else ".")), page


# ---------------------------------------------------------------------- the agent
class Agent:
    """The loop: ask for this machine's jobs, do each in a worker thread while the loop goes
    on telling the platform it is alive. ``client_factory`` and ``dashboard`` are replaceable."""

    def __init__(
        self,
        state_dir: Path,
        *,
        client_factory: Callable[[LibrarySource], Any] = LibraryClient,
        dashboard: Dashboard | None = None,
        log: Callable[[str], None] = print,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.state_dir = Path(state_dir)
        self._client_factory = client_factory
        self.dashboard = dashboard or Dashboard(self.state_dir)
        self.log = log
        self._sleep = sleep
        self._busy: str | None = None
        self._worker: threading.Thread | None = None
        self._failures = 0

    def connection(self) -> LibrarySource:
        """The library connection, read again on every poll (a reconnect takes effect)."""
        try:
            source = library.load_source(self.state_dir)
        except LibraryError as error:
            raise ConnectionProblem(str(error)) from None
        if source is None:
            raise ConnectionProblem(
                "No library is connected here. Make a token on the platform's Machines page and "
                "run: alhazen library connect <address> --token <token>"
            )
        if source.auth != "bearer":
            raise ConnectionProblem(
                "The agent needs a machine token. Make one on the platform's Machines page and "
                "run: alhazen library connect <address> --token <token>"
            )
        return source

    def status(self) -> dict[str, Any]:
        return {
            "agent": __version__,
            "alhazen": __version__,
            "system": system_name(),
            "dashboard": self.dashboard.is_open(),
            "busy": self._busy,
        }

    def step(self) -> float:
        """One poll; starts a job it was handed. Returns the seconds to wait."""
        client = self._client_factory(self.connection())
        answer = client.agent_poll(self.status())
        self._failures = 0
        wait = answer.get("intervalS")
        wait = float(wait) if isinstance(wait, (int, float)) else 5.0
        for job in answer.get("jobs") or []:
            if self._busy is None:
                self._start(client, job)
        return min(MAX_WAIT_S, max(MIN_WAIT_S, wait))

    def _start(self, client: Any, raw: Any) -> None:
        job_id = raw.get("id") if isinstance(raw, dict) else None
        self._busy = job_id if isinstance(job_id, str) and JOB_ID.match(job_id) else None
        if self._busy is None:
            return
        self._worker = threading.Thread(
            target=self.work, args=(client, raw), daemon=True, name="machine-job"
        )
        self._worker.start()

    def work(self, client: Any, raw: dict[str, Any]) -> None:
        """Do one job and report its outcome (also called directly by tests)."""
        job_id = str(raw.get("id"))
        try:

            def report(stage: str | None = None, message: str | None = None) -> None:
                with contextlib.suppress(LibraryError):
                    client.agent_report(
                        job_id, {"status": "running", "stage": stage, "message": message}
                    )

            try:
                job = check_job(raw)
                self.log(
                    f"job {job_id}: {job['kind']}" + (f" {job['copy']}" if "copy" in job else "")
                )
                report(stage="starting")
                message, url = do_job(job, self.dashboard, report)
                outcome: dict[str, Any] = {"status": "done", "message": message, "url": url}
            except AgentError as error:
                outcome = {"status": "failed", "message": str(error)}
            except Exception as error:  # noqa: BLE001 - every job ends with a report
                outcome = {"status": "failed", "message": f"Unexpected error: {error!r}"[:300]}
            self.log(f"job {job_id}: {outcome['status']}: {outcome['message']}")
            for _ in range(3):
                try:
                    client.agent_report(job_id, outcome)
                    break
                except LibraryError as error:
                    self.log(f"job {job_id}: could not report ({error}); trying again")
                    self._sleep(2.0)
        finally:
            self._busy = None

    def run_forever(self, *, once: bool = False) -> int:
        """Poll until stopped. Returns an exit code for a problem the agent cannot outwait."""
        while True:
            try:
                wait = self.step()
            except ConnectionProblem as problem:
                self.log(f"AGENT: {problem}")
                return EXIT_NO_CONNECTION
            except AgentUnsupported as error:
                self.log(f"AGENT: {error}")
                return EXIT_UNSUPPORTED
            except LibraryError as error:
                status = getattr(error, "status", None)
                if status in (401, 403):
                    self.log(f"AGENT: {error}")
                    return EXIT_REFUSED
                self._failures += 1
                wait = min(MAX_BACKOFF_S, 5.0 * 2 ** min(self._failures - 1, 5))
                if status == 429:
                    wait = MIN_WAIT_S
                self.log(f"agent: {error}; asking again in {int(wait)} s")
            if once:
                if self._worker is not None:
                    self._worker.join()
                return 0
            self._sleep(wait)


class ConnectionProblem(Exception):
    """No usable library connection: the agent cannot ask anything."""


# ---------------------------------------------------------------------- one agent per folder
@contextlib.contextmanager
def agent_lock(state_dir: Path) -> Iterator[None]:
    """One agent per state folder: an OS lock on ``<state>/agent/agent.lock``."""
    folder = Path(state_dir) / AGENT_DIR
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "agent.lock").open("a+b") as lock:
        try:
            if sys.platform == "win32":
                import msvcrt

                lock.write(b"\0")
                lock.flush()
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise AgentRunning(
                f"An agent already runs for {state_dir} (see {folder / 'agent.json'})"
            ) from error
        record = folder / "agent.json"
        record.write_text(
            json.dumps({"pid": os.getpid(), "started": time.ctime(), "alhazen": __version__}),
            encoding="utf-8",
        )
        try:
            yield
        finally:
            record.unlink(missing_ok=True)
            if sys.platform == "win32":
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


class AgentRunning(Exception):
    """Another agent holds this state folder."""


# ---------------------------------------------------------------------- start at login
LABEL = "org.alhazen.machine-agent"
UNIT = "alhazen-machine-agent.service"
TASK = "alhazen machine agent"


def agent_command(state_dir: Path, python: str | None = None) -> list[str]:
    exe = python or sys.executable
    if sys.platform == "win32":
        quiet = Path(exe).with_name("pythonw.exe")
        exe = str(quiet) if quiet.is_file() else exe
    return [exe, "-m", "alhazen", "machine", "agent", "--state-dir", str(state_dir)]


def login_item(
    state_dir: Path,
    *,
    system: str | None = None,
    home: Path | None = None,
    python: str | None = None,
    path_env: str | None = None,
    uid: int | None = None,
) -> dict[str, Any]:
    """What makes the agent start with the person's session on this system: ``{file, text,
    encoding, apply: [command], remove: [command], note}``. Nothing is written here."""
    system = system or system_name()
    home = home or Path.home()
    command = agent_command(state_dir, python)
    log = Path(state_dir) / AGENT_DIR / "agent.log"
    path_env = path_env if path_env is not None else os.environ.get("PATH", "")
    if system == "macOS":
        file = home / "Library" / "LaunchAgents" / f"{LABEL}.plist"
        args = "".join(f"    <string>{_xml(a)}</string>\n" for a in command)
        text = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
            '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
            '<plist version="1.0">\n<dict>\n'
            f"  <key>Label</key><string>{LABEL}</string>\n"
            f"  <key>ProgramArguments</key>\n  <array>\n{args}  </array>\n"
            "  <key>EnvironmentVariables</key>\n  <dict>\n"
            f"    <key>PATH</key><string>{_xml(path_env)}</string>\n  </dict>\n"
            "  <key>RunAtLoad</key><true/>\n"
            "  <key>KeepAlive</key>\n  <dict><key>SuccessfulExit</key><false/></dict>\n"
            "  <key>ThrottleInterval</key><integer>60</integer>\n"
            "  <key>AbandonProcessGroup</key><true/>\n"
            f"  <key>StandardOutPath</key><string>{_xml(str(log))}</string>\n"
            f"  <key>StandardErrorPath</key><string>{_xml(str(log))}</string>\n"
            "</dict>\n</plist>\n"
        )
        domain = f"gui/{uid if uid is not None else _uid()}"
        return {
            "file": file,
            "text": text,
            "encoding": "utf-8",
            "apply": [["launchctl", "bootstrap", domain, str(file)]],
            "remove": [["launchctl", "bootout", domain, str(file)]],
            "note": "a launchd agent: it starts when you log in and again if it stops",
        }
    if system == "Linux":
        file = home / ".config" / "systemd" / "user" / UNIT
        text = (
            "[Unit]\nDescription=alhazen machine agent (platform jobs for this machine)\n"
            "After=network-online.target\n\n[Service]\n"
            f"ExecStart={' '.join(_systemd_quote(a) for a in command)}\n"
            f"Environment={_systemd_quote('PATH=' + path_env)}\n"
            "Restart=on-failure\nRestartSec=60\nRestartPreventExitStatus=2 3 4\n"
            # The dashboard the agent starts outlives the agent (a restart keeps it open).
            "KillMode=process\n\n[Install]\nWantedBy=default.target\n"
        )
        return {
            "file": file,
            "text": text,
            "encoding": "utf-8",
            "apply": [
                ["systemctl", "--user", "daemon-reload"],
                ["systemctl", "--user", "enable", "--now", UNIT],
            ],
            "remove": [["systemctl", "--user", "disable", "--now", UNIT]],
            "note": "a systemd user unit: it starts with your session and again if it fails",
        }
    if system == "Windows":
        file = Path(state_dir) / AGENT_DIR / "alhazen-machine-agent.xml"
        args = " ".join(_windows_quote(a) for a in command[1:])
        text = (
            '<?xml version="1.0" encoding="UTF-16"?>\n'
            '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
            "  <RegistrationInfo><Description>alhazen machine agent</Description>"
            "</RegistrationInfo>\n"
            "  <Triggers><LogonTrigger><Enabled>true</Enabled></LogonTrigger></Triggers>\n"
            '  <Principals><Principal id="Author"><LogonType>InteractiveToken</LogonType>'
            "<RunLevel>LeastPrivilege</RunLevel></Principal></Principals>\n"
            "  <Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>"
            "<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>"
            "<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>"
            "<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>"
            "<RestartOnFailure><Interval>PT1M</Interval><Count>999</Count></RestartOnFailure>"
            "</Settings>\n"
            f'  <Actions Context="Author"><Exec><Command>{_xml(command[0])}</Command>'
            f"<Arguments>{_xml(args)}</Arguments></Exec></Actions>\n"
            "</Task>\n"
        )
        return {
            "file": file,
            "text": text,
            "encoding": "utf-16",
            "apply": [
                ["schtasks", "/Create", "/TN", TASK, "/XML", str(file), "/F"],
                ["schtasks", "/Run", "/TN", TASK],
            ],
            "remove": [["schtasks", "/Delete", "/TN", TASK, "/F"]],
            "note": "a scheduled task: it starts when you log on",
        }
    raise AgentError(
        f"Starting at login is not set up for {platform.system()}; run "
        "`alhazen machine agent` yourself"
    )


def _uid() -> int:
    getuid = getattr(os, "getuid", None)
    return int(getuid()) if getuid else 0


def _xml(text: str) -> str:
    return (
        text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    )


def _systemd_quote(text: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9_@%+=:,./-]+", text):
        return text
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _windows_quote(text: str) -> str:
    return subprocess.list2cmdline([text])


def _shown(command: list[str]) -> str:
    if sys.platform == "win32":
        return subprocess.list2cmdline(command)
    return " ".join(shlex.quote(c) for c in command)


# ---------------------------------------------------------------------- the command line
def add_parser(sub: Any) -> None:
    parser = sub.add_parser("machine", help="the agent that lets the platform run things here")
    actions = parser.add_subparsers(dest="machine_action", required=True)
    agent = actions.add_parser(
        "agent", help="ask the platform for this machine's jobs and do them (keeps running)"
    )
    agent.add_argument("--state-dir", default=None, help="the dashboard's state folder")
    agent.add_argument("--once", action="store_true", help="ask once, do what came, and stop")
    login = actions.add_parser(
        "start-at-login", help="start the agent with your session (prints what it would do)"
    )
    login.add_argument("--state-dir", default=None, help="the dashboard's state folder")
    login.add_argument("--apply", action="store_true", help="also run the command it prints")
    login.add_argument("--remove", action="store_true", help="stop starting the agent at login")
    # `alhazen machine link`: the Live Monitor, read-only, for a terminal window on this
    # computer (alhazen.cli.terminal_link).
    from alhazen.cli.terminal_link import add_arguments as add_link_arguments

    add_link_arguments(
        actions.add_parser(
            "link",
            help="let a terminal window on this computer watch the live monitor (view only)",
        )
    )


def run(args: argparse.Namespace) -> int:
    state = (
        Path(args.state_dir).expanduser() if args.state_dir else default_state_dir()
    ).absolute()
    if args.machine_action == "link":
        from alhazen.cli.terminal_link import run as run_link

        return run_link(state, args)
    if args.machine_action == "agent":
        return _agent(state, once=bool(args.once))
    return _login(state, apply=bool(args.apply), remove=bool(args.remove))


def _agent(state: Path, *, once: bool) -> int:
    def log(text: str) -> None:
        print(time.strftime("%Y-%m-%d %H:%M:%S ") + text, flush=True)

    agent = Agent(state, log=log)
    try:
        source = agent.connection()
    except ConnectionProblem as problem:
        print(f"AGENT: {problem}", file=sys.stderr)
        return EXIT_NO_CONNECTION
    try:
        with agent_lock(state):
            log(
                f"alhazen {__version__} machine agent for {source.label} at {source.origin}; "
                f"dashboard state {state}. Ctrl+C stops it (the dashboard stays open)."
            )
            try:
                return agent.run_forever(once=once)
            except KeyboardInterrupt:
                log("stopped")
                return 0
    except AgentRunning as error:
        print(f"AGENT: {error}", file=sys.stderr)
        return 1


def _login(state: Path, *, apply: bool, remove: bool) -> int:
    try:
        item = login_item(state)
    except AgentError as error:
        print(f"AGENT: {error}", file=sys.stderr)
        return 1
    file: Path = item["file"]
    if remove:
        commands = item["remove"]
        print(f"To stop starting the agent at login ({item['note']}):")
    else:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(item["text"], encoding=item["encoding"])
        (state / AGENT_DIR).mkdir(parents=True, exist_ok=True)
        print(f"Wrote {file} ({item['note']}).")
        commands = item["apply"]
        print("To turn it on:" if not apply else "Turning it on:")
    for command in commands:
        print("  " + _shown(command))
    if not apply:
        print("Run that yourself, or run this again with --apply.")
        return 0
    for command in commands:
        done = subprocess.run(command, capture_output=True, text=True, check=False)
        out = (done.stdout + done.stderr).strip()
        print(f"{_shown(command)}: exit {done.returncode}" + (f"\n  {out}" if out else ""))
        if done.returncode != 0:
            return 1
    if remove:
        file.unlink(missing_ok=True)
        print(f"Removed {file}.")
    return 0
