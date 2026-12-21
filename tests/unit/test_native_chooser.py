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
        return "tkinter" if command[1:2] == ["-c"] else command[0]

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
    def test_windows_opens_tkinter_first(self, tmp_path):
        made, run = chooser("win32", {"tkinter": tk(str(tmp_path))}, env={})
        assert ask(made) == {"available": True, "path": str(tmp_path)}
        assert run.names == ["tkinter"]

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
        assert command[-3:] == ["folder", "Experiment folder", str(tmp_path)]
        assert command[1:-3] == ["-l", "JavaScript", "-e", OSASCRIPT_SCRIPT]
        assert "Experiment folder" not in OSASCRIPT_SCRIPT

    def test_macos_asks_for_a_file_with_the_same_script(self):
        made, run = chooser(
            "darwin", {"osascript": (0, "/usr/bin/python3\n", "")}, env={}, tools=("osascript",)
        )
        assert ask(made, {"kind": "file"})["path"] == "/usr/bin/python3"
        assert run.calls[0][0][-3] == "file"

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
        made, run = chooser("win32", {"tkinter": tk("")}, env={})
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
        assert run.names == ["tkinter", "powershell"]
        command, options = run.calls[1]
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
        for name in ("System Events", "Finder", 'Application("', "Application('"):
            assert name not in script
        assert "Application.currentApplication()" in script
        assert "includeStandardAdditions = true" in script
        for call in ("app.chooseFolder(options)", "app.chooseFile(options)"):
            assert script.count(call) == 1
        assert "withPrompt: title" in script
        assert "if (start) options.defaultLocation = Path(start);" in script

    def test_the_macos_script_is_active_while_it_asks_and_gives_the_front_back(self):
        script = OSASCRIPT_SCRIPT
        before = script.index("$.NSWorkspace.sharedWorkspace.frontmostApplication")
        active = script.index("$.NSApplication.sharedApplication.activateIgnoringOtherApps(true)")
        asked = script.index("app.chooseFolder(options)")
        # Who was in front is read before osascript takes the front, and it takes it
        # before the panel opens.
        assert before < active < asked
        # Given back on every way out: chosen, cancelled, failed.
        assert "before.activateWithOptions($.NSApplicationActivateIgnoringOtherApps)" in script
        after = script[asked:]
        assert after.count("giveBack(before);") == 2
        cancelled = after.index("if (e.errorNumber === -128) return '';")
        assert after.index("giveBack(before);") < cancelled < after.index("throw e;")
        assert after.rstrip().endswith("return chosen.toString();\n}")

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

    def test_an_empty_answer_from_osascript_is_a_cancel(self):
        made, run = chooser(
            "darwin",
            {"osascript": (0, "\n", ""), "tkinter": tk("/never")},
            env={},
            tools=("osascript",),
        )
        assert ask(made) == {"available": True, "cancelled": True}
        assert run.names == ["osascript"]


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
            ("win32", {"tkinter": tk("")}, ()),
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
        assert run.names[-1] != "tkinter" or len(run.names) == 1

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
        assert answer == {"available": True, "path": str(tmp_path)}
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
