"""The operating system's own folder or file chooser, for the dashboard's Browse… keys.

A browser cannot hand a page a folder's full path, so the page asks the
dashboard (POST /api/manage/choose-path) and the dashboard opens the chooser
on the computer it runs on: the one the operator sits at when the page is
open in a browser on the same machine.

The chooser runs in a short-lived process of its own, never in the server:
Tk and the platform dialogs want a main thread and an event loop, and a
request is answered on a worker thread. The pickers, in the order each
platform tries them:

- Windows: File Explorer's own chooser (``IFileOpenDialog``, asked for through ctypes), owned
  by the browser's window: in front of it, in its middle, active, with no taskbar button,
  and the browser is active again when it closes. Then tkinter, then PowerShell's Windows
  Forms dialog.
- macOS: ``osascript``'s own open panel (made active, with the browser made
  active again afterwards; no other application is asked, so macOS asks no leave), then tkinter.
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
from alhazen.cli.remote_access import NO_BROWSE, remote_source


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

# Windows: File Explorer's chooser, the one every application's Open shows, with FOS_PICKFOLDERS
# for a folder. kind, title and start folder are argv[1:4]; the answer is JSON on stdout.
#
# The chooser is owned by the window in front when it is asked for, which is the browser whose
# Browse… was just pressed. An owned chooser opens over its owner and stays in front of it, is
# the active window from its first moment (a window of a process started in the background is
# otherwise not allowed to take the keyboard), has no taskbar button of its own, and hands the
# keyboard back to its owner when it closes. Explorer opens it at a corner of its owner, or where
# it last was: it is moved to the middle of the browser as it appears, and kept on the screen.
# The numbers are places in the COM interfaces' tables (shobjidl_core.h): IModalWindow::Show 3,
# IFileDialog::SetOptions 9, GetOptions 10, SetFolder 12, SetTitle 17, GetResult 20,
# IShellItem::GetDisplayName 5.
EXPLORER_SCRIPT = """
import json, sys, threading, time
try:
    import ctypes
    from ctypes import wintypes
    kind, title, start = sys.argv[1:4]
    ole32, shell32 = ctypes.OleDLL("ole32"), ctypes.OleDLL("shell32")
    user32, kernel32 = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
    user32.FindWindowExW.restype = user32.MonitorFromWindow.restype = wintypes.HWND
    user32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR,
                                     wintypes.LPCWSTR]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.c_void_p]
    user32.GetWindowRect.argtypes = user32.GetMonitorInfoW.argtypes = [wintypes.HWND,
                                                                       ctypes.c_void_p]
    user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.IsWindowVisible.argtypes = user32.IsIconic.argtypes = [wintypes.HWND]
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]

    class GUID(ctypes.Structure):
        _fields_ = [("a", wintypes.DWORD), ("b", wintypes.WORD), ("c", wintypes.WORD),
                    ("d", ctypes.c_ubyte * 8)]

    def guid(text):
        value = GUID()
        ole32.CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(value))
        return value

    def call(this, index, *args, types=()):
        table = ctypes.cast(this, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
        method = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *types)(table[index])
        return method(this, *args)

    def window_in_front():
        hwnd = user32.GetForegroundWindow()
        if not hwnd or not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return None
        name = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, name, 64)
        # The desktop and the taskbar own nothing.
        if name.value in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
            return None
        return hwnd

    class RECT(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                    ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("all", RECT), ("work", RECT),
                    ("flags", wintypes.DWORD)]

    def chooser_window():
        # The dialog of this process: found by class, since Show() only returns once it is answered.
        hwnd, pid = None, wintypes.DWORD()
        while True:
            hwnd = user32.FindWindowExW(None, hwnd, "#32770", None)
            if not hwnd:
                return None
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == kernel32.GetCurrentProcessId():
                return hwnd

    def centre(hwnd):
        # Over the middle of the window it belongs to, and wholly on that window's screen.
        box, over, screen = RECT(), RECT(), MONITORINFO()
        screen.size = ctypes.sizeof(MONITORINFO)
        user32.GetWindowRect(hwnd, ctypes.byref(box))
        user32.GetMonitorInfoW(user32.MonitorFromWindow(owner or hwnd, 2), ctypes.byref(screen))
        work = screen.work
        if owner:
            user32.GetWindowRect(owner, ctypes.byref(over))
        else:
            over = work
        wide, high = box.right - box.left, box.bottom - box.top
        x = (over.left + over.right - wide) // 2
        y = (over.top + over.bottom - high) // 2
        x = max(work.left, min(x, work.right - wide))
        y = max(work.top, min(y, work.bottom - high))
        # SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE
        user32.SetWindowPos(hwnd, None, x, y, 0, 0, 0x1 | 0x4 | 0x10)

    def keep_centred():
        # Explorer puts the dialog at a corner of its owner: it is moved as it appears.
        try:
            seen = 0
            for _ in range(3000):
                hwnd = chooser_window()
                if hwnd:
                    centre(hwnd)
                    seen += bool(user32.IsWindowVisible(hwnd))
                    # Its own placing can come just after it shows: a few more looks, then it
                    # is the person's to move.
                    if seen > 25:
                        return
                time.sleep(0.004)
        except Exception:
            pass

    owner = window_in_front()
    try:
        ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
    except Exception:
        pass
    ole32.CoInitializeEx(None, 2)
    dialog = ctypes.c_void_p()
    ole32.CoCreateInstance(
        ctypes.byref(guid("{DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7}")), None, 1,
        ctypes.byref(guid("{D57C7288-D4AD-4768-BE02-9D969532D960}")), ctypes.byref(dialog))
    options = wintypes.DWORD()
    call(dialog, 10, ctypes.byref(options), types=(ctypes.POINTER(wintypes.DWORD),))
    # FOS_NOCHANGEDIR, FOS_FORCEFILESYSTEM, FOS_PATHMUSTEXIST; FOS_PICKFOLDERS or FOS_FILEMUSTEXIST.
    wanted = 0x8 | 0x40 | 0x800 | (0x20 if kind == "folder" else 0x1000)
    call(dialog, 9, options.value | wanted, types=(wintypes.DWORD,))
    call(dialog, 17, title, types=(ctypes.c_wchar_p,))
    threading.Thread(target=keep_centred, daemon=True).start()
except Exception:
    sys.exit(3)
if start:
    try:
        folder = ctypes.c_void_p()
        shell32.SHCreateItemFromParsingName(
            ctypes.c_wchar_p(start), None,
            ctypes.byref(guid("{43826D1E-E718-42EE-BC55-A1E261C37BFE}")), ctypes.byref(folder))
        call(dialog, 12, folder, types=(ctypes.c_void_p,))
    except OSError:
        pass
path = ""
try:
    call(dialog, 3, owner, types=(wintypes.HWND,))
    chosen = ctypes.c_void_p()
    call(dialog, 20, ctypes.byref(chosen), types=(ctypes.POINTER(ctypes.c_void_p),))
    name = ctypes.c_wchar_p()
    # SIGDN_FILESYSPATH: the path as Windows writes it, with backslashes.
    call(chosen, 5, 0x80058000, ctypes.byref(name),
         types=(ctypes.c_ulong, ctypes.POINTER(ctypes.c_wchar_p)))
    path = name.value or ""
except OSError as exc:
    # ERROR_CANCELLED as an HRESULT: the person closed the chooser.
    if (exc.winerror or 0) & 0xFFFFFFFF != 0x800704C7:
        sys.exit(3)
sys.stdout.write(json.dumps({"path": path}))
"""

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


# JavaScript for Automation, run by osascript; argv: kind, title, start folder, and the
# name of the file in it that the field holds ('' for none). The panel is an NSOpenPanel
# of osascript's own, so no other application is asked for anything and macOS has no
# leave to ask the person for.
# - resolvesAliases is off: the answer is the path that was picked. A virtual
#   environment's python is a symbolic link, and the panel would otherwise answer with
#   the interpreter it points to, which is not that environment. (Standard Additions'
#   choose file, used before, always resolves.)
# - osascript makes itself the active application first (as an accessory: no Dock icon),
#   and the panel is ordered to the front: it is in front of the browser, in the middle
#   of the screen, and takes the first click.
# - The file the field holds is selected as the panel opens, by its name in the folder
#   (runModalForDirectory:file:), which does not follow a link as a file URL would.
# - When it is answered, the application that was in front before (the browser) is made
#   active again, so the next click on the page is a click and not a way back to it.
# An empty answer is a cancel.
OSASCRIPT_SCRIPT = """
ObjC.import('AppKit');
function giveBack(before) {
  try {
    if (before && !before.isNil()) {
      before.activateWithOptions($.NSApplicationActivateIgnoringOtherApps);
    }
  } catch (e) {}
}
function ask(panel, start, selected) {
  if (start && selected) {
    try { return panel.runModalForDirectoryFile(start, selected); } catch (e) {}
  }
  return panel.runModal;
}
function run(argv) {
  var kind = argv[0], title = argv[1], start = argv[2], selected = argv[3];
  var before = $.NSWorkspace.sharedWorkspace.frontmostApplication;
  var app = $.NSApplication.sharedApplication;
  var panel = $.NSOpenPanel.openPanel;
  panel.canChooseFiles = kind !== 'folder';
  panel.canChooseDirectories = kind === 'folder';
  panel.canCreateDirectories = kind === 'folder';
  panel.allowsMultipleSelection = false;
  panel.resolvesAliases = false;
  panel.message = title;
  panel.prompt = 'Choose';
  if (start) panel.directoryURL = $.NSURL.fileURLWithPathIsDirectory(start, true);
  app.setActivationPolicy($.NSApplicationActivationPolicyAccessory);
  app.activateIgnoringOtherApps(true);
  panel.level = $.NSModalPanelWindowLevel;
  panel.center;
  panel.orderFrontRegardless;
  var answer;
  try {
    answer = ask(panel, start, selected);
  } catch (e) {
    giveBack(before);
    throw e;
  }
  giveBack(before);
  if (answer != $.NSModalResponseOK) return '';
  return ObjC.unwrap(panel.URL.path);
}
"""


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


def _start_place(start: str) -> tuple[str, str]:
    """Where the chooser opens, and the file selected there: the given folder, or a
    file's folder and its name, else the home folder. Nothing is resolved: a link's
    folder is the one it is in, not the one its target is in."""
    for candidate in (start, str(Path.home())):
        if not candidate:
            continue
        try:
            path = Path(candidate).expanduser()
            if path.is_file():
                return str(path.parent), path.name
            if path.is_dir():
                return str(path), ""
        except OSError:
            continue
    return "", ""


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
        if remote_source(headers):
            return _unavailable(NO_BROWSE)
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
            return self._choose(kind, title, *_start_place(start))
        finally:
            self._open.release()

    def _choose(self, kind: str, title: str, start: str, selected: str = "") -> dict[str, Any]:
        """The first picker that can open answers. Its answer is the path that was picked,
        as it was picked: it is never resolved, so a link stays the link."""
        for picker in self.pickers():
            try:
                if picker == self._osascript:
                    chosen = self._osascript(kind, title, start, selected)
                else:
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
            return [self._explorer, self._tkinter, self._powershell]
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

    def _explorer(self, kind: str, title: str, start: str) -> str:
        return self._python_dialog("Explorer", EXPLORER_SCRIPT, kind, title, start)

    def _tkinter(self, kind: str, title: str, start: str) -> str:
        path = self._python_dialog("tkinter", TK_SCRIPT, kind, title, start)
        if self.platform.startswith("win"):
            # Tk writes every path with forward slashes; Windows writes C:\lab\exp.
            path = path.replace("/", "\\")
        return path

    def _python_dialog(self, name: str, script: str, kind: str, title: str, start: str) -> str:
        """A chooser this interpreter opens in a process of its own; {"path": ...} on stdout."""
        if not self.executable:
            raise Unavailable("no interpreter")
        done = self._call([self.executable, "-c", script, kind, title, start])
        if done.returncode != 0:
            raise Unavailable(f"{name} exited {done.returncode}")
        try:
            path = json.loads(done.stdout or "{}").get("path", "")
        except (ValueError, AttributeError) as exc:
            raise Unavailable(f"{name} gave no answer") from exc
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

    def _osascript(self, kind: str, title: str, start: str, selected: str = "") -> str:
        tool = self._which("osascript")
        if not tool:
            raise Unavailable("no osascript")
        command = [tool, "-l", "JavaScript", "-e", OSASCRIPT_SCRIPT]
        done = self._call([*command, kind, title, start, selected if kind == "file" else ""])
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
