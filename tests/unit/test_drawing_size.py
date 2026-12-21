"""The screen's drawing size before a run, against the rig config's monitor."""

from __future__ import annotations

import ctypes
import sys

import pytest

from alhazen.display import drawing_size
from alhazen.display.drawing_size import display_check, drawing_sizes, mismatch_sentence

MAC = {"width_px": 2056, "height_px": 1329, "screen_index": 0, "fullscreen": True}
SENTENCE = (
    "The fullscreen drawing surface is 4112x2658 pixels but the rig config says the "
    "monitor is 2056x1329. Every stimulus size is computed from that number, so running "
    "would make each one wrong by 2x."
)


class TestDisplayCheck:
    def test_a_retina_screen_under_its_logical_size_is_the_runs_own_refusal(self):
        check = display_check(MAC, [(4112, 2658)])
        assert check == {"surface": [4112, 2658], "configured": [2056, 1329], "problem": SENTENCE}

    def test_the_sentence_is_the_one_the_run_refuses_with(self):
        # The run's DisplayError begins with this sentence (psychopy_backend).
        said = mismatch_sentence((4112, 2658), (2056, 1329))
        assert "The" + said[3:] == SENTENCE

    def test_the_configured_size_is_no_problem(self):
        check = display_check({**MAC, "width_px": 4112, "height_px": 2658}, [(4112, 2658)])
        assert check["problem"] is None and check["surface"] == [4112, 2658]

    def test_a_config_that_is_not_fullscreen_is_not_refused(self):
        assert display_check({**MAC, "fullscreen": False}, [(4112, 2658)])["problem"] is None

    def test_the_screen_the_config_names_is_the_one_compared(self):
        sizes = [(4112, 2658), (1920, 1080)]
        second = {**MAC, "screen_index": 1, "width_px": 1920, "height_px": 1080}
        assert display_check(second, sizes)["problem"] is None
        assert "1920x1080 pixels" in display_check({**MAC, "screen_index": 1}, sizes)["problem"]

    @pytest.mark.parametrize(
        ("monitor", "sizes"),
        [
            (MAC, []),
            ({**MAC, "screen_index": 3}, [(4112, 2658)]),
            ({"height_px": 1329}, [(4112, 2658)]),
            ({**MAC, "width_px": "wide"}, [(4112, 2658)]),
            ({**MAC, "width_px": 0}, [(4112, 2658)]),
            (None, [(4112, 2658)]),
        ],
    )
    def test_nothing_is_claimed_when_the_size_or_the_config_is_not_known(self, monitor, sizes):
        assert display_check(monitor, sizes) is None


class FakeCoreGraphics:
    """CoreGraphics as far as the probe uses it: two displays, the first Retina."""

    modes = {11: (4112, 2658), 22: (1920, 1080)}

    def __init__(self):
        self.released = []

    def CGGetActiveDisplayList(self, maximum, ids, count):  # noqa: N802 (the C name)
        for at, display in enumerate(self.modes):
            ids[at] = display
        ctypes.cast(count, ctypes.POINTER(ctypes.c_uint32)).contents.value = len(self.modes)
        return 0

    def CGDisplayCopyDisplayMode(self, display):  # noqa: N802
        return display

    def CGDisplayModeGetPixelWidth(self, mode):  # noqa: N802
        return self.modes[mode][0]

    def CGDisplayModeGetPixelHeight(self, mode):  # noqa: N802
        return self.modes[mode][1]

    def CGDisplayModeRelease(self, mode):  # noqa: N802
        self.released.append(mode)


class FakeUser32:
    """user32 as far as the probe asks it: one 1920x1080 monitor at 100% unless told otherwise."""

    def __init__(self, monitors=1, mode=(1920, 1080), seen=None, dpi=96, told=True):
        self.monitors, self.mode, self.dpi, self.told = monitors, mode, dpi, told
        self.seen = seen or mode

    def GetSystemMetrics(self, index):  # noqa: N802
        return {
            drawing_size.SM_CMONITORS: self.monitors,
            drawing_size.SM_CXSCREEN: self.seen[0],
            drawing_size.SM_CYSCREEN: self.seen[1],
        }[index]

    def EnumDisplaySettingsW(self, device, which, mode):  # noqa: N802
        assert device is None and which == 0xFFFFFFFF
        if self.told:
            mode.dmPelsWidth, mode.dmPelsHeight = self.mode
        return int(self.told)

    def GetDpiForSystem(self):  # noqa: N802
        return self.dpi


class TestTheProbe:
    def test_macos_reads_each_displays_mode_in_pixels_and_releases_it(self):
        cg = FakeCoreGraphics()
        assert drawing_size._macos_sizes(cg) == [(4112, 2658), (1920, 1080)]
        assert cg.released == [11, 22]

    def test_a_platform_that_does_not_tell_answers_nothing(self):
        assert drawing_sizes(platform="cygwin") == []

    def test_windows_reads_the_one_monitors_display_mode(self):
        assert drawing_size._windows_sizes(FakeUser32()) == [(1920, 1080)]

    def test_windows_with_several_monitors_answers_nothing(self):
        # Which of them a screen_index names is the window toolkit's order, not the system's.
        assert drawing_size._windows_sizes(FakeUser32(monitors=2)) == []

    def test_windows_with_several_monitors_says_why_nothing_is_checked(self):
        why = drawing_size.unchecked_reason("win32", FakeUser32(monitors=2))
        assert why == drawing_size.SEVERAL_MONITORS and "several monitors" in why
        assert drawing_size.unchecked_reason("win32", FakeUser32()) is None
        assert drawing_size.unchecked_reason("darwin") is None

    @pytest.mark.parametrize("scaled", [{"seen": (1280, 720)}, {"dpi": 144}])
    def test_windows_at_another_scale_answers_nothing(self, scaled):
        # The mode is the panel's pixels; a process that is not DPI-aware draws on fewer.
        assert drawing_size._windows_sizes(FakeUser32(**scaled)) == []

    def test_windows_that_does_not_tell_the_mode_answers_nothing(self):
        assert drawing_size._windows_sizes(FakeUser32(told=False)) == []

    def test_windows_is_asked_on_windows(self, monkeypatch):
        monkeypatch.setattr(drawing_size, "_windows_sizes", lambda: [(2560, 1440)])
        assert drawing_sizes(platform="win32") == [(2560, 1440)]
        check = display_check({"width_px": 1920, "height_px": 1080}, drawing_sizes("win32"))
        assert check["surface"] == [2560, 1440] and "2560x1440" in check["problem"]

    @pytest.mark.skipif(sys.platform != "win32", reason="asks Windows itself")
    def test_windows_itself_answers_one_size_or_nothing(self):
        sizes = drawing_size._windows_sizes()
        assert sizes == [] or (len(sizes) == 1 and min(sizes[0]) > 0)

    def test_a_probe_that_fails_answers_nothing(self, monkeypatch):
        def broken():
            raise OSError("no window server")

        monkeypatch.setattr(drawing_size, "_macos_sizes", broken)
        assert drawing_sizes(platform="darwin") == []

    def test_linux_without_a_display_answers_nothing(self, monkeypatch):
        monkeypatch.delenv("DISPLAY", raising=False)
        assert drawing_sizes(platform="linux") == []


def test_the_rigs_page_doc_says_where_the_size_is_checked_and_why_not_with_several_monitors():
    from pathlib import Path

    doc = " ".join((Path(__file__).parents[2] / "docs/rigs.md").read_text("utf-8").split())
    assert "Windows with one monitor at 100% scale" in doc
    assert "With several monitors on Windows (or under X11) nothing is checked" in doc
