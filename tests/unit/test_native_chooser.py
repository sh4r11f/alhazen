"""Browse…'s chooser (native_chooser.py): which picker opens on which
platform, who may ask for it, what a cancel and a failed picker answer, and
the route over real HTTP. No dialog is ever opened: the processes are faked."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import threading

import pytest
from tests.unit import test_workspace_manage as manage

from alhazen.cli import native_chooser
from alhazen.cli.native_chooser import (
    EXPLORER_SCRIPT,
    OSASCRIPT_SCRIPT,
    POWERSHELL_SCRIPT,
    TK_SCRIPT,
    TK_UNAVAILABLE,
    NativeChooser,
    is_loopback,
    no_display_reason,
)
from alhazen.cli.people import Conflict

workspace = manage.workspace
http = manage.http

LINUX = {"DISPLAY": ":0"}


class Processes:
    """A fake subprocess.run: answers by the program's name, records every call."""

    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def __call__(self, command, **options):
        self.calls.append((command, options))
        name = self.name(command)
        answer = self.answers.get(name, (127, "", ""))
        if isinstance(answer, BaseException):
            raise answer
        code, out, err = answer
        return subprocess.CompletedProcess(command, code, out, err)

    @staticmethod
    def name(command):
        if command[1:2] != ["-c"]:
            return command[0]
        return "explorer" if command[2] == EXPLORER_SCRIPT else "tkinter"

    @property
    def names(self):
        return [self.name(command) for command, _ in self.calls]


def chooser(platform, answers, *, env=None, tools=()):
    run = Processes(answers)
    made = NativeChooser(
        platform=platform,
        env=LINUX if env is None else env,
        run=run,
        which=lambda name: name if name in tools else None,
        executable="python",
    )
    return made, run


def tk(path):
    return (0, json.dumps({"path": path}), "")


def ask(made, body=None, client="127.0.0.1", headers=None):
    return made.choose(body or {"kind": "folder"}, client=client, headers=headers)


class TestWhoMayAsk:
    @pytest.mark.parametrize("client", ["127.0.0.1", "127.8.0.1", "::1", "::ffff:127.0.0.1"])
    def test_this_computer_is_loopback(self, client):
        assert is_loopback(client)

    @pytest.mark.parametrize("client", ["192.168.1.20", "10.0.0.5", "fe80::1%eth0", "", "nonsense"])
    def test_another_computer_is_not(self, client):
        assert not is_loopback(client)

    def test_a_browser_on_another_computer_gets_the_reason_and_no_dialog(self):
        made, run = chooser("linux", {"zenity": (0, "/data/exp\n", "")}, tools=("zenity",))
        answer = ask(made, client="192.168.1.20")
        assert answer["available"] is False
        assert "another one" in answer["reason"]
        assert run.calls == []

    @pytest.mark.parametrize("header", native_chooser.FORWARD_HEADERS)
    def test_a_request_through_a_proxy_is_not_from_this_computer(self, header):
        made, run = chooser("linux", {"zenity": (0, "/data/exp\n", "")}, tools=("zenity",))
        answer = ask(made, headers={header: "203.0.113.9"})
        assert answer["available"] is False
        assert run.calls == []

    def test_no_display_gets_the_reason_and_no_dialog(self):
        made, run = chooser("linux", {"zenity": (0, "/x\n", "")}, env={}, tools=("zenity",))
        answer = ask(made)
        assert answer == {
            "available": False,
            "reason": "The dashboard runs without a display, so no window can be opened.",
        }
        assert run.calls == []

    def test_what_counts_as_a_display(self):
        assert no_display_reason("linux", {"WAYLAND_DISPLAY": "wayland-0"}) == ""
        assert no_display_reason("win32", {}) == ""
        assert no_display_reason("darwin", {}) == ""
        assert "SSH" in no_display_reason("darwin", {"SSH_CONNECTION": "a b c d"})
        assert "SSH" in no_display_reason("win32", {"SSH_CLIENT": "a b c"})
        # X forwarding: the window opens where the person is.
        assert no_display_reason("darwin", {"SSH_TTY": "/dev/t", "DISPLAY": ":10"}) == ""

    def test_only_a_folder_or_a_file_can_be_asked_for(self):
        made, _ = chooser("linux", {})
        with pytest.raises(ValueError, match="folder or a file"):
            ask(made, {"kind": "socket"})
        with pytest.raises(ValueError, match="text"):
            ask(made, {"kind": "folder", "title": 3})


class TestWhichPickerOpens:
    def test_windows_opens_explorers_chooser_first(self):
        chosen = "C:\\Experiments ü\\pickertest"
        made, run = chooser("win32", {"explorer": tk(chosen), "tkinter": tk("C:/never")}, env={})
        asked = {"kind": "folder", "title": "Experiment folder", "start": ""}
        assert ask(made, asked) == {"available": True, "path": chosen}
        assert run.names == ["explorer"]
        command, options = run.calls[0]
        # This interpreter runs it: nothing to install, and no Tk needed.
        assert command[:3] == ["python", "-c", EXPLORER_SCRIPT]
        assert command[3:5] == ["folder", "Experiment folder"]
        # What the page sent is an argument, never part of the script's text.
        assert "Experiment folder" not in EXPLORER_SCRIPT
        # No console window beside the chooser.
        assert options["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)

    def test_windows_asks_explorer_for_a_file_too(self):
        made, run = chooser("win32", {"explorer": tk("C:\\Python312\\python.exe")}, env={})
        answer = ask(made, {"kind": "file", "title": "Python interpreter"})
        assert answer == {"available": True, "path": "C:\\Python312\\python.exe"}
        assert run.calls[0][0][3:5] == ["file", "Python interpreter"]

    @pytest.mark.parametrize("failed", [(TK_UNAVAILABLE, "", ""), (0, "not json", ""), OSError()])
    def test_windows_falls_back_to_tkinter_and_its_path_has_backslashes(self, failed):
        made, run = chooser(
            "win32", {"explorer": failed, "tkinter": tk("C:/Experiments ü/pickertest")}, env={}
        )
        assert ask(made) == {"available": True, "path": "C:\\Experiments ü\\pickertest"}
        assert run.names == ["explorer", "tkinter"]

    @pytest.mark.parametrize("platform", ["darwin", "linux"])
    def test_tkinter_paths_are_left_alone_elsewhere(self, platform):
        made, run = chooser(platform, {"tkinter": tk("/Volumes/lab/exp")})
        assert ask(made)["path"] == "/Volumes/lab/exp"
        assert "explorer" not in run.names

    def test_macos_opens_osascript_first(self, tmp_path):
        made, run = chooser(
            "darwin",
            {"osascript": (0, "/Volumes/lab/exp/\n", ""), "tkinter": tk("/never")},
            env={},
            tools=("osascript",),
        )
        body = {"kind": "folder", "title": "Experiment folder", "start": str(tmp_path)}
        assert ask(made, body) == {"available": True, "path": "/Volumes/lab/exp"}
        assert run.names == ["osascript"]
        command, _ = run.calls[0]
        # What the page sent is the script's arguments, never part of its text.
        assert command[-4:] == ["folder", "Experiment folder", str(tmp_path), ""]
        assert command[1:-4] == ["-l", "JavaScript", "-e", OSASCRIPT_SCRIPT]
        assert "Experiment folder" not in OSASCRIPT_SCRIPT

    def test_macos_asks_for_a_file_with_the_same_script(self):
        made, run = chooser(
            "darwin", {"osascript": (0, "/usr/bin/python3\n", "")}, env={}, tools=("osascript",)
        )
        assert ask(made, {"kind": "file"})["path"] == "/usr/bin/python3"
        assert run.calls[0][0][-4] == "file"

    def test_macos_selects_the_file_the_field_holds_by_its_name_in_its_own_folder(self, tmp_path):
        """The field holds a link (a virtual environment's python): the panel opens in the
        link's folder with the link selected, not where its target is."""
        target = tmp_path / "base" / "python3.12"
        target.parent.mkdir()
        target.write_text("")
        link = tmp_path / "venv" / "python"
        link.parent.mkdir()
        try:
            link.symlink_to(target)
        except OSError as exc:  # Windows without the symlink privilege
            pytest.skip(f"cannot create a symlink here: {exc}")
        made, run = chooser(
            "darwin", {"osascript": (0, f"{link}\n", "")}, env={}, tools=("osascript",)
        )
        answer = ask(made, {"kind": "file", "title": "Python interpreter", "start": str(link)})
        assert run.calls[0][0][-4:] == ["file", "Python interpreter", str(link.parent), "python"]
        assert answer == {"available": True, "path": str(link)}
        # A folder chooser selects nothing: the folder is where it opens.
        ask(made, {"kind": "folder", "start": str(link)})
        assert run.calls[1][0][-2:] == [str(link.parent), ""]

    def test_tkinter_is_given_the_kind_the_title_and_the_start_folder(self, tmp_path):
        made, run = chooser("win32", {"tkinter": tk(str(tmp_path))}, env={})
        ask(made, {"kind": "file", "title": "Python   interpreter", "start": str(tmp_path)})
        command, options = run.calls[0]
        assert command[0] == "python"
        assert command[3:] == ["file", "Python interpreter", str(tmp_path)]
        assert options["timeout"] == native_chooser.TIMEOUT_S
        assert options["stdin"] == subprocess.DEVNULL

    def test_a_file_as_the_start_opens_its_folder_and_a_missing_one_the_home_folder(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(native_chooser.Path, "home", lambda: tmp_path)
        (tmp_path / "bin").mkdir()
        (tmp_path / "bin" / "python").write_text("")
        made, run = chooser("win32", {"explorer": tk("")}, env={})
        ask(made, {"kind": "file", "start": str(tmp_path / "bin" / "python")})
        ask(made, {"kind": "file", "start": str(tmp_path / "gone")})
        ask(made, {"kind": "file"})
        assert [command[5] for command, _ in run.calls] == [
            str(tmp_path / "bin"),
            str(tmp_path),
            str(tmp_path),
        ]

    def test_windows_falls_back_to_powershell(self):
        made, run = chooser(
            "win32",
            {"tkinter": (TK_UNAVAILABLE, "", ""), "powershell": (0, "C:\\lab\\exp", "")},
            env={},
            tools=("powershell",),
        )
        assert ask(made, {"kind": "folder", "title": "Experiment folder"})["path"].endswith("exp")
        assert run.names == ["explorer", "tkinter", "powershell"]
        command, options = run.calls[2]
        assert "-STA" in command and command[-1] == POWERSHELL_SCRIPT
        # What the page sent is never part of the script's text.
        assert options["env"]["ALHAZEN_CHOOSE_TITLE"] == "Experiment folder"
        assert options["env"]["ALHAZEN_CHOOSE_KIND"] == "folder"
        assert "Experiment folder" not in POWERSHELL_SCRIPT

    @pytest.mark.parametrize(
        ("answers", "tools", "names"),
        [
            # osascript could not show the panel: not -128, so not a cancel.
            (
                {"osascript": (1, "", "execution error: (-1743)"), "tkinter": tk("/Volumes/lab")},
                ("osascript",),
                ["osascript", "tkinter"],
            ),
            ({"tkinter": tk("/Volumes/lab")}, (), ["tkinter"]),
            (
                {"osascript": OSError("cannot start"), "tkinter": tk("/Volumes/lab")},
                ("osascript",),
                ["osascript", "tkinter"],
            ),
        ],
    )
    def test_macos_falls_back_to_tkinter_when_osascript_fails(self, answers, tools, names):
        made, run = chooser("darwin", answers, env={}, tools=tools)
        assert ask(made) == {"available": True, "path": "/Volumes/lab"}
        assert run.names == names

    def test_the_macos_script_asks_no_other_application(self):
        # Another application (System Events, Finder) would make macOS ask the person
        # whether the terminal may control it. The panel is osascript's own.
        script = OSASCRIPT_SCRIPT
        for name in ("System Events", "Finder", "Application(", "currentApplication"):
            assert name not in script
        assert "var panel = $.NSOpenPanel.openPanel;" in script
        assert "panel.canChooseFiles = kind !== 'folder';" in script
        assert "panel.canChooseDirectories = kind === 'folder';" in script
        assert "panel.allowsMultipleSelection = false;" in script
        assert "panel.message = title;" in script
        assert "if (start) panel.directoryURL = " in script

    def test_the_macos_script_answers_with_the_path_picked_not_what_a_link_points_to(self):
        """A virtual environment's python is a symbolic link. Standard Additions' choose
        file answers with the file it points to (the base interpreter, which has none of
        the environment's packages), and so does an open panel left to resolve aliases."""
        script = OSASCRIPT_SCRIPT
        assert "panel.resolvesAliases = false;" in script
        assert script.index("panel.resolvesAliases = false;") < script.index("answer = ask(")
        for resolving in ("chooseFile", "chooseFolder", "includeStandardAdditions", "resolv"):
            assert resolving not in script.replace("panel.resolvesAliases = false;", "")
        assert "return ObjC.unwrap(panel.URL.path);" in script
        # The file the field holds is selected by its name in the folder, which does not
        # follow a link; a file URL as the panel's directory would.
        assert "panel.runModalForDirectoryFile(start, selected)" in script
        assert "fileURLWithPath(" not in script

    def test_the_macos_script_is_active_while_it_asks_and_gives_the_front_back(self):
        script = OSASCRIPT_SCRIPT
        before = script.index("$.NSWorkspace.sharedWorkspace.frontmostApplication")
        active = script.index("app.activateIgnoringOtherApps(true);")
        front = script.index("panel.orderFrontRegardless;")
        asked = script.index("answer = ask(panel, start, selected);")
        # Who was in front is read before osascript takes the front, and it takes it
        # before the panel opens.
        assert before < active < front < asked
        assert "var app = $.NSApplication.sharedApplication;" in script
        # An accessory: active and in front, with no icon in the Dock.
        assert "app.setActivationPolicy($.NSApplicationActivationPolicyAccessory);" in script
        # Given back on every way out: chosen, cancelled, failed.
        assert "before.activateWithOptions($.NSApplicationActivateIgnoringOtherApps)" in script
        after = script[asked:]
        assert after.count("giveBack(before);") == 2
        assert after.index("giveBack(before);") < after.index("throw e;")
        assert after.index("throw e;") < after.rindex("giveBack(before);")
        assert after.index("if (answer != $.NSModalResponseOK) return '';") > after.rindex(
            "giveBack(before);"
        )

    @pytest.mark.skipif(
        sys.platform != "darwin" or not shutil.which("osacompile"), reason="needs macOS"
    )
    def test_the_macos_script_compiles(self, tmp_path):
        done = subprocess.run(
            [
                "osacompile",
                "-l",
                "JavaScript",
                "-e",
                OSASCRIPT_SCRIPT,
                "-o",
                str(tmp_path / "c.scpt"),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == 0, done.stderr

    @pytest.mark.parametrize(
        ("platform", "env", "tools", "answer"),
        [
            ("darwin", {}, ("osascript",), lambda p: {"osascript": (0, f"{p}\n", "")}),
            ("darwin", {}, (), lambda p: {"tkinter": tk(p)}),
            ("linux", None, ("zenity",), lambda p: {"zenity": (0, f"{p}\n", "")}),
            (
                "linux",
                {"DISPLAY": ":0", "XDG_CURRENT_DESKTOP": "KDE"},
                ("kdialog",),
                lambda p: {"kdialog": (0, f"{p}\n", "")},
            ),
            ("linux", None, (), lambda p: {"tkinter": tk(p)}),
        ],
    )
    @pytest.mark.parametrize("kind", ["file", "folder"])
    def test_a_link_that_was_picked_is_answered_as_the_link(
        self, platform, env, tools, answer, kind, tmp_path
    ):
        """No picker's answer is resolved on its way to the page: the link stays the link."""
        target = tmp_path / "real"
        if kind == "file":
            target.write_text("")
        else:
            target.mkdir()
        link = tmp_path / "link"
        try:
            link.symlink_to(target, target_is_directory=kind == "folder")
        except OSError as exc:  # Windows without the symlink privilege
            pytest.skip(f"cannot create a symlink here: {exc}")
        made, _ = chooser(platform, answer(str(link)), env=env, tools=tools)
        assert ask(made, {"kind": kind}) == {"available": True, "path": str(link)}

    @pytest.mark.parametrize(
        ("answers", "tools"),
        [
            ({"explorer": tk("C:\\lab\\venv\\Scripts\\python.exe")}, ()),
            (
                {
                    "explorer": (3, "", ""),
                    "tkinter": tk("C:/lab/venv/Scripts/python.exe"),
                },
                (),
            ),
            (
                {
                    "explorer": (3, "", ""),
                    "tkinter": (TK_UNAVAILABLE, "", ""),
                    "powershell": (0, "C:\\lab\\venv\\Scripts\\python.exe\r\n", ""),
                },
                ("powershell",),
            ),
        ],
    )
    def test_windows_answers_with_the_path_its_dialog_gave(self, answers, tools):
        made, _ = chooser("win32", answers, env={}, tools=tools)
        assert ask(made, {"kind": "file"})["path"] == "C:\\lab\\venv\\Scripts\\python.exe"

    def test_an_empty_answer_from_osascript_is_a_cancel(self):
        made, run = chooser(
            "darwin",
            {"osascript": (0, "\n", ""), "tkinter": tk("/never")},
            env={},
            tools=("osascript",),
        )
        assert ask(made) == {"available": True, "cancelled": True}
        assert run.names == ["osascript"]


class FakeWindows:
    """ctypes as EXPLORER_SCRIPT uses it, with a COM object that records what it is asked.

    Every interface method is reached by its place in the table, so a call is recorded as
    (place, arguments)."""

    CANCELLED = -2147023673  # HRESULT 0x800704C7, ERROR_CANCELLED

    DIALOG, PID = 9001, 55

    def __init__(
        self,
        *,
        chosen="",
        front=4242,
        front_class="Chrome_WidgetWin_1",
        fail=None,
        front_at=(0, 0, 1600, 1122),
        dialog_at=(8, 0, 808, 600),
        work=(0, 0, 1600, 1160),
    ):
        self.chosen, self.front, self.front_class, self.fail = chosen, front, front_class, fail
        self.at = {front: front_at, self.DIALOG: dialog_at}
        self.work = work
        self.calls: list = []
        self.moved: list = []
        self.placed = threading.Event()

    class Box:
        def __init__(self, value=None):
            self.value = value

    class Anything:
        def __call__(self, *args, **options):
            return self

        def __getattr__(self, name):
            return self

        def __mul__(self, other):
            return self

    def com_error(self, code):
        error = OSError("COM")
        error.winerror = code  # type: ignore[attr-defined]
        return error

    def method(self, index, this, *args):
        self.calls.append((index, args))
        if self.fail == index:
            raise self.com_error(-2147467259)  # E_FAIL
        if index == 10:  # GetOptions: FOS_FILEMUSTEXIST | FOS_PATHMUSTEXIST | FOS_NOCHANGEDIR
            args[0].value = 0x1808
        if index == 3:
            # Show() returns when the chooser is answered: by then it has been placed.
            self.placed.wait(5)
        if index == 3 and not self.chosen:
            raise self.com_error(self.CANCELLED)
        if index == 5:
            args[1].value = self.chosen
        return 0

    def install(self, monkeypatch, argv):
        import types

        any_ = self.Anything()
        fake = types.ModuleType("ctypes")
        wintypes = types.ModuleType("ctypes.wintypes")
        wintypes.DWORD = self.Box  # type: ignore[attr-defined]
        for name in ("WORD", "HWND", "LPWSTR", "LPCWSTR"):
            setattr(wintypes, name, any_)
        for name in ("HRESULT", "c_ubyte", "c_int", "c_uint", "c_long", "c_ulong", "POINTER"):
            setattr(fake, name, any_)
        fake.sizeof = lambda kind: 40  # type: ignore[attr-defined]
        fake.wintypes = wintypes  # type: ignore[attr-defined]
        fake.Structure = object  # type: ignore[attr-defined]
        fake.c_void_p = fake.c_wchar_p = fake.create_unicode_buffer = self.Box  # type: ignore[attr-defined]
        fake.byref = lambda thing: thing  # type: ignore[attr-defined]
        fake.cast = lambda this, kind: [range(64)]  # type: ignore[attr-defined]
        fake.WINFUNCTYPE = lambda *types_: (  # type: ignore[attr-defined]
            lambda index: lambda this, *args: self.method(index, this, *args)
        )

        def class_name(hwnd, buffer, size):
            buffer.value = self.front_class

        def get_foreground_window():
            return self.front

        def fill(rect, edges):
            rect.left, rect.top, rect.right, rect.bottom = edges

        def find_window(parent, after, class_name, title):
            assert class_name == "#32770"
            return self.DIALOG if after is None else None

        def window_pid(hwnd, pid):
            pid.value = self.PID

        def window_rect(hwnd, rect):
            fill(rect, self.at[hwnd])

        def monitor_info(monitor, info):
            assert monitor[0] == "monitor of"
            info.work = types.SimpleNamespace()
            fill(info.work, self.work)

        def set_window_pos(hwnd, after, x, y, wide, high, flags):
            self.moved.append((hwnd, x, y, flags))
            self.placed.set()

        user32 = types.SimpleNamespace(
            GetForegroundWindow=get_foreground_window,
            IsWindowVisible=lambda hwnd: True,
            IsIconic=lambda hwnd: False,
            GetClassNameW=class_name,
            FindWindowExW=find_window,
            GetWindowThreadProcessId=window_pid,
            GetWindowRect=window_rect,
            GetMonitorInfoW=monitor_info,
            MonitorFromWindow=lambda hwnd, flags: ("monitor of", hwnd),
            SetWindowPos=set_window_pos,
        )
        kernel32 = types.SimpleNamespace(GetCurrentProcessId=lambda: self.PID)
        fake.WinDLL = lambda name: {"user32": user32, "kernel32": kernel32}.get(name, any_)  # type: ignore[attr-defined]
        fake.OleDLL = lambda name: any_  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "ctypes", fake)
        monkeypatch.setitem(sys.modules, "ctypes.wintypes", wintypes)
        monkeypatch.setattr(sys, "argv", ["-c", *argv])

    def run(self, monkeypatch, capsys, *argv):
        self.install(monkeypatch, argv)
        exec(compile(EXPLORER_SCRIPT, "<explorer>", "exec"), {})
        return json.loads(capsys.readouterr().out)

    def arguments(self, index):
        return next(args for place, args in self.calls if place == index)


class TestTheExplorerDialog:
    """What the Windows process asks File Explorer for: the script run against a fake COM."""

    SHOW, SET_OPTIONS, SET_FOLDER, SET_TITLE, DISPLAY_NAME = 3, 9, 12, 17, 5
    PICK_FOLDERS, FORCE_FILESYSTEM, FILE_MUST_EXIST = 0x20, 0x40, 0x1000

    def test_it_compiles(self):
        compile(EXPLORER_SCRIPT, "<explorer>", "exec")

    def test_a_folder_is_asked_for_with_pick_folders(self, monkeypatch, capsys):
        windows = FakeWindows(chosen=r"C:\Experiments ü\pickertest")
        answer = windows.run(monkeypatch, capsys, "folder", "Experiment folder", r"C:\lab")
        assert answer == {"path": r"C:\Experiments ü\pickertest"}
        (options,) = windows.arguments(self.SET_OPTIONS)
        assert options & self.PICK_FOLDERS and options & self.FORCE_FILESYSTEM
        # What the dialog already had set is kept.
        assert options & 0x1808 == 0x1808
        assert windows.arguments(self.SET_TITLE) == ("Experiment folder",)
        # The path is the file system's own, backslashes and all (SIGDN_FILESYSPATH).
        assert windows.arguments(self.DISPLAY_NAME)[0] == 0x80058000

    def test_a_file_is_asked_for_without_pick_folders(self, monkeypatch, capsys):
        windows = FakeWindows(chosen=r"C:\Python312\python.exe")
        answer = windows.run(monkeypatch, capsys, "file", "Python interpreter", "")
        assert answer == {"path": r"C:\Python312\python.exe"}
        (options,) = windows.arguments(self.SET_OPTIONS)
        assert not options & self.PICK_FOLDERS and options & self.FILE_MUST_EXIST
        # No start folder: none is set, and Explorer opens where it likes.
        assert self.SET_FOLDER not in [place for place, _ in windows.calls]

    def test_the_browser_in_front_owns_the_chooser(self, monkeypatch, capsys):
        windows = FakeWindows(chosen=r"C:\lab", front=4242)
        windows.run(monkeypatch, capsys, "folder", "Experiment folder", r"C:\lab")
        assert windows.arguments(self.SHOW) == (4242,)
        places = [place for place, _ in windows.calls]
        assert places.index(self.SET_FOLDER) < places.index(self.SHOW)

    @pytest.mark.parametrize(
        ("front_at", "placed"),
        [
            # Over the middle of the browser's window.
            ((0, 0, 1600, 1122), (400, 261)),
            ((100, 100, 1100, 900), (200, 200)),
            # A browser window half off the screen: the chooser stays wholly on it.
            ((1400, 900, 2200, 1500), (800, 560)),
            ((-700, -500, 300, 300), (0, 0)),
        ],
    )
    def test_the_chooser_opens_over_the_middle_of_its_owner(
        self, monkeypatch, capsys, front_at, placed
    ):
        windows = FakeWindows(chosen=r"C:\lab", front_at=front_at)
        windows.run(monkeypatch, capsys, "folder", "Experiment folder", "")
        # Moved only: not resized, not raised over another window, not activated a second time.
        assert windows.moved[0] == (FakeWindows.DIALOG, *placed, 0x1 | 0x4 | 0x10)

    def test_a_chooser_with_no_owner_opens_in_the_middle_of_the_screen(self, monkeypatch, capsys):
        windows = FakeWindows(chosen=r"C:\lab", front=0)
        windows.run(monkeypatch, capsys, "folder", "Experiment folder", "")
        assert windows.moved[0][1:3] == (400, 280)

    @pytest.mark.parametrize(
        ("front", "front_class"), [(0, ""), (77, "Progman"), (78, "Shell_TrayWnd")]
    )
    def test_the_desktop_and_the_taskbar_own_nothing(self, monkeypatch, capsys, front, front_class):
        windows = FakeWindows(chosen=r"C:\lab", front=front, front_class=front_class)
        assert windows.run(monkeypatch, capsys, "folder", "Experiment folder", "") == {
            "path": r"C:\lab"
        }
        assert windows.arguments(self.SHOW) == (None,)

    def test_a_closed_chooser_is_an_empty_answer(self, monkeypatch, capsys):
        windows = FakeWindows(chosen="")
        assert windows.run(monkeypatch, capsys, "folder", "Experiment folder", "") == {"path": ""}

    @pytest.mark.parametrize("place", [10, 9, 3, 20, 5])
    def test_a_dialog_that_fails_says_so_by_its_exit_code(self, monkeypatch, capsys, place):
        windows = FakeWindows(chosen=r"C:\lab", fail=place)
        with pytest.raises(SystemExit) as stopped:
            windows.run(monkeypatch, capsys, "folder", "Experiment folder", "")
        assert stopped.value.code == TK_UNAVAILABLE
        assert capsys.readouterr().out == ""

    def test_a_start_folder_explorer_cannot_open_is_passed_over(self, monkeypatch, capsys):
        windows = FakeWindows(chosen=r"C:\lab", fail=12)
        answer = windows.run(monkeypatch, capsys, "folder", "Experiment folder", r"Z:\gone")
        assert answer == {"path": r"C:\lab"}

    def test_no_ctypes_is_unavailable(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "ctypes", None)
        monkeypatch.setattr(sys, "argv", ["-c", "folder", "Experiment folder", ""])
        with pytest.raises(SystemExit) as stopped:
            exec(compile(EXPLORER_SCRIPT, "<explorer>", "exec"), {})
        assert stopped.value.code == TK_UNAVAILABLE


class TestTheTkinterDialog:
    """What the tkinter process is told to do; the script is read, not run."""

    def test_it_compiles(self):
        compile(TK_SCRIPT, "<tk>", "exec")

    def test_the_root_is_in_the_middle_of_the_screen_and_never_withdrawn(self):
        assert "root.withdraw" not in TK_SCRIPT
        assert "root.winfo_screenwidth() // 2" in TK_SCRIPT
        assert "root.winfo_screenheight() // 2" in TK_SCRIPT
        assert 'root.geometry("1x1+%d+%d" % (x, y))' in TK_SCRIPT
        placed = TK_SCRIPT.index("root.geometry(")
        assert placed < TK_SCRIPT.index("filedialog.askdirectory(")
        assert placed < TK_SCRIPT.index("filedialog.askopenfilename(")

    def test_the_root_is_on_top_and_shows_nothing(self):
        assert '("-alpha", 0.0), ("-topmost", True)' in TK_SCRIPT
        assert "root.overrideredirect(True)" in TK_SCRIPT

    def test_the_title_is_passed_and_macos_gets_a_panel_of_its_own(self):
        assert 'options = {"title": title}' in TK_SCRIPT
        mac = TK_SCRIPT.index('if sys.platform == "darwin":')
        assert TK_SCRIPT.index('options["message"] = title') > mac
        # No parent on macOS: with one the panel is a sheet hung from the root.
        assert TK_SCRIPT.index('else:\n    options["parent"] = root') > mac

    def test_the_script_places_the_root_before_it_asks(self, monkeypatch, capsys):
        """The script run against a fake tkinter: what it does to the root, in order."""
        import sys
        import types

        done: list = []

        class Root:
            def __getattr__(self, name):
                def call(*args):
                    done.append((name, *args))
                    return {"winfo_screenwidth": 1440, "winfo_screenheight": 900}.get(name)

                return call

        def askdirectory(**options):
            done.append(("askdirectory", options))
            return "/Volumes/lab"

        dialogs = types.SimpleNamespace(askdirectory=askdirectory)
        fake = types.ModuleType("tkinter")
        fake.Tk = Root  # type: ignore[attr-defined]
        fake.filedialog = dialogs  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "tkinter", fake)
        monkeypatch.setitem(sys.modules, "tkinter.filedialog", dialogs)
        monkeypatch.setattr(sys, "argv", ["-c", "folder", "Experiment folder", "/Volumes"])
        monkeypatch.setattr(sys, "platform", "linux")
        exec(compile(TK_SCRIPT, "<tk>", "exec"), {})
        assert json.loads(capsys.readouterr().out) == {"path": "/Volumes/lab"}
        names = [step[0] for step in done]
        assert ("geometry", "1x1+720+450") in done
        assert ("attributes", "-topmost", True) in done and ("attributes", "-alpha", 0.0) in done
        assert "withdraw" not in names
        assert names.index("geometry") < names.index("askdirectory") < names.index("destroy")
        options = done[names.index("askdirectory")][1]
        assert options["title"] == "Experiment folder" and options["initialdir"] == "/Volumes"
        assert isinstance(options["parent"], Root) and options["mustexist"] is True

        done.clear()
        monkeypatch.setattr(sys, "platform", "darwin")
        exec(compile(TK_SCRIPT, "<tk>", "exec"), {})
        options = done[[step[0] for step in done].index("askdirectory")][1]
        assert "parent" not in options and options["message"] == "Experiment folder"


class TestWhichPickerOpensElsewhere:
    def test_linux_opens_the_desktops_own_dialog_first(self):
        made, run = chooser(
            "linux", {"zenity": (0, "/data/exp\n", "")}, tools=("zenity", "kdialog")
        )
        assert ask(made, {"kind": "folder", "title": "Experiment folder"}) == {
            "available": True,
            "path": "/data/exp",
        }
        assert run.names == ["zenity"]
        command, _ = run.calls[0]
        assert "--directory" in command and "--title=Experiment folder" in command

    def test_kde_opens_kdialog_first_and_a_file_asks_for_a_file(self):
        made, run = chooser(
            "linux",
            {"kdialog": (0, "/usr/bin/python3\n", "")},
            env={"DISPLAY": ":0", "XDG_CURRENT_DESKTOP": "KDE"},
            tools=("zenity", "kdialog"),
        )
        assert ask(made, {"kind": "file"})["path"] == "/usr/bin/python3"
        assert run.names == ["kdialog"]
        assert "--getopenfilename" in run.calls[0][0]

    def test_linux_falls_back_to_tkinter_when_no_desktop_dialog_is_installed(self):
        made, run = chooser("linux", {"tkinter": tk("/data/exp")})
        assert ask(made)["path"] == "/data/exp"
        assert run.names == ["tkinter"]

    def test_a_picker_that_cannot_start_passes_to_the_next(self):
        made, run = chooser(
            "linux",
            {"zenity": OSError("exec format error"), "kdialog": (0, "/data/exp\n", "")},
            tools=("zenity", "kdialog"),
        )
        assert ask(made)["path"] == "/data/exp"
        assert run.names == ["zenity", "kdialog"]

    def test_a_desktop_dialog_that_cannot_reach_the_display_passes_to_the_next(self):
        made, run = chooser(
            "linux",
            {"zenity": (1, "", "Gtk-WARNING: cannot open display: :0"), "tkinter": tk("/d")},
            tools=("zenity",),
        )
        assert ask(made)["path"] == "/d"
        assert run.names == ["zenity", "tkinter"]

    def test_no_picker_at_all_says_so(self):
        made, run = chooser("linux", {"tkinter": (TK_UNAVAILABLE, "", "")})
        assert ask(made) == {
            "available": False,
            "reason": "No folder chooser was found on this computer.",
        }
        assert run.names == ["tkinter"]


class TestCancel:
    @pytest.mark.parametrize(
        ("platform", "answers", "tools"),
        [
            ("win32", {"explorer": tk(""), "tkinter": tk("C:/never")}, ("powershell",)),
            ("win32", {"tkinter": tk("")}, ("powershell",)),
            (
                "win32",
                {"tkinter": (TK_UNAVAILABLE, "", ""), "powershell": (0, "", "")},
                ("powershell",),
            ),
            (
                "darwin",
                {
                    "osascript": (1, "", "execution error: User canceled. (-128)"),
                    "tkinter": tk("/never"),
                },
                ("osascript",),
            ),
            ("darwin", {"tkinter": tk("")}, ()),
            ("linux", {"zenity": (1, "", "")}, ("zenity",)),
            ("linux", {"kdialog": (1, "", "")}, ("kdialog",)),
        ],
    )
    def test_a_cancelled_chooser_is_cancelled_and_no_other_picker_opens(
        self, platform, answers, tools
    ):
        made, run = chooser(platform, answers, tools=tools)
        assert ask(made) == {"available": True, "cancelled": True}
        # The cancelled picker is the last one asked: nothing opens after it.
        assert run.names[-1] in answers

    def test_a_chooser_nobody_answers_is_a_cancel(self):
        made, _ = chooser(
            "linux", {"zenity": subprocess.TimeoutExpired("zenity", 1)}, tools=("zenity",)
        )
        assert ask(made) == {"available": True, "cancelled": True}

    def test_one_chooser_at_a_time(self):
        opened, answer_it = threading.Event(), threading.Event()

        def run(command, **options):
            opened.set()
            answer_it.wait(5)
            return subprocess.CompletedProcess(command, 0, tk("/data/exp")[1], "")

        made = NativeChooser(
            platform="win32", env={}, run=run, which=lambda name: None, executable="python"
        )
        first: list = []
        thread = threading.Thread(target=lambda: first.append(ask(made)))
        thread.start()
        assert opened.wait(5)
        with pytest.raises(Conflict, match="already open"):
            ask(made)
        answer_it.set()
        thread.join(5)
        assert first == [{"available": True, "path": "/data/exp"}]
        # Answered: the next one opens.
        assert ask(made)["path"] == "/data/exp"


class TestTheRoute:
    def test_the_page_gets_the_chosen_path(self, http, tmp_path):
        call, server = http
        made, run = chooser("win32", {"tkinter": tk(str(tmp_path))}, env={})
        server.chooser = made
        status, answer = call(
            "/api/manage/choose-path", {"kind": "folder", "title": "Experiment folder"}
        )
        assert status == 200
        # A Windows chooser: Tk's slashes are Windows' own, on whatever this test runs on.
        assert answer == {"available": True, "path": str(tmp_path).replace("/", "\\")}
        assert run.calls[0][0][3:5] == ["folder", "Experiment folder"]

    def test_it_needs_the_token_like_every_action(self, http):
        call, server = http
        made, run = chooser("win32", {"tkinter": tk("/x")}, env={})
        server.chooser = made
        status, _ = call("/api/manage/choose-path", {"kind": "folder"}, {"X-Alhazen-Token": "no"})
        assert status == 403
        assert run.calls == []

    def test_a_forwarded_request_is_told_to_type_the_path(self, http):
        call, server = http
        made, run = chooser("win32", {"tkinter": tk("/x")}, env={})
        server.chooser = made
        status, answer = call(
            "/api/manage/choose-path", {"kind": "folder"}, {"X-Forwarded-For": "203.0.113.9"}
        )
        assert status == 200
        assert answer["available"] is False
        assert run.calls == []

    def test_a_bad_kind_is_refused(self, http):
        call, server = http
        server.chooser, _ = chooser("win32", {}, env={})
        status, answer = call("/api/manage/choose-path", {"kind": "socket"})
        assert status == 400
        assert "folder or a file" in answer["error"]
