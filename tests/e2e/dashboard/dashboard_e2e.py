"""What the end-to-end tests share: a dashboard process, a browser page on it,
and the experiments they register."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import psutil
import yaml

REPO = Path(__file__).resolve().parents[3]
BROWSERS = [
    name.strip()
    for name in os.environ.get("ALHAZEN_E2E_BROWSERS", "chromium").split(",")
    if name.strip()
]
ARTIFACTS = Path(os.environ.get("ALHAZEN_E2E_ARTIFACTS", REPO / ".e2e-artifacts"))
DIALOG = "#u5dialog[open]"
# A page is up: its heading, or the Live session a running session opens on.
LOADED = "main h1, main [data-act=r4-stop]"

# What a run of the harness touched, by kind: the page's handlers (acts), its
# dialog buttons (do), its dialogs, its pages, and the server's routes. The
# last test writes it beside the inventory read from the running page.
COVER: dict[str, set[str]] = {k: set() for k in ("acts", "do", "dialogs", "pages", "routes")}
FOUND: dict[str, set[str]] = {k: set() for k in ("acts", "do", "dialogs")}
# The test that first touched each thing, as "kind name": the matrix names it.
BY: dict[str, str] = {}


def credit(test: str) -> None:
    """What has been touched and has no test to its name yet was touched by this one."""
    for kind, names in COVER.items():
        for name in names:
            BY.setdefault(f"{kind} {name}", test)


# Runs before the page's own scripts on every load: wraps the page's tables of
# actions and dialogs as they fill (some are added late), and tells the test
# what the page has and what ran.
WATCH = """(() => {
  /* One function under two names is one thing: running it by either name runs both. */
  const told = new Set(), wrapped = new WeakSet(), names = new WeakMap();
  const tell = (what, kind, name) => {
    const key = what + kind + name;
    if (told.has(key) || !window.e2eNote) return;
    told.add(key); window.e2eNote(what, kind, name);
  };
  const wrap = (kind, table) => {
    if (!table) return;
    for (const name of Object.keys(table)) {
      const fn = table[name];
      if (typeof fn !== 'function' || wrapped.has(fn)) continue;
      const twins = names.get(fn) || []; names.set(fn, twins); twins.push(name);
      const watched = function (...a) {
        for (const twin of twins) tell('ran', kind, twin);
        return fn.apply(this, a);
      };
      wrapped.add(watched); table[name] = watched; tell('has', kind, name);
    }
  };
  const look = () => {
    wrap('acts', window.K && window.K.acts); wrap('do', window.A && window.A.DO);
    wrap('dialogs', window.U5 && window.U5.dialogs);
  };
  setInterval(look, 100); document.addEventListener('pointerdown', look, true);
  document.addEventListener('keydown', look, true);
})()"""


def note(what: str, kind: str, name: str) -> None:
    (FOUND if what == "has" else COVER)[kind].add(name)


# The routes that do one of several things: by the path's last part, or by the
# "action" they are sent.
BY_ACTION = {
    "/api/manage/people": ("workspace_manage.py", "def people_action"),
    "/api/upload/servers": ("workspace_upload.py", "def _servers_post"),
    "/api/upload/login": ("workspace_upload.py", "def login"),
}
SENT = ("/api/upload/login",)
# A run's own routes, which dashboard.py tells apart by how the path ends.
OF_A_RUN = [
    "GET /api/runs/<id>",
    "GET /api/runs/<id>/live",
    "GET /api/runs/<id>/monitor",
    "GET /api/runs/<id>/monitor-page",
    "GET /api/runs/<id>/monitor/api/*",
    "POST /api/runs/<id>/monitor/api/*",
    "GET /media/*",
    "GET /data-page/*",
]


def route_name(method: str, path: str, body: Any = None) -> str:
    """A request as the inventory names it: no query, no run or config id,
    and the action of a route that does several things."""
    if path.split("?", 1)[0] in SENT and isinstance(body, dict) and body.get("action"):
        return f"{method} {path.split('?', 1)[0]} action={body['action']}"
    path = path.split("?", 1)[0]
    parts = path.split("/")
    if path.startswith("/api/runs/") and len(parts) > 3:
        parts[3] = "<id>"
        if parts[4:6] == ["monitor", "api"]:
            parts = [*parts[:6], "*"]
    if path.startswith(("/media/", "/data-page/")):
        parts = [*parts[:2], "*"]
    return f"{method} {'/'.join(parts)}"


def server_routes() -> list[str]:
    """Every route the dashboard server answers, read from its source: the
    paths dashboard.py compares against, and the sub-routes of the manage,
    upload and data handlers."""
    cli = REPO / "src" / "alhazen" / "cli"
    source = (cli / "dashboard.py").read_text(encoding="utf-8")
    gets, posts = source.index("def do_GET"), source.index("def do_POST")
    routes = set()
    for found in re.finditer(r'path (==|\.startswith\(|\.endswith\()\s*"([^"]+)"', source):
        if found.start() < gets:
            continue
        star = "*" if "starts" in found.group(1) else ""
        routes.add(f"{'GET' if found.start() < posts else 'POST'} {found.group(2)}{star}")
    under = {
        "workspace_manage.py": "/api/manage/",
        "workspace_upload.py": "/api/upload/",
        "workspace_data.py": "/api/data/",
    }
    for name, prefix in under.items():
        handler = ""
        text = (cli / name).read_text(encoding="utf-8")
        for found in re.finditer(r'def (\w+)\(|if route == "([^"]+)"', text):
            if found.group(1):
                handler = found.group(1)
            else:
                routes.add(f"{'POST' if 'post' in handler else 'GET'} {prefix}{found.group(2)}")
    for path, (name, handler) in BY_ACTION.items():
        text = (cli / name).read_text(encoding="utf-8")
        text = text[text.index(handler) :]
        text = re.split(r"\r?\n    def ", text)[0]
        routes.discard(f"POST {path}")
        by = " action=" if path in SENT else "/"
        routes.update(
            f"POST {path}{by}{found.group(1)}"
            for found in re.finditer(r'action == "([^"]+)"', text)
        )
    routes.add("GET /")
    start = source.index("PAGE_ASSETS = {")
    table = source[start : source.index(chr(10) + "}", start)]
    routes.update(
        f"GET {found.group(1)}" for found in re.finditer(r'^    "(/[^"]+)":', table, re.M)
    )
    return sorted(routes | set(OF_A_RUN))


def write_coverage(to: Path) -> dict[str, Any]:
    """Found against exercised, by kind, as the audit's matrix counts them."""

    def reached(route: str) -> bool:
        if route in COVER["routes"]:
            return True
        method, _, path = route.partition(" ")
        stem = path.rstrip("*")
        return path.endswith("*") and any(
            seen.startswith(f"{method} {stem}") for seen in COVER["routes"]
        )

    routes = server_routes()
    report: dict[str, Any] = {"pages": sorted(COVER["pages"])}
    for kind in ("acts", "do", "dialogs"):
        report[kind] = {
            "found": len(FOUND[kind]),
            "exercised": len(COVER[kind] & FOUND[kind]),
            "not exercised": sorted(FOUND[kind] - COVER[kind]),
        }
    report["routes"] = {
        "found": len(routes),
        "exercised": sum(reached(route) for route in routes),
        "not exercised": [route for route in routes if not reached(route)],
        "also requested": sorted(r for r in COVER["routes"] if r not in routes),
    }
    for kind in ("acts", "do", "dialogs"):
        report[kind]["all"] = sorted(FOUND[kind])
    report["routes"]["all"] = routes
    report["by"] = dict(sorted(BY.items()))
    to.parent.mkdir(parents=True, exist_ok=True)
    to.write_text(json.dumps(report, indent=1), encoding="utf-8")
    return report


def wait_for(check: Any, what: str, timeout: float = 30.0, every: float = 0.1) -> Any:
    """The first truthy answer of ``check()`` within ``timeout`` seconds."""
    end = time.monotonic() + timeout
    while True:
        value = check()
        if value:
            return value
        if time.monotonic() > end:
            raise AssertionError(f"Timed out after {timeout:g} s waiting for {what}")
        time.sleep(every)


def scaffold(into: Path, name: str) -> Path:
    """An experiment as ``alhazen new`` writes it. It has no .venv of its own,
    so the dashboard runs it with its own interpreter (src/ is on the path)."""
    subprocess.run(
        [sys.executable, "-m", "alhazen", "new", name, "--into", str(into)],
        check=True,
        capture_output=True,
    )
    return into / name


LADDER = """name: shaping
title: Shaping
description: Look, then hold.
task: ladder-exp
params: task-monkey.yaml
stages:
  - id: look
    title: Look at the dot
    overrides: {fix_window_dva: 8.0}
    success: FIXATED
  - id: hold
    title: Hold
    success: FIXATED
    criterion: {window: 4, min_trials: 2, promote_when: {success_rate: 0.5}}
"""

MONKEY = """subject_kind: monkey
reward:
  by_outcome:
    FIXATED: {n_pulses: 1, pulse_ms: 100, inter_pulse_ms: 100}
fix_window_dva: 4.0
hold_duration: {ms: 300}
paradigm:
  kind: sequence
  n_per_condition: 3
"""


def ladder_experiment(into: Path) -> Path:
    """The scaffold with a training ladder: its params take a subject kind,
    and run.py registers the ladder, as docs/modes.md describes."""
    root = scaffold(into, "ladder_exp")
    task = root / "src" / "ladder_exp" / "task.py"
    text = task.read_text(encoding="utf-8")
    text = text.replace(
        "class LadderExpTaskParams(Model):", "class LadderExpTaskParams(SubjectParams):"
    ).replace(
        "from alhazen.task import phases\n",
        "from alhazen.task import phases\nfrom alhazen.task.subject_kind import SubjectParams\n",
    )
    assert "SubjectParams)" in text and "import SubjectParams" in text
    task.write_text(text, encoding="utf-8")
    run = root / "run.py"
    text = run.read_text(encoding="utf-8")
    text = (
        text.replace("import sys\n", "import sys\nfrom pathlib import Path\n", 1)
        .replace(
            'if __name__ == "__main__":',
            "HERE = Path(__file__).resolve().parent\n"
            'TASKS = {"ladder-exp": (LadderExpTask, HERE / "configs" / "task.yaml")}\n'
            'LADDERS = {"Shaping (monkey)": HERE / "configs" / "training-shaping.yaml"}\n\n'
            'if __name__ == "__main__":',
        )
        .replace("task_class=LadderExpTask,", "tasks=TASKS,\n            ladders=LADDERS,")
    )
    assert "ladders=LADDERS" in text and "LADDERS = {" in text
    run.write_text(text, encoding="utf-8")
    (root / "configs" / "task-monkey.yaml").write_text(MONKEY, encoding="utf-8")
    (root / "configs" / "training-shaping.yaml").write_text(LADDER, encoding="utf-8")
    return root


def copy_experiment(source: Path, target: Path) -> Path:
    shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__", "data*", ".venv"))
    return target


def read_yaml(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def family(pid: int) -> list[psutil.Process]:
    """A process and everything it started, while they live."""
    try:
        root = psutil.Process(pid)
        return [root, *root.children(recursive=True)]
    except psutil.NoSuchProcess:
        return []


class Refused(AssertionError):
    def __init__(self, status: int, reason: str) -> None:
        super().__init__(f"{status}: {reason}")
        self.status = status
        self.reason = reason


class Dashboard:
    """``alhazen dashboard`` as a user starts it, on a state folder of its own."""

    def __init__(self, state: Path, env: dict[str, str] | None = None) -> None:
        self.state = state
        self.env = dict(env or {})
        self.process: subprocess.Popen[bytes] | None = None
        self.url = ""
        self.token = ""
        self.origin = ""
        self.log = state.parent / f"{state.name}-console.log"
        self.seen: list[psutil.Process] = []

    # ---- the process ----
    def start(self, *extra: str, wait: bool = True) -> None:
        self.state.mkdir(parents=True, exist_ok=True)
        record = self.state / "server.json"
        before = record.read_text(encoding="utf-8") if record.exists() else None
        env = dict(os.environ, PYTHONUNBUFFERED="1", **self.env)
        with self.log.open("ab") as out:
            self.process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "alhazen",
                    "dashboard",
                    "--state-dir",
                    str(self.state),
                    "--no-browser",
                    *extra,
                ],
                stdout=out,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                env=env,
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
        if not wait:
            return

        def ready() -> bool:
            if self.process is not None and self.process.poll() is not None:
                raise AssertionError(f"The dashboard exited at once:\n{self.console()}")
            # The record is written before the port is known, then again with the address.
            # Windows refuses a read for the instant the record is being replaced.
            try:
                text = record.read_text(encoding="utf-8")
            except OSError:
                return False
            return text != before and '"url"' in text

        try:
            wait_for(ready, "the dashboard to write server.json")
            self.url = json.loads(record.read_text(encoding="utf-8"))["url"]
            self.origin, _, self.token = self.url.partition("/#token=")
            wait_for(lambda: self._up(), "the dashboard to answer")
        except BaseException:
            self.stop()
            raise

    def _up(self) -> bool:
        try:
            self.get("/api/state")
            return True
        except (OSError, Refused):
            return False

    def console(self) -> str:
        return self.log.read_text(encoding="utf-8", errors="replace") if self.log.exists() else ""

    def tree(self) -> list[psutil.Process]:
        found = family(self.process.pid) if self.process else []
        for one in found:
            if one not in self.seen:
                self.seen.append(one)
        return found

    def survivors(self) -> list[psutil.Process]:
        """Every process this dashboard was ever seen to own that still runs."""
        return [p for p in self.seen if p.is_running() and p.status() != psutil.STATUS_ZOMBIE]

    def stop(self) -> None:
        """End it the hard way, tree and all (a test's own clean-up)."""
        for one in reversed(self.tree()):
            with contextlib.suppress(psutil.NoSuchProcess):
                one.kill()
        if self.process is not None:
            self.process.wait(timeout=20)
        self.process = None

    def shut_down(self) -> None:
        """End it as the page's Shut down does."""
        self.tree()
        self.post("/api/shutdown", {})
        assert self.process is not None
        self.process.wait(timeout=30)
        self.process = None

    def restart(self) -> None:
        if self.process is not None:
            self.shut_down()
        self.start()

    # ---- its API, with the page's own token ----
    def call(self, path: str, body: Any = None, timeout: float = 120.0) -> Any:
        data = None if body is None else json.dumps(body).encode()
        headers = {"X-Alhazen-Token": self.token}
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self.origin + path, data=data, headers=headers)
        COVER["routes"].add(route_name("GET" if data is None else "POST", path, body))
        try:
            with urllib.request.urlopen(request, timeout=timeout) as answer:
                return json.loads(answer.read() or b"null")
        except urllib.error.HTTPError as error:
            text = error.read().decode("utf-8", errors="replace")
            try:
                reason = json.loads(text).get("error", text)
            except ValueError:
                reason = text
            raise Refused(error.code, reason) from None

    def get(self, path: str) -> Any:
        return self.call(path)

    def raw(self, path: str) -> tuple[bytes, Any]:
        """What a GET answers that is no JSON: its bytes and its headers."""
        request = urllib.request.Request(
            self.origin + path, headers={"X-Alhazen-Token": self.token}
        )
        COVER["routes"].add(route_name("GET", path))
        with urllib.request.urlopen(request, timeout=60) as answer:
            return answer.read(), answer.headers

    def post(self, path: str, body: Any) -> Any:
        return self.call(path, body)

    def projects(self) -> list[dict[str, Any]]:
        return self.get("/api/state")["projects"]

    def project(self, name: str) -> dict[str, Any]:
        return next(p for p in self.projects() if p["name"] == name)

    def rigs(self) -> list[dict[str, Any]]:
        return self.get("/api/machine-rigs")["configs"]

    def rig(self, name: str) -> dict[str, Any]:
        return next(r for r in self.rigs() if r["name"] == name)

    def add_rig(self, template: str, name: str | None = None, default: bool = False) -> dict:
        name = name or template.rsplit("/", 1)[-1]
        self.post("/api/machine-rigs/create", {"name": name, "template": template})
        made = self.rig(name)
        if default:
            self.post("/api/machine-rigs/default", {"id": made["id"]})
        return made

    def runs(self) -> list[dict[str, Any]]:
        return self.get("/api/state")["runs"]

    def wait_run(self, run_id: str, timeout: float = 180.0) -> dict[str, Any]:
        def ended() -> dict[str, Any] | None:
            run = self.get(f"/api/runs/{run_id}")
            return run if run.get("status") not in ("running", "starting", "stopping") else None

        return wait_for(ended, f"run {run_id} to end", timeout, 0.5)


class Page:
    """A browser tab on the dashboard, with what the tests read off it."""

    def __init__(self, browser: Any, dashboard: Dashboard, width: int = 1400, height: int = 900):
        self.dashboard = dashboard
        self.context = browser.new_context(viewport={"width": width, "height": height})
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.context.expose_function("e2eNote", note)
        self.context.add_init_script(WATCH)
        self.page = self.context.new_page()
        self.page.set_default_timeout(10000)
        self.errors: list[str] = []
        self.failed: list[tuple[str, str, int]] = []
        self.page.on("pageerror", lambda e: self.errors.append(f"page error: {e}"))
        self.page.on(
            "console",
            lambda m: self.errors.append(f"console: {m.text}") if m.type == "error" else None,
        )
        self.context.on("response", self._response)
        # A download has no response the page is told of; what was asked for is counted.
        self.context.on("request", self._request)
        self.open()

    def _request(self, request: Any) -> None:
        path = request.url.removeprefix(self.dashboard.origin)
        if path.startswith("/") and request.url != path:
            sent = None
            if request.method == "POST":
                with contextlib.suppress(Exception):
                    sent = request.post_data_json
            COVER["routes"].add(route_name(request.method, path, sent))

    def _response(self, response: Any) -> None:
        path = response.url.removeprefix(self.dashboard.origin)
        if "/api/" in response.url and response.status >= 400:
            path = response.url.split("/api/", 1)[1]
            self.failed.append((response.request.method, "/api/" + path, response.status))

    def open(self, route: str = "") -> None:
        # From a blank tab: the same address with only its fragment changed is no new load.
        self.page.goto("about:blank")
        self.page.goto(self.dashboard.url)
        self.page.wait_for_selector(LOADED)
        self.settle()
        if route:
            self.go(route)

    def forget(self) -> None:
        """Take what the page has said so far as read (checked first by the caller): a page left
        open while the dashboard is started again logs the refused connections, as it should."""
        self.settle()
        assert self.errors == [], self.errors
        self.page.goto("about:blank")

    def go(self, route: str) -> None:
        """A page of the dashboard by its hash route, e.g. ``#/setup?project=...``."""
        self.page.evaluate("h => { location.hash = h }", route)
        self.settle()
        COVER["pages"].add(self.page.evaluate("location.hash").split("?")[0])

    def reload(self) -> None:
        self.page.reload()
        self.page.wait_for_selector(LOADED)
        self.settle()

    def settle(self, ms: int = 400) -> None:
        self.page.wait_for_load_state("networkidle")
        self.page.wait_for_timeout(ms)

    def api(self, path: str, body: Any = None) -> Any:
        """The page's own fetch (its token, its error handling)."""
        script = (
            "([p, b]) => Boot.api(p, b === null ? undefined : b)"
            ".catch(e => ({__error: e.message, __status: e.status ?? null}))"
        )
        return self.page.evaluate(script, [path, body])

    # ---- reading ----
    def text(self, selector: str = "main") -> str:
        return self.page.inner_text(selector)

    def dialog(self) -> Any:
        return self.page.locator(DIALOG)

    def dialog_open(self) -> bool:
        return self.dialog().count() > 0

    def dialog_text(self) -> str:
        return self.dialog().inner_text()

    # ---- acting ----
    def open_dialog(self, name: str, within: str = "main") -> Any:
        self.page.click(f"{within} [data-act=open][data-name='{name}']")
        self.page.wait_for_selector(DIALOG)
        self.settle()
        COVER["dialogs"].add(name)
        return self.dialog()

    def do(self, action: str) -> None:
        """A dialog's button, by what it does (``cfg-use``, ``cfg-update``...)."""
        self.page.click(f"{DIALOG} [data-do='{action}']")
        self.settle()

    def act(self, action: str, arg: str | None = None, within: str = "body") -> None:
        selector = f"{within} [data-act='{action}']" + (f"[data-arg='{arg}']" if arg else "")
        self.page.click(selector)
        self.settle()

    def field(self, path: str) -> Any:
        """An editor's field by its dotted path (``paradigm.n_per_condition``)."""
        return self.page.locator(f"{DIALOG} [data-fld='{path}']").first

    def done(self, action: str, timeout: float = 30.0) -> None:
        """A dialog's button that ends it: pressed, and the dialog is gone."""
        self.do(action)
        try:
            self.page.wait_for_selector(DIALOG, state="detached", timeout=timeout * 1000)
        except Exception:  # noqa: BLE001 - said with what the dialog shows
            raise AssertionError(
                f"The dialog stayed open after {action}: {self.dialog_text()}"
            ) from None
        self.settle()

    def leaving(self) -> bool:
        """Whether the page is asking about unsaved changes."""
        return self.page.locator("#u5leave[open]").count() > 0

    def close_dialog(self, discard: bool = True) -> None:
        """Escape; a dialog with unsaved changes asks first, and is answered."""
        self.page.keyboard.press("Escape")
        self.page.wait_for_timeout(300)
        if self.leaving():
            self.page.click(f"#u5leave [data-leave={'go' if discard else 'stay'}]")
            self.page.wait_for_timeout(300)

    def close(self, artifacts: Path | None = None) -> None:
        if artifacts is not None:
            artifacts.parent.mkdir(parents=True, exist_ok=True)
            # The page may be gone; the trace is still kept.
            with contextlib.suppress(Exception):
                self.page.screenshot(path=str(artifacts) + ".png", full_page=True)
            self.context.tracing.stop(path=str(artifacts) + "-trace.zip")
        else:
            self.context.tracing.stop()
        self.context.close()

    def type_path(self, field: str, path: str) -> None:
        """A path typed into its box, and the box left: what someone does without Browse…."""
        box = self.page.locator(f"{DIALOG} [data-fld='{field}'] .path5 input")
        box.fill(path)
        box.press("Tab")
        self.settle()

    def menu(self, label: str, item: str) -> None:
        """A row's "More actions" menu, by the row's name, and one of its items."""
        self.page.click(f"main button[aria-label='More actions for {label}']")
        self.page.locator("[role=menu]:visible [role=menuitem]", has_text=item).first.click()
        self.settle()

    def said(self) -> str:
        """What the page is saying outside its text: toasts and alerts."""
        script = (
            "[...document.querySelectorAll('[role=alert], [role=status], .toast5, .toast')]"
            ".filter(e => !e.hidden && e.getClientRects().length)"
            ".map(e => e.innerText.trim()).filter(Boolean)"
        )
        return " / ".join(self.page.evaluate(script))

    def wait_text(self, text: str, selector: str = "main", timeout: float = 15.0) -> None:
        """Until ``selector`` shows ``text``: a page still reading says so by not having it."""
        try:
            self.page.locator(selector, has_text=text).first.wait_for(timeout=timeout * 1000)
        except Exception:  # noqa: BLE001 - said with what is shown instead
            shown = self.page.inner_text(selector)[:1500]
            raise AssertionError(f"{selector} never showed {text!r}; it shows: {shown}") from None

    # ---- forms ----
    def fill(self, path: str, value: str) -> None:
        """Type into a dialog's text, number or area field, as a person does: then leave it."""
        box = (
            self.page.locator(f"{DIALOG} [data-fld='{path}']")
            .locator("input[data-fpath], textarea[data-fpath]")
            .first
        )
        box.fill(value)
        box.dispatch_event("change")

    def choose(self, path: str, label: str) -> None:
        """One option of a dialog's list field, by the words it shows."""
        self.page.click(f"{DIALOG} [data-fld='{path}'] .lb5-btn")
        self.page.locator("[role=listbox]:visible [role=option]", has_text=label).first.click()
        self.page.wait_for_timeout(150)

    def value(self, path: str) -> str:
        """What a dialog's field holds now."""
        box = (
            self.page.locator(f"{DIALOG} [data-fld='{path}']")
            .locator("input[data-fpath], textarea[data-fpath], select[data-fpath]")
            .first
        )
        return box.input_value()

    def refusals(self) -> dict[str, str]:
        """The fields of the open dialog that say something is wrong, and what they say."""
        script = (
            "[...document.querySelectorAll('#u5dialog [data-ferr]')].filter(n => !n.hidden)"
            ".map(n => [n.closest('[data-fld]').dataset.fld, n.textContent.trim()])"
        )
        return dict(self.page.evaluate(script))

    def changed(self) -> list[str]:
        """The fields of the open dialog marked Changed."""
        script = (
            "[...document.querySelectorAll('#u5dialog [data-fchg]')].filter(n => !n.hidden)"
            ".map(n => n.closest('[data-fld]').dataset.fld)"
        )
        return list(self.page.evaluate(script))

    def pick(self, menu: str, item: str) -> None:
        """A menu by its name (``data-menu``) and one of its items, by its words."""
        self.page.click(f"[data-menu='{menu}']")
        self.page.locator("[role=menu]:visible [role=menuitem]", has_text=item).first.click()
        self.settle()


def answer_chooser(path: str | None, timeout: float = 40.0) -> threading.Thread:
    """Answer File Explorer's own chooser as someone at the desk does: type the folder into
    its box and press its key, or press Cancel (``path`` None). Windows only; the dialog is
    found among the desktop's windows, so it needs the real desktop."""
    import ctypes
    from ctypes import wintypes

    user = ctypes.windll.user32  # type: ignore[attr-defined]
    each = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def kind(window: int) -> str:
        name = ctypes.create_unicode_buffer(64)
        user.GetClassNameW(window, name, 64)
        return name.value

    def windows(parent: int | None) -> list[int]:
        found: list[int] = []

        @each
        def take(window: int, _: int) -> bool:
            found.append(window)
            return True

        if parent is None:
            user.EnumWindows(take, 0)
        else:
            user.EnumChildWindows(parent, take, 0)
        return found

    def dialog() -> int | None:
        for window in windows(None):
            if kind(window) == "#32770" and user.IsWindowVisible(window):
                inside = windows(window)
                if any(kind(w) == "DirectUIHWND" for w in inside):
                    return window
        return None

    def answer() -> None:
        box = wait_for(dialog, "File Explorer's chooser", timeout)
        time.sleep(1.0)  # it fills its list after it shows
        if path is None:
            user.PostMessageW(box, 0x0111, 2, 0)  # WM_COMMAND, IDCANCEL
            return
        entry = next(w for w in windows(box) if kind(w) == "Edit" and user.GetDlgCtrlID(w) == 1152)
        user.SendMessageW(entry, 0x000C, 0, ctypes.c_wchar_p(path))  # WM_SETTEXT
        time.sleep(0.3)
        key = next(w for w in windows(box) if kind(w) == "Button" and user.GetDlgCtrlID(w) == 1)
        user.PostMessageW(key, 0x00F5, 0, 0)  # BM_CLICK on "Select Folder"

    thread = threading.Thread(target=answer, daemon=True)
    thread.start()
    return thread
