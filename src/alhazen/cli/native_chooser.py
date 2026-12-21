"""The operating system's own folder or file chooser, for the dashboard's Browse… keys.

A browser cannot hand a page a folder's full path, so the page asks the
dashboard (POST /api/manage/choose-path) and the dashboard opens the chooser
on the computer it runs on: the one the operator sits at when the page is
open in a browser on the same machine.

The chooser runs in a short-lived process of its own, never in the server:
Tk and the platform dialogs want a main thread and an event loop, and a
request is answered on a worker thread. The pickers, in the order each
platform tries them:

- Windows: tkinter (the Explorer dialog), then PowerShell's Windows Forms dialog.
- macOS: ``osascript``'s ``choose folder`` (the Finder panel, brought to the front), then tkinter.
- Linux: the desktop's own dialog (``kdialog`` on KDE, else ``zenity``), then tkinter.

A picker that is not installed, or that cannot open, passes to the next. When
none can open, or the request is not from this computer, or the dashboard's
session has no display, the answer says why and the page offers its line to
type the path instead.

The answer is one of::

    {"available": True, "path": "<absolute path>"}
    {"available": True, "cancelled": True}
    {"available": False, "reason": "<one sentence>"}
"""

from __future__ import annotations

import ipaddress
import json
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Protocol

from alhazen.cli.people import Conflict


class Headers(Protocol):
    """A request's headers, read by name: http.server's own, or a dict."""

    def get(self, name: str, /) -> Any: ...


KINDS = ("folder", "file")
# A chooser nobody answers is taken down after this long, as if it was cancelled.
TIMEOUT_S = 15 * 60
# The exit code by which the tkinter process says "no tkinter, or no window could be opened".
TK_UNAVAILABLE = 3
# A request that came through a proxy or a tunnel names where it came from in one of these.
FORWARD_HEADERS = ("Forwarded", "X-Forwarded-For", "X-Forwarded-Host", "X-Real-IP")

# kind, title and start folder are argv[1:4]; the answer is JSON on stdout.
TK_SCRIPT = """
import json, sys
try:
    import tkinter
    from tkinter import filedialog
    root = tkinter.Tk()
except Exception:
    sys.exit(3)
kind, title, start = sys.argv[1:4]
# The dialog opens where its parent is. A withdrawn root sits at a corner of the
# screen, and took the dialog there with it: the root is one point in the middle
# of the screen instead, on top, with nothing of it to see.
for name, value in (("-alpha", 0.0), ("-topmost", True)):
    try:
        root.attributes(name, value)
    except Exception:
        pass
try:
    root.overrideredirect(True)
except Exception:
    pass
x = max(root.winfo_screenwidth() // 2, 0)
y = max(root.winfo_screenheight() // 2, 0)
root.geometry("1x1+%d+%d" % (x, y))
root.deiconify()
root.update()
root.lift()
root.focus_force()
options = {"title": title}
if sys.platform == "darwin":
    # A panel with a parent is a sheet hung from that window. Without one it is
    # the panel every application shows, in the middle of the screen. It has no
    # title bar, so the title is its message.
    options["message"] = title
else:
    options["parent"] = root
if start:
    options["initialdir"] = start
if kind == "folder":
    path = filedialog.askdirectory(mustexist=True, **options)
else:
    path = filedialog.askopenfilename(**options)
root.destroy()
sys.stdout.write(json.dumps({"path": str(path or "")}))
"""

# The title and the start folder travel in the environment, never in the script's text.
POWERSHELL_SCRIPT = """
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Windows.Forms
$owner = New-Object System.Windows.Forms.Form
$owner.TopMost = $true
$owner.ShowInTaskbar = $false
$owner.Opacity = 0
$owner.Show()
$owner.Activate()
if ($env:ALHAZEN_CHOOSE_KIND -eq 'folder') {
    $dialog = New-Object System.Windows.Forms.FolderBrowserDialog
    $dialog.Description = $env:ALHAZEN_CHOOSE_TITLE
    $dialog.ShowNewFolderButton = $false
    if ($env:ALHAZEN_CHOOSE_START) { $dialog.SelectedPath = $env:ALHAZEN_CHOOSE_START }
    $result = $dialog.ShowDialog($owner)
    $chosen = $dialog.SelectedPath
} else {
    $dialog = New-Object System.Windows.Forms.OpenFileDialog
    $dialog.Title = $env:ALHAZEN_CHOOSE_TITLE
    if ($env:ALHAZEN_CHOOSE_START) { $dialog.InitialDirectory = $env:ALHAZEN_CHOOSE_START }
    $result = $dialog.ShowDialog($owner)
    $chosen = $dialog.FileName
}
$owner.Close()
if ($result -eq [System.Windows.Forms.DialogResult]::OK) { [Console]::Out.Write($chosen) }
"""


# argv: kind, title, start folder. System Events is asked to show the panel because it can
# come to the front, so the panel is not left behind the browser; when it may not be asked
# (macOS wants the person's leave for that), osascript shows the panel itself. -128 is
# "User canceled", and is passed on. The panel can stay open longer than the two minutes
# AppleScript waits for another application, hence the timeout.
def _osascript_ask(indent: str) -> tuple[str, ...]:
    return tuple(
        indent + line
        for line in (
            'if theKind is "folder" then',
            "if theFolder is missing value then",
            "set theChoice to choose folder with prompt theTitle",
            "else",
            "set theChoice to choose folder with prompt theTitle default location theFolder",
            "end if",
            "else",
            "if theFolder is missing value then",
            "set theChoice to choose file with prompt theTitle",
            "else",
            "set theChoice to choose file with prompt theTitle default location theFolder",
            "end if",
            "end if",
        )
    )


OSASCRIPT_LINES = (
    "on run argv",
    "set theKind to item 1 of argv",
    "set theTitle to item 2 of argv",
    "set theStart to item 3 of argv",
    "set theFolder to missing value",
    'if theStart is not "" then set theFolder to POSIX file theStart',
    "set theChoice to missing value",
    "try",
    f"with timeout of {TIMEOUT_S + 60} seconds",
    'tell application "System Events"',
    "activate",
    *_osascript_ask(""),
    "end tell",
    "end timeout",
    "on error theMessage number theNumber",
    "if theNumber is -128 then error number -128",
    "activate",
    *_osascript_ask(""),
    "end try",
    "return POSIX path of theChoice",
    "end run",
)


class Unavailable(Exception):
    """This picker cannot open here; the next one is tried."""


Run = Callable[..., "subprocess.CompletedProcess[str]"]


def is_loopback(client: str) -> bool:
    """Whether a request's peer address is this computer itself."""
    try:
        address = ipaddress.ip_address(client.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_loopback


def no_display_reason(platform: str, env: Mapping[str, str]) -> str:
    """Why the dashboard's session cannot show a window; '' when it can."""
    has_x = bool(env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"))
    if platform.startswith(("win", "darwin")):
        # Started over SSH: there is a desktop, and it is not this session's.
        if any(env.get(name) for name in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")) and not has_x:
            return "The dashboard was started over SSH, where no window can be opened."
        return ""
    if not has_x:
        return "The dashboard runs without a display, so no window can be opened."
    return ""


def _start_folder(start: str) -> str:
    """Where the chooser opens: the given folder (a file's folder), else the home folder."""
    for candidate in (start, str(Path.home())):
        if not candidate:
            continue
        try:
            path = Path(candidate).expanduser()
            if path.is_file():
                path = path.parent
            if path.is_dir():
                return str(path)
        except OSError:
            continue
    return ""


class NativeChooser:
    """Opens one chooser at a time on this computer and says what was chosen."""

    def __init__(
        self,
        *,
        platform: str | None = None,
        env: Mapping[str, str] | None = None,
        run: Run = subprocess.run,
        which: Callable[[str], str | None] = shutil.which,
        executable: str | None = None,
    ) -> None:
        self.platform = sys.platform if platform is None else platform
        self.env = os.environ if env is None else env
        self._run = run
        self._which = which
        self.executable = sys.executable if executable is None else executable
        self._open = threading.Lock()

    # -- the request -------------------------------------------------------------------

    def choose(
        self,
        body: Mapping[str, Any],
        *,
        client: str,
        headers: Headers | None = None,
    ) -> dict[str, Any]:
        """POST /api/manage/choose-path: {kind: 'folder'|'file', title, start}."""
        kind = body.get("kind", "folder")
        if kind not in KINDS:
            raise ValueError("A chooser is for a folder or a file")
        title = body.get("title") or ""
        start = body.get("start") or ""
        if not isinstance(title, str) or not isinstance(start, str):
            raise ValueError("A chooser's title and start folder are text")
        title = " ".join(title.split())[:120] or (
            "Choose a folder" if kind == "folder" else "Choose a file"
        )
        what = f"The {kind} chooser"
        forwarded = headers is not None and any(headers.get(name) for name in FORWARD_HEADERS)
        if forwarded or not is_loopback(client):
            return _unavailable(
                f"{what} opens on the computer that runs the dashboard, "
                "and this browser is on another one."
            )
        reason = no_display_reason(self.platform, self.env)
        if reason:
            return _unavailable(reason)
        if not self._open.acquire(blocking=False):
            raise Conflict("A chooser is already open on this computer. Answer it first.")
        try:
            return self._choose(kind, title, _start_folder(start))
        finally:
            self._open.release()

    def _choose(self, kind: str, title: str, start: str) -> dict[str, Any]:
        for picker in self.pickers():
            try:
                chosen = picker(kind, title, start)
            except Unavailable:
                continue
            chosen = chosen.strip("\r\n")
            if not chosen:
                return {"available": True, "cancelled": True}
            return {"available": True, "path": chosen}
        return _unavailable(f"No {kind} chooser was found on this computer.")

    def pickers(self) -> list[Callable[[str, str, str], str]]:
        """The pickers this platform has, in the order they are tried."""
        if self.platform.startswith("win"):
            return [self._tkinter, self._powershell]
        if self.platform == "darwin":
            return [self._osascript, self._tkinter]
        desktop = (self.env.get("XDG_CURRENT_DESKTOP") or "").lower()
        own = (
            [self._kdialog, self._zenity]
            if "kde" in desktop or self.env.get("KDE_FULL_SESSION")
            else [self._zenity, self._kdialog]
        )
        return [*own, self._tkinter]

    # -- the pickers: the chosen path, '' when cancelled, Unavailable when it cannot open ----

    def _call(
        self, command: list[str], extra_env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        options: dict[str, Any] = {}
        if self.platform.startswith("win"):
            # No console window flashes up beside the chooser.
            options["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            return self._run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                stdin=subprocess.DEVNULL,
                timeout=TIMEOUT_S,
                check=False,
                env={**self.env, **extra_env} if extra_env else None,
                **options,
            )
        except subprocess.TimeoutExpired:
            # Nobody answered: the chooser was taken down, which is a cancel.
            return subprocess.CompletedProcess(command, 0, "", "")
        except OSError as exc:
            raise Unavailable(str(exc)) from exc

    def _tkinter(self, kind: str, title: str, start: str) -> str:
        if not self.executable:
            raise Unavailable("no interpreter")
        done = self._call([self.executable, "-c", TK_SCRIPT, kind, title, start])
        if done.returncode != 0:
            raise Unavailable(f"tkinter exited {done.returncode}")
        try:
            path = json.loads(done.stdout or "{}").get("path", "")
        except (ValueError, AttributeError) as exc:
            raise Unavailable("tkinter gave no answer") from exc
        return path if isinstance(path, str) else ""

    def _powershell(self, kind: str, title: str, start: str) -> str:
        shell = self._which("powershell") or self._which("pwsh")
        if not shell:
            raise Unavailable("no PowerShell")
        done = self._call(
            [shell, "-NoProfile", "-NonInteractive", "-STA", "-Command", POWERSHELL_SCRIPT],
            {
                "ALHAZEN_CHOOSE_KIND": kind,
                "ALHAZEN_CHOOSE_TITLE": title,
                "ALHAZEN_CHOOSE_START": start,
            },
        )
        if done.returncode != 0:
            raise Unavailable(f"PowerShell exited {done.returncode}")
        return done.stdout

    def _osascript(self, kind: str, title: str, start: str) -> str:
        tool = self._which("osascript")
        if not tool:
            raise Unavailable("no osascript")
        command = [tool]
        for line in OSASCRIPT_LINES:
            command += ["-e", line]
        done = self._call([*command, kind, title, start])
        if done.returncode != 0:
            # -128 is AppleScript's "User canceled".
            if "-128" in done.stderr:
                return ""
            raise Unavailable(f"osascript exited {done.returncode}")
        path = done.stdout.strip("\r\n")
        return path.rstrip("/") or path

    def _zenity(self, kind: str, title: str, start: str) -> str:
        tool = self._which("zenity")
        if not tool:
            raise Unavailable("no zenity")
        command = [tool, "--file-selection", f"--title={title}"]
        if kind == "folder":
            command.append("--directory")
        if start:
            command.append(f"--filename={start.rstrip('/')}/")
        return self._desktop_dialog(command)

    def _kdialog(self, kind: str, title: str, start: str) -> str:
        tool = self._which("kdialog")
        if not tool:
            raise Unavailable("no kdialog")
        mode = "--getexistingdirectory" if kind == "folder" else "--getopenfilename"
        return self._desktop_dialog([tool, "--title", title, mode, start or "."])

    def _desktop_dialog(self, command: list[str]) -> str:
        """zenity and kdialog: 0 with the path, 1 when cancelled, anything else is a failure."""
        done = self._call(command)
        if done.returncode == 0:
            return done.stdout
        if done.returncode == 1 and "display" not in done.stderr.lower():
            return ""
        raise Unavailable(f"{Path(command[0]).name} exited {done.returncode}")


def _unavailable(reason: str) -> dict[str, Any]:
    return {"available": False, "reason": reason}
