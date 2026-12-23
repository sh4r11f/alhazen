"""An opt-in high-bit-depth VIEWPixx video mode (scientific review 3.4, A-08).

Every window sent the panel 8 bits per gun, and nothing in a run said so or
could ask for more. A rig can now name M16 or C48
(``display.high_bit_depth``); the run records what was requested, what the
device read back, which shader set-up was called, the encoded bits and, kept
apart and always unknown here, the precision of the light. A mode that
cannot be set up stops the launch.

No device here. libdpx is the suite's stand-in with a register cache per
device, as pypixxlib's _libdpx documents the video-mode calls; pypixxlib's
VIEWPixx class and shaders module are stand-ins shaped like VPixx's sources
and examples; the window is a plain object.
"""

from __future__ import annotations

import json
import logging
import sys
import types
from pathlib import Path
from typing import Any

import pytest
import yaml
from tests.unit.test_gamma_launch_paths import build, rig_file
from tests.unit.test_measure_jobs import MONITOR
from tests.unit.test_task_hooks import Params, SilentTask
from tests.unit.test_task_hooks import build as build_task

from alhazen.config.loader import load_rig
from alhazen.config.models import DisplayConfig, HighBitDepthConfig
from alhazen.devices import vpixx
from alhazen.display import bit_depth
from alhazen.display import psychopy_backend as pb
from alhazen.display.bit_depth import OutputPrecision, contrast_step
from alhazen.display.psychopy_backend import PsychoPyDisplay
from alhazen.display.simulated import SimulatedDisplay
from alhazen.errors import ConfigError, DisplayError
from alhazen.session import high_bit_depth as hbd
from fake_sdk import FakeLibdpx

SHADER = f"{__name__}:install_shader"
TEARDOWN = f"{__name__}:remove_shader"
installed: list[tuple[Any, ...]] = []
removed: list[Any] = []


def install_shader(window: Any, mode: str) -> None:
    installed.append((window, mode))


def remove_shader(window: Any) -> None:
    removed.append(window)


def broken_shader(window: Any, mode: str) -> None:
    raise RuntimeError("GLSL did not compile")


@pytest.fixture(autouse=True)
def _fresh_shader_log():
    installed.clear()
    removed.clear()


class VideoLibdpx(FakeLibdpx):
    """The stand-in libdpx with a VIEWPixx on the bus and the video-mode
    calls as pypixxlib's _libdpx documents them: DPxSetVidMode changes the
    selected device's register cache, DPxWriteRegCache sends the cache,
    DPxUpdateRegCache reads the device back into it, DPxGetVidMode names
    what the cache holds. ``calls`` is every one of them in order."""

    def __init__(self) -> None:
        super().__init__()
        self.present = {*self.present, "VIEWPixx"}
        self.modes = {"VIEWPixx": "C24", "DATAPIXX3": "C24"}
        self.cache = dict(self.modes)
        self.calls: list[str] = []
        # False: the selected device does not report ready, open or not.
        self.ready = True
        # False: the device ignores a mode it is sent.
        self.sticks = True
        # Devices DPxSelectDevice answers 0 for although they are present.
        self.deaf: set[str] = set()

    @property
    def selections(self) -> list[str]:
        return [call.split(" ", 1)[1] for call in self.calls if call.startswith("select ")]

    def DPxOpen(self) -> None:  # noqa: N802 - vendor's name
        self.calls.append("open")
        super().DPxOpen()

    def DPxClose(self) -> None:  # noqa: N802 - vendor's name
        self.calls.append("close")
        super().DPxClose()

    def DPxSelectDevice(self, name: str) -> int:  # noqa: N802 - vendor's name
        self.calls.append(f"select {name}")
        answered = super().DPxSelectDevice(name)
        return 0 if name in self.deaf else answered

    def DPxIsReady(self) -> int:  # noqa: N802 - vendor's name
        # pypixxlib: "Verifies if the current device is ready to use". About
        # the selected device, not about whether DPxOpen opened anything.
        self.calls.append("ready")
        return int(self.ready and self.opens > self.closes and self.selected in self.present)

    def DPxSetVidMode(self, mode: str) -> None:  # noqa: N802 - vendor's name
        self.calls.append(f"set {mode}")
        self._call("DPxSetVidMode")
        self.cache[self.selected] = mode

    def DPxWriteRegCache(self) -> None:  # noqa: N802 - vendor's name
        self.calls.append("write")
        super().DPxWriteRegCache()
        if self.sticks and self.selected in self.modes:
            self.modes[self.selected] = self.cache[self.selected]

    def DPxUpdateRegCache(self) -> None:  # noqa: N802 - vendor's name
        self.calls.append("update")
        super().DPxUpdateRegCache()
        if self.selected in self.modes:
            self.cache[self.selected] = self.modes[self.selected]

    def DPxGetVidMode(self) -> Any:  # noqa: N802 - vendor's name
        self.calls.append("get")
        return self.cache[self.selected]


@pytest.fixture
def vendor(monkeypatch):
    """pypixxlib's viewpixx and shaders modules over one stand-in libdpx:
    VIEWPixx() opens the library and selects its device in its constructor
    (dpxDevice.DpxDevice.__init__), and setUpShaderAndWindow(device, window)
    is the call of VPixx's M16 and C48 examples."""
    lib = VideoLibdpx()

    class VIEWPixx:
        def __init__(self) -> None:
            lib.DPxOpen()
            if lib.DPxGetError() != "DPX_SUCCESS":
                raise Exception("No device found.")
            lib.DPxSelectDevice("VIEWPixx")
            # the production info is read after the open and the selection
            if lib.constructor_error is not None:
                raise lib.constructor_error
            if lib.constructor_fault is not None:
                lib.error, lib.error_string = lib.constructor_fault, "read failed"
            self.device_type = "VIEWPixx"

    def set_up(device: Any, window: Any, overlay: bool = False) -> None:
        lib.calls.append("shader")
        installed.append((device, window, lib.selected))
        if lib.shader_error is not None:
            raise lib.shader_error

    lib.shader_error = None
    lib.constructor_error = None
    lib.constructor_fault = None
    package = types.ModuleType("pypixxlib")
    viewpixx = types.ModuleType("pypixxlib.viewpixx")
    viewpixx.VIEWPixx = VIEWPixx  # type: ignore[attr-defined]
    shaders = types.ModuleType("pypixxlib.shaders")
    shaders.setUpShaderAndWindow = set_up  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pypixxlib", package)
    monkeypatch.setitem(sys.modules, "pypixxlib.viewpixx", viewpixx)
    monkeypatch.setitem(sys.modules, "pypixxlib.shaders", shaders)
    lib.VIEWPixx = VIEWPixx
    return lib


class Window:
    closed = False
    useFBO = True  # noqa: N815 - PsychoPy's name

    def close(self) -> None:
        self.closed = True


class Display:
    """The parts of an open PsychoPyDisplay the set-up touches."""

    kind = "psychopy"

    def __init__(self) -> None:
        self.window = Window()
        self.inherited_gamma = (2.2, 2.2, 2.2)
        self.gammas: list[Any] = []
        self.closers: list[tuple[str, Any]] = []
        self.precision = OutputPrecision()
        self.high_bit_depth_window: Any = {"use_fbo": True, "psychopy": "stand-in"}

    def set_gamma(self, gamma: Any) -> None:
        self.gammas.append(gamma)

    def add_closer(self, what: str, undo: Any) -> None:
        self.closers.append((what, undo))

    def close(self) -> None:
        while self.closers:
            self.closers.pop()[1]()


def config(**changes: Any) -> HighBitDepthConfig:
    """A rig that names its own adapter; ``vendor_config`` is the default."""
    return HighBitDepthConfig(**{"mode": "M16", "shader": SHADER, **changes})


def vendor_config(**changes: Any) -> HighBitDepthConfig:
    return HighBitDepthConfig(**{"mode": "M16", **changes})


def enter(display: Display, lib: Any, cfg: HighBitDepthConfig | None = None, *beside: Any):
    return hbd.enter_high_bit_depth(display, cfg or config(), *beside, load_lib=lambda: lib)


def gamma_beside(rig: Path, text: str = "gamma: 2.2\n") -> Path:
    path = rig.with_name(rig.stem + "_gamma.yaml")
    path.write_text(text)
    return path


def fake_psychopy(monkeypatch, window_class: type) -> list[dict[str, Any]]:
    """A psychopy whose visual.Window is ``window_class``; returns the
    keyword arguments each window was opened with."""
    from tests.unit.test_display import _fake_pyglet

    seen: list[dict[str, Any]] = []

    class Recording(window_class):  # type: ignore[misc, valid-type]
        def __init__(self, **kwargs: Any) -> None:
            seen.append(kwargs)
            super().__init__(**kwargs)

    fake_visual = types.SimpleNamespace(Window=Recording)
    monkeypatch.setattr(pb, "resolve_monitor", lambda monitor: None)
    monkeypatch.setitem(
        sys.modules, "psychopy", types.SimpleNamespace(visual=fake_visual, __version__="test")
    )
    monkeypatch.setitem(sys.modules, "psychopy.visual", fake_visual)
    _fake_pyglet(monkeypatch)
    return seen


class PsychoPyWindow:
    """A window with the arguments of PsychoPy's that matter here."""

    frameBufferSize = clientSize = size = (MONITOR.width_px, MONITOR.height_px)
    fbo_works = True

    def __init__(
        self,
        size=None,
        fullscr=None,
        screen=None,
        monitor=None,
        units=None,
        color=None,
        allowGUI=None,  # noqa: N803 - PsychoPy's name
        checkTiming=None,  # noqa: N803 - PsychoPy's name
        useFBO=False,  # noqa: N803 - PsychoPy's name
        depthBits=8,  # noqa: N803 - PsychoPy's name
    ) -> None:
        # PsychoPy turns useFBO off by itself when the framebuffer fails.
        self.useFBO = bool(useFBO) and self.fbo_works  # noqa: N815
        self.closed = False

    def close(self) -> None:
        self.closed = True


class TestTheDefaultIsUnchanged:
    def test_a_rig_file_without_the_key_still_loads(self, tmp_path):
        assert load_rig(rig_file(tmp_path)).display.high_bit_depth is None
        assert DisplayConfig().high_bit_depth is None

    def test_the_window_is_constructed_as_before(self, monkeypatch):
        seen = fake_psychopy(monkeypatch, PsychoPyWindow)
        ordinary_display = PsychoPyDisplay(MONITOR)
        ordinary_display.open()
        special_display = PsychoPyDisplay(MONITOR, high_bit_depth=True)
        special_display.open()
        ordinary, special = seen
        assert "useFBO" not in ordinary and "depthBits" not in ordinary
        # the window of VPixx's M16 and C48 examples, and nothing else changed
        assert special == {**ordinary, "useFBO": True, "depthBits": 16}
        assert ordinary_display.high_bit_depth_window is None
        assert special_display.high_bit_depth_window["use_fbo"] is True

    def test_the_fbo_window_uses_the_tasks_background(self, monkeypatch):
        seen = fake_psychopy(monkeypatch, PsychoPyWindow)
        display = PsychoPyDisplay(MONITOR, high_bit_depth=True, background_color=(1, 0, -1))
        display.open()
        (options,) = seen
        assert options["useFBO"] is True
        assert options["color"] == (1, 0, -1)

    def test_a_default_session_records_that_nothing_was_requested(self, tmp_path):
        build(rig_file(tmp_path)).run()
        (card,) = (tmp_path / "data").rglob("session.json")
        display = json.loads(card.read_text())["display"]
        record = display["bit_depth"]
        assert record["requested"] is None
        assert record["video_mode"]["state"] == "not_requested"
        assert record["shader"]["state"] == "not_requested"
        # the GL framebuffer's depth is promoted to neither
        assert record["encoded_bits"] is None and record["effective_bits"] is None
        assert "framebuffer" in record["encoded_bits_how"]
        assert "photometer" in record["effective_bits_how"]
        assert "contrasts" not in record
        assert "ramp" not in display["gamma"] and "withheld" not in display["gamma"]

    def test_closing_a_display_with_nothing_to_undo_just_closes_it(self):
        display = PsychoPyDisplay(MONITOR)
        display.window = window = Window()
        display.close()
        assert window.closed and display.window is None


class TestThePsychoPyWindow:
    """What the installed PsychoPy's Window must take and report."""

    def test_the_installed_psychopy_takes_both_arguments(self):
        # Importing psychopy.visual opens a connection to a display through
        # pyglet; on a machine without one (GitHub's runners) that import
        # raises pyglet's own error, which importorskip does not catch.
        try:
            from psychopy import visual
        except Exception as error:  # ImportError, or no display to connect to
            pytest.skip(f"psychopy.visual cannot be imported here: {error}")
        assert pb._high_bit_depth_window_arguments(visual) == {"useFBO": True, "depthBits": 16}

    def test_a_psychopy_without_an_argument_is_refused_before_a_window_opens(self, monkeypatch):
        class OldWindow:
            def __init__(self, size=None, fullscr=None, useFBO=False) -> None:  # noqa: N803
                raise AssertionError("no window may open")

        fake_psychopy(monkeypatch, PsychoPyWindow)
        sys.modules["psychopy.visual"].Window = OldWindow
        display = PsychoPyDisplay(MONITOR, high_bit_depth=True)
        with pytest.raises(DisplayError, match="no Window argument depthBits"):
            display.open()
        assert display.window is None

    def test_a_framebuffer_psychopy_gave_up_on_stops_the_launch(self, monkeypatch):
        class NoFbo(PsychoPyWindow):
            fbo_works = False

        fake_psychopy(monkeypatch, NoFbo)
        display = PsychoPyDisplay(MONITOR, high_bit_depth=True)
        with pytest.raises(DisplayError, match="useFBO = False.*does not fall back"):
            display.open()
        assert display.high_bit_depth_window is None
        window = display.window
        display.close()
        assert window.closed

    def test_a_display_that_reported_no_framebuffer_is_refused_before_any_change(self):
        lib, display = VideoLibdpx(), Display()
        display.high_bit_depth_window = None
        with pytest.raises(DisplayError, match="offscreen framebuffer"):
            enter(display, lib)
        assert not lib.calls and not display.gammas and not display.closers


class TestTheVendorPathIsTheDefault:
    def test_the_documented_call_is_made_with_pypixxlibs_own_device(self, vendor):
        display = Display()
        _, record = enter(display, vendor, vendor_config())
        ((device, window, selected),) = installed
        assert isinstance(device, vendor.VIEWPixx) and window is display.window
        # the display is selected while VPixx's code runs, as in its examples
        assert selected == "VIEWPixx"
        shader = record["shader"]
        assert shader["entry"] == "pypixxlib.shaders:setUpShaderAndWindow"
        assert shader["vendor_default"] is True
        assert shader["call"] == "setUpShaderAndWindow(VIEWPixx(), window)"
        # called, not claimed to work
        assert shader["state"] == "called"
        assert any("shaders.py is not published" in item for item in shader["not_established"])
        assert any("nothing reads the frame back" in item for item in shader["not_established"])
        assert any("no teardown" in item for item in shader["not_established"])
        assert any("DPxOpen" in item for item in shader["not_established"])

    def test_one_connection_one_lock_and_the_host_selected_after_each_step(self, vendor):
        display = Display()
        link = vpixx.dpx_link(vendor)
        enter(display, vendor, vendor_config())
        assert vendor.calls == [
            "open",  # VIEWPixx(), the only open
            "select VIEWPixx",  # its constructor
            "select VIEWPixx",
            "update",
            "get",  # the mode found, before anything is changed
            "set M16",
            "write",
            "update",
            "get",  # read back
            "select DATAPIXX3",
            "select VIEWPixx",
            "shader",
            "select DATAPIXX3",
        ]
        assert vendor.opens == 1 and link.holders() == 1 and not link.lock.locked()
        display.close()
        assert vendor.calls[-7:] == [
            "select VIEWPixx",
            "set C24",
            "write",
            "update",
            "get",
            "select DATAPIXX3",
            "close",
        ]
        assert vendor.opens == vendor.closes == 1 and link.holders() == 0

    def test_the_lock_is_held_while_the_vendor_code_runs(self, vendor, monkeypatch):
        link = vpixx.dpx_link(vendor)
        held: list[bool] = []
        shaders = sys.modules["pypixxlib.shaders"]
        monkeypatch.setattr(
            shaders, "setUpShaderAndWindow", lambda device, window: held.append(link.lock.locked())
        )
        enter(Display(), vendor, vendor_config())
        assert held == [True] and not link.lock.locked()

    def test_the_constructor_is_refused_once_the_link_opened_the_device_for_another(self, vendor):
        link, other = vpixx.dpx_link(vendor), object()
        with link.lock:
            link.connect(other)
        calls = len(vendor.calls)
        with pytest.raises(DisplayError, match="already opened.*does not document"):
            enter(Display(), vendor, vendor_config())
        # no second DPxOpen, no register touched, the host still selected
        assert vendor.calls[calls:] == [] and vendor.opens == 1
        assert vendor.selected == vpixx.HOST_DEVICE and not installed
        with link.lock:
            link.release(other)

    def test_a_fault_the_vendor_code_leaves_is_reported(self, vendor, monkeypatch):
        def faulty(device: Any, window: Any) -> None:
            vendor.error, vendor.error_string = "DPX_ERR_USB_REG_BULK_WRITE", "bulk write failed"

        monkeypatch.setattr(sys.modules["pypixxlib.shaders"], "setUpShaderAndWindow", faulty)
        display = Display()
        with pytest.raises(DisplayError, match="bulk write failed.*does not fall back"):
            enter(display, vendor, vendor_config())
        assert vendor.selected == vpixx.HOST_DEVICE
        display.close()
        assert vendor.modes["VIEWPixx"] == "C24"

    def test_vendor_code_that_raises_puts_the_mode_back_on_close(self, vendor):
        vendor.shader_error = RuntimeError("GLSL did not compile")
        display = Display()
        with pytest.raises(DisplayError, match="GLSL did not compile"):
            enter(display, vendor, vendor_config())
        assert vendor.modes["VIEWPixx"] == "M16" and vendor.selected == vpixx.HOST_DEVICE
        assert display.precision.encoded_bits is None
        display.close()
        assert vendor.modes["VIEWPixx"] == "C24"

    def test_a_pypixxlib_without_the_shader_module_changes_nothing(self, vendor, monkeypatch):
        monkeypatch.delattr(sys.modules["pypixxlib.shaders"], "setUpShaderAndWindow")
        display = Display()
        with pytest.raises(DisplayError, match="setUpShaderAndWindow.*shaders module"):
            enter(display, vendor, vendor_config())
        assert not vendor.calls and not display.gammas

    def test_a_device_pypixxlib_has_no_class_for_changes_nothing(self, vendor):
        with pytest.raises(DisplayError, match="display.high_bit_depth.device.*PROPixx"):
            enter(Display(), vendor, vendor_config(device="PROPixx"))
        assert not vendor.calls

    def test_a_constructor_that_fails_after_open_and_select_is_closed(self, vendor):
        vendor.constructor_error = KeyError("Part Number")
        display, link = Display(), vpixx.dpx_link(vendor)
        with pytest.raises(
            DisplayError, match=r"VIEWPixx\(\) failed: KeyError: 'Part Number'"
        ) as e:
            enter(display, vendor, vendor_config())
        assert "Cleaning up after it also failed" not in str(e.value)
        # the error says what was closed and what that does not cover
        assert "DPxClose() was called once" in str(e.value)
        assert "any other VPixx device DPxOpen opened is still open is not known" in str(e.value)
        # what the constructor opened on a link nobody held is closed
        assert vendor.calls == ["open", "select VIEWPixx", "close", "ready"]
        assert vendor.opens == vendor.closes == 1
        assert link.holders() == 0 and not link.opened and not link.lock.locked()
        display.close()
        assert vendor.calls == ["open", "select VIEWPixx", "close", "ready"] and not installed

    def test_a_panel_that_is_not_ready_is_closed_all_the_same(self, vendor):
        # DPxIsReady answers for the selected device: zero after an open
        # attempt does not mean there is nothing to close.
        vendor.ready = False
        vendor.constructor_error = KeyError("Part Number")
        link = vpixx.dpx_link(vendor)
        with pytest.raises(DisplayError, match="KeyError: 'Part Number'") as e:
            enter(Display(), vendor, vendor_config())
        assert vendor.calls[:3] == ["open", "select VIEWPixx", "close"]
        assert vendor.opens == vendor.closes == 1
        assert "DPxClose() was called once" in str(e.value)
        assert link.holders() == 0 and not link.opened and not link.lock.locked()

    def test_a_device_still_ready_after_the_close_is_a_cleanup_failure(self, vendor):
        vendor.constructor_error = KeyError("Part Number")
        vendor.DPxClose = lambda: vendor.calls.append("close")  # closes nothing
        with pytest.raises(DisplayError) as e:
            enter(Display(), vendor, vendor_config())
        assert "KeyError: 'Part Number'" in str(e.value)
        assert "still reports the selected device ready after DPxClose()" in str(e.value)

    def test_a_pypixxlib_that_cannot_close_says_so(self, vendor):
        vendor.constructor_error = KeyError("Part Number")
        vendor.DPxClose = None
        with pytest.raises(DisplayError) as e:
            enter(Display(), vendor, vendor_config())
        assert "KeyError: 'Part Number'" in str(e.value)
        assert "nothing was closed" in str(e.value) and "has no DPxClose" in str(e.value)

    def test_a_fault_the_constructor_leaves_is_closed_too(self, vendor):
        vendor.constructor_fault = "DPX_ERR_USB_REG_BULK_READ"
        display, link = Display(), vpixx.dpx_link(vendor)
        with pytest.raises(DisplayError, match=r"VIEWPixx\(\) left a libdpx fault.*read failed"):
            enter(display, vendor, vendor_config())
        assert vendor.calls == ["open", "select VIEWPixx", "close", "ready"]
        assert link.holders() == 0 and not link.opened and not link.lock.locked()

    @pytest.mark.parametrize("how", ["error", "fault"])
    def test_with_another_holder_the_connection_stays_and_the_host_is_selected(self, vendor, how):
        # a holder that joined through a vendor constructor, as the tracker does
        link, tracker = vpixx.dpx_link(vendor), object()
        with link.lock:
            vendor.DPxOpen()
            link.adopt(tracker)
        if how == "error":
            vendor.constructor_error = KeyError("Part Number")
        else:
            vendor.constructor_fault = "DPX_ERR_USB_REG_BULK_READ"
        display = Display()
        with pytest.raises(DisplayError, match=r"VIEWPixx\(\)") as e:
            enter(display, vendor, vendor_config())
        assert "Cleaning up after it also failed" not in str(e.value)
        assert "left open and the DATAPIXX3 was selected again" in str(e.value)
        assert "close" not in vendor.calls and "ready" not in vendor.calls
        assert vendor.calls[-1] == "select DATAPIXX3" and vendor.selected == vpixx.HOST_DEVICE
        assert vendor.closes == 0 and link.holders() == 1 and link.opened
        display.close()
        assert vendor.closes == 0 and not link.lock.locked()
        with link.lock:
            link.release(tracker)

    def test_a_cleanup_that_fails_is_reported_beside_the_first_failure(self, vendor):
        link, tracker = vpixx.dpx_link(vendor), object()
        with link.lock:
            vendor.DPxOpen()
            link.adopt(tracker)
        vendor.constructor_error = KeyError("Part Number")
        vendor.deaf.add(vpixx.HOST_DEVICE)
        with pytest.raises(DisplayError) as e:
            enter(Display(), vendor, vendor_config())
        assert "KeyError: 'Part Number'" in str(e.value)
        assert "Cleaning up after it also failed: no DATAPIXX3 answered" in str(e.value)
        assert isinstance(e.value.__cause__.__cause__, KeyError)
        with link.lock:
            link.release(tracker)

    def test_a_close_that_fails_is_reported_beside_the_first_failure(self, vendor):
        vendor.constructor_error = KeyError("Part Number")
        vendor.raise_on["DPxClose"] = OSError("usb gone")
        with pytest.raises(DisplayError) as e:
            enter(Display(), vendor, vendor_config())
        assert "KeyError: 'Part Number'" in str(e.value)
        assert "Cleaning up after it also failed: DPxClose() failed: OSError: usb gone" in str(
            e.value
        )
        assert not vpixx.dpx_link(vendor).lock.locked()

    def test_a_constructor_that_fails_leaves_no_holder(self, vendor):
        vendor.raise_on["DPxOpen"] = RuntimeError("usb gone")
        display = Display()
        with pytest.raises(DisplayError, match=r"VIEWPixx\(\) failed.*usb gone"):
            enter(display, vendor, vendor_config())
        display.close()
        assert vpixx.dpx_link(vendor).holders() == 0 and "set M16" not in vendor.calls


class TestSetUp:
    def test_the_mode_is_set_read_back_and_recorded_in_separate_parts(self):
        lib, display = VideoLibdpx(), Display()
        gamma, record = enter(display, lib)
        assert lib.modes == {"VIEWPixx": "M16", "DATAPIXX3": "C24"}
        assert record["requested"] == "M16"
        assert record["video_mode"]["state"] == "confirmed"
        assert record["video_mode"]["read_back"] == "M16"
        assert record["video_mode"]["previous"] == "C24"
        assert record["video_mode"]["host_reselected"] is True
        assert record["shader"]["state"] == "called"
        assert record["shader"]["entry"] == SHADER
        assert record["shader"]["vendor_default"] is False
        assert record["window"] == display.high_bit_depth_window
        # what the device is sent, and what the panel emits, kept apart
        assert record["encoded_bits"] == 16
        assert "not read back" in record["encoded_bits_how"]
        assert record["effective_bits"] is None
        assert "photometer" in record["effective_bits_how"]
        assert installed == [(display.window, "M16")]
        assert display.precision.encoded_bits == 16
        assert gamma["applied"] is False and gamma["ramp"] == "identity"

    def test_c48_is_the_other_mode(self):
        lib = VideoLibdpx()
        _, record = enter(Display(), lib, config(mode="C48"))
        assert lib.modes["VIEWPixx"] == "C48" and record["encoded_bits"] == 16
        assert "half the horizontal resolution" in record["note"]

    def test_the_order_of_every_call(self):
        lib, display = VideoLibdpx(), Display()
        display.set_gamma = lambda gamma: lib.calls.append(f"gamma {gamma}")  # type: ignore[method-assign]
        enter(display, lib)
        assert lib.calls == [
            "gamma 1.0",
            "open",
            "select DATAPIXX3",  # the link's own connect
            "select VIEWPixx",
            "update",
            "get",
            "set M16",
            "write",  # DPxWriteRegCache, as VPixx's examples send the mode
            "update",
            "get",
            "select DATAPIXX3",
            "select VIEWPixx",
            "select DATAPIXX3",  # after the adapter
        ]
        assert installed and not vpixx.dpx_link(lib).lock.locked()

    def test_a_mode_left_from_another_run_is_what_is_put_back(self, caplog):
        lib, display = VideoLibdpx(), Display()
        lib.modes["VIEWPixx"] = "L48"
        with caplog.at_level(logging.WARNING):
            _, record = enter(display, lib)
        assert (
            record["video_mode"]["previous"] == "L48" and "found in video mode L48" in caplog.text
        )
        display.close()
        assert lib.modes["VIEWPixx"] == "L48"


class TestItFailsRatherThanFallsBack:
    def test_a_simulated_display_is_refused(self, tmp_path):
        path = rig_file(tmp_path)
        rig = yaml.safe_load(path.read_text())
        rig["display"]["high_bit_depth"] = {"mode": "M16"}
        path.write_text(yaml.safe_dump(rig))
        with pytest.raises(ConfigError, match="M16.*not simulated"):
            build(path)

    def test_no_such_device(self):
        lib, display = VideoLibdpx(), Display()
        lib.present.discard("VIEWPixx")
        with pytest.raises(DisplayError, match="does not fall back"):
            enter(display, lib)
        assert not installed and "set M16" not in lib.calls
        display.close()
        assert lib.selected == vpixx.HOST_DEVICE and lib.opens == lib.closes
        # nothing was written, so nothing is written back
        assert not any(call.startswith("set ") for call in lib.calls)

    @pytest.mark.parametrize("answer", ["UNKNOWN", 2, None, ""])
    def test_a_mode_that_cannot_be_read_first_is_not_changed(self, answer):
        lib, display = VideoLibdpx(), Display()
        lib.DPxGetVidMode = lambda: answer
        with pytest.raises(DisplayError, match="cannot be read before it is changed"):
            enter(display, lib)
        display.close()
        assert not any(call.startswith("set ") or call == "write" for call in lib.calls)
        assert lib.modes["VIEWPixx"] == "C24" and lib.selected == vpixx.HOST_DEVICE

    def test_a_refused_mode_is_not_written_and_the_one_found_is_put_back(self):
        lib, display = VideoLibdpx(), Display()
        lib.fault_on["DPxSetVidMode"] = "DPX_ERR_VID_MODE"
        with pytest.raises(DisplayError, match="DPxSetVidMode failed.*does not fall back"):
            enter(display, lib)
        # the fault stopped it before DPxWriteRegCache
        assert lib.calls[lib.calls.index("set M16") + 1] == "select DATAPIXX3"
        assert lib.modes["VIEWPixx"] == "C24" and not installed
        del lib.fault_on["DPxSetVidMode"]
        display.close()
        # the cache held M16: the rollback, armed before the write, wrote C24
        assert lib.cache["VIEWPixx"] == "C24" and "set C24" in lib.calls

    def test_a_write_that_fails_after_reaching_the_device_is_rolled_back(self):
        lib, display = VideoLibdpx(), Display()
        lib.fault_on["DPxWriteRegCache"] = "DPX_ERR_USB_REG_BULK_WRITE"
        with pytest.raises(DisplayError, match="DPxWriteRegCache failed"):
            enter(display, lib)
        # the fake's write went through before it reported the fault
        assert lib.modes["VIEWPixx"] == "M16" and not installed
        del lib.fault_on["DPxWriteRegCache"]
        display.close()
        assert lib.modes["VIEWPixx"] == "C24"

    def test_a_write_that_raises_is_rolled_back(self):
        lib, display = VideoLibdpx(), Display()
        lib.raise_on["DPxWriteRegCache"] = OSError("usb stalled")
        with pytest.raises(DisplayError, match="usb stalled"):
            enter(display, lib)
        assert lib.selected == vpixx.HOST_DEVICE and not vpixx.dpx_link(lib).lock.locked()
        del lib.raise_on["DPxWriteRegCache"]
        display.close()
        assert lib.calls[-6:] == ["set C24", "write", "update", "get", "select DATAPIXX3", "close"]

    def test_the_device_reports_another_mode(self):
        lib, display = VideoLibdpx(), Display()
        lib.sticks = False
        with pytest.raises(DisplayError, match="reports video mode C24 after M16"):
            enter(display, lib)
        assert not installed and display.precision.encoded_bits is None

    def test_a_read_back_that_names_no_mode_stops_the_launch(self):
        lib, display = VideoLibdpx(), Display()
        answers = iter(["C24", "UNKNOWN"])
        lib.DPxGetVidMode = lambda: next(answers)
        with pytest.raises(DisplayError, match="cannot be read after M16 was written"):
            enter(display, lib)
        assert not installed

    def test_the_host_not_answering_is_an_error_when_another_device_uses_it(self):
        lib, display = VideoLibdpx(), Display()
        link, other = vpixx.dpx_link(lib), object()
        with link.lock:
            link.connect(other)
        select = lib.DPxSelectDevice
        # the host stops answering once the mode has been written
        lib.DPxSelectDevice = lambda name: (
            0 if name == vpixx.HOST_DEVICE and "set M16" in lib.calls else select(name)
        )
        with pytest.raises(DisplayError, match="DATAPIXX3 could not be selected again.*returned 0"):
            enter(display, lib)
        assert not installed and not link.lock.locked()
        lib.DPxSelectDevice = select
        display.close()
        assert lib.modes["VIEWPixx"] == "C24"
        with link.lock:
            link.release(other)

    def test_the_host_not_answering_is_recorded_when_nothing_else_uses_it(self, vendor, caplog):
        # a VIEWPixx with no DATAPixx3 beside it
        vendor.present.discard(vpixx.HOST_DEVICE)
        with caplog.at_level(logging.WARNING):
            _, record = enter(Display(), vendor, vendor_config())
        assert record["video_mode"]["host_reselected"] is False
        assert "no DATAPIXX3 answered" in record["video_mode"]["host_reselect_error"]
        assert record["shader"]["host_reselected"] is False
        assert "could not be selected again" in caplog.text

    def test_a_reselection_that_raises_does_not_hide_the_first_error(self):
        lib, display = VideoLibdpx(), Display()
        lib.fault_on["DPxSetVidMode"] = "DPX_ERR_VID_MODE"
        select = lib.DPxSelectDevice

        def flaky(name: str) -> int:
            if name == vpixx.HOST_DEVICE and "set M16" in lib.calls:
                raise OSError("usb gone")
            return select(name)

        lib.DPxSelectDevice = flaky
        with pytest.raises(DisplayError, match="DPxSetVidMode failed"):
            enter(display, lib)
        assert not vpixx.dpx_link(lib).lock.locked()

    def test_a_pypixxlib_without_the_calls(self):
        lib = VideoLibdpx()
        lib.DPxSetVidMode = None
        lib.DPxGetVidMode = None
        with pytest.raises(DisplayError, match="no DPxSetVidMode, DPxGetVidMode"):
            enter(Display(), lib)
        assert not lib.calls

    def test_no_pypixxlib(self):
        def missing() -> Any:
            raise ImportError("No module named 'pypixxlib'")

        with pytest.raises(DisplayError, match="needs pypixxlib"):
            hbd.enter_high_bit_depth(Display(), config(), load_lib=missing)

    def test_no_pypixxlib_for_the_default_shader(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "pypixxlib", None)
        with pytest.raises(DisplayError, match="pypixxlib.shaders failed"):
            hbd.enter_high_bit_depth(Display(), vendor_config(), load_lib=VideoLibdpx)

    def test_an_adapter_that_fails_puts_the_mode_back_on_close(self):
        lib, display = VideoLibdpx(), Display()
        with pytest.raises(DisplayError, match="GLSL did not compile"):
            enter(
                display,
                lib,
                config(shader=f"{__name__}:broken_shader", shader_teardown=TEARDOWN),
            )
        assert lib.modes["VIEWPixx"] == "M16"
        window = display.window
        display.close()
        # the teardown runs for a set-up that failed half-way too
        assert lib.modes["VIEWPixx"] == "C24" and removed == [window]

    @pytest.mark.parametrize("entry", ["nowhere_at_all:setup", f"{__name__}:no_such_function"])
    def test_a_shader_entry_that_does_not_exist_changes_nothing(self, entry):
        lib, display = VideoLibdpx(), Display()
        with pytest.raises(DisplayError, match="display.high_bit_depth.shader"):
            enter(display, lib, config(shader=entry))
        assert lib.modes["VIEWPixx"] == "C24" and not display.gammas and lib.opens == 0

    def test_the_identity_ramp_cannot_be_set(self):
        lib, display = VideoLibdpx(), Display()

        def refuse(gamma: Any) -> None:
            raise DisplayError("no ramp on this screen")

        display.set_gamma = refuse  # type: ignore[method-assign]
        with pytest.raises(DisplayError, match="identity gamma ramp"):
            enter(display, lib)
        assert not lib.calls

    @pytest.mark.parametrize("shader", ["setup", "pkg:", ":setup", "pkg:not a name"])
    def test_a_malformed_entry_is_a_config_error(self, shader):
        with pytest.raises(ValueError, match="module:function"):
            HighBitDepthConfig(mode="M16", shader=shader)

    def test_an_unknown_mode_is_a_config_error(self):
        with pytest.raises(ValueError):
            HighBitDepthConfig(mode="L48")


class TestTeardown:
    def test_close_removes_the_shader_then_restores_the_mode(self):
        lib, display = VideoLibdpx(), Display()
        enter(display, lib, config(shader_teardown=TEARDOWN))
        window = display.window
        before = len(lib.calls)
        display.close()
        assert removed == [window]
        assert lib.calls[before:] == [
            "select VIEWPixx",
            "set C24",
            "write",
            "update",
            "get",  # the restoration is read back too
            "select DATAPIXX3",
            "close",
        ]
        assert lib.modes["VIEWPixx"] == "C24"
        assert lib.opens == lib.closes == 1
        assert vpixx.dpx_link(lib).holders() == 0

    def test_a_restoration_the_device_ignores_is_an_error(self):
        lib, display = VideoLibdpx(), Display()
        enter(display, lib)
        lib.sticks = False
        with pytest.raises(vpixx.VideoModeError, match="reports video mode M16 after C24"):
            display.close()
        assert vpixx.dpx_link(lib).holders() == 0 and not vpixx.dpx_link(lib).lock.locked()

    def test_another_holder_keeps_the_device_open(self):
        lib, display = VideoLibdpx(), Display()
        link, other = vpixx.dpx_link(lib), object()
        with link.lock:
            link.connect(other)
        enter(display, lib)
        display.close()
        assert lib.closes == 0 and link.holders() == 1
        assert lib.selected == vpixx.HOST_DEVICE
        with link.lock:
            link.release(other)

    def test_a_real_display_closes_its_window_and_says_what_failed(self):
        lib = VideoLibdpx()
        display = PsychoPyDisplay(MONITOR, high_bit_depth=True)
        display.window = window = Window()
        display.high_bit_depth_window = {"use_fbo": True}
        display.set_gamma = lambda gamma: None  # type: ignore[method-assign]
        enter(display, lib, config(shader_teardown=TEARDOWN))  # type: ignore[arg-type]
        lib.present.discard("VIEWPixx")
        with pytest.raises(DisplayError, match="put the VIEWPixx back"):
            display.close()
        assert window.closed and removed == [window]
        assert vpixx.dpx_link(lib).holders() == 0 and not vpixx.dpx_link(lib).lock.locked()


class TestGamma:
    def test_a_gamma_file_is_refused_by_default(self, tmp_path):
        rig = rig_file(tmp_path)
        gamma_beside(rig)
        lib, display = VideoLibdpx(), Display()
        with pytest.raises(ConfigError, match="rig-sim_gamma.yaml.*scrambles"):
            enter(display, lib, None, rig)
        assert lib.modes["VIEWPixx"] == "C24" and not display.gammas and not installed

    def test_identity_runs_with_the_file_recorded_and_not_applied(self, tmp_path, caplog):
        rig = rig_file(tmp_path)
        gamma_beside(rig)
        lib, display = VideoLibdpx(), Display()
        with caplog.at_level(logging.WARNING):
            gamma, record = enter(display, lib, config(gamma="identity"), rig)
        assert display.gammas == [1.0]
        assert gamma["applied"] is False and gamma["exponent"] is None
        assert gamma["file"] == "rig-sim_gamma.yaml" and len(gamma["sha256"]) == 64
        assert gamma["withheld"]["exponent"] == [2.2, 2.2, 2.2]
        assert gamma["inherited"] == [2.2, 2.2, 2.2]
        assert record["gamma_ramp"] == "identity"
        assert "is not applied" in caplog.text

    def test_no_gamma_file_needs_no_choice(self, tmp_path):
        display = Display()
        gamma, _ = enter(display, VideoLibdpx(), None, rig_file(tmp_path))
        assert display.gammas == [1.0]
        assert gamma["file"] is None and "withheld" not in gamma

    def test_a_malformed_gamma_file_still_stops_the_launch(self, tmp_path):
        rig = rig_file(tmp_path)
        gamma_beside(rig, "gamma: [")
        with pytest.raises(ConfigError, match="cannot be read"):
            enter(Display(), VideoLibdpx(), config(gamma="identity"), rig)


class TestTheContrastCheck:
    """The model: a symmetric modulation about a fixed mean, each endpoint
    rounded to the nearest code. Arithmetic on codes, not on light."""

    def test_the_smallest_symmetric_step(self):
        assert contrast_step(8) == pytest.approx(2 / 255)  # 0.78%
        assert contrast_step(16) == pytest.approx(2 / 65535)  # 0.0031%
        assert contrast_step(8, mean=0.25) == pytest.approx(4 / 255)

    def test_the_endpoints_are_what_is_rounded(self):
        check = OutputPrecision().check_contrast(0.1, mean=0.5)
        # 0.45 and 0.55 of 255 codes
        assert (check.low_code, check.high_code) == (115, 140)
        assert check.encoded_contrast == pytest.approx(25 / 255)
        assert check.encoded_mean == pytest.approx(127.5 / 255)
        assert check.error == pytest.approx(abs(25 / 255 - 0.1))
        assert check.representable and check.assumed and check.bits == 8
        assert "symmetric modulation about a fixed mean" in check.model
        assert "nothing about gamma" in check.model

    def test_endpoints_on_one_code_warn_and_say_what_was_computed(self, caplog):
        precision = OutputPrecision()
        with caplog.at_level(logging.WARNING):
            check = precision.check_contrast(0.003, mean=128 / 255)
        assert check.low_code == check.high_code == 128 and check.encoded_contrast == 0.0
        assert not check.representable
        assert "cannot be encoded as asked in 8 bits (assumed" in caplog.text
        assert "1 / ((2**8 - 1) * mean)" in caplog.text
        assert f"{100 * contrast_step(8, 128 / 255):.6g}%" in caplog.text
        assert "not a measurement" in caplog.text
        # no claim about what the panel shows, and no universal error bound
        assert "shown as" not in caplog.text and "half a step" not in caplog.text

    def test_the_same_contrast_is_encoded_at_sixteen_bits(self, caplog):
        precision = OutputPrecision(16, "M16 read back")
        with caplog.at_level(logging.WARNING):
            check = precision.check_contrast(0.003)
        assert check.representable and not check.assumed
        assert (check.low_code, check.high_code) == (32669, 32866)
        assert check.encoded_contrast == pytest.approx(0.003, rel=0.01)
        assert not caplog.text

    def test_a_mean_off_a_code_moves_the_encoded_mean(self):
        check = OutputPrecision().check_contrast(0.5, mean=0.301)
        assert check.encoded_mean != pytest.approx(0.301, abs=1e-6)
        assert check.encoded_mean == pytest.approx(0.301, abs=1 / 255)

    def test_no_contrast_and_large_ones_do_not_warn(self, caplog):
        precision = OutputPrecision()
        with caplog.at_level(logging.WARNING):
            assert precision.check_contrast(0.0).representable
            assert precision.check_contrast(0.5).representable
            assert precision.check_contrast(1.0).representable
        assert not caplog.text

    def test_it_warns_once_per_contrast(self, caplog):
        precision = OutputPrecision()
        with caplog.at_level(logging.WARNING):
            precision.check_contrast(0.003)
            precision.check_contrast(0.003)
        assert caplog.text.count("cannot be encoded") == 1

    def test_every_display_has_a_precision_and_none_claims_one(self):
        for display in (PsychoPyDisplay(MONITOR), SimulatedDisplay(120.0)):
            assert display.precision.encoded_bits is None
            assert "not evidence" in display.precision.basis

    def test_bad_arguments(self):
        with pytest.raises(ValueError):
            contrast_step(0)
        with pytest.raises(ValueError):
            contrast_step(8, mean=0.0)
        with pytest.raises(ValueError):
            OutputPrecision().check_contrast(-0.1)
        with pytest.raises(ValueError, match="beyond the drive's range"):
            OutputPrecision().check_contrast(0.5, mean=0.8)

    def test_the_record_constants_agree(self):
        assert bit_depth.MODE_BITS == {"M16": 16, "C48": 16}
        assert bit_depth.not_requested_record()["requested"] is None


class LowContrastTask(SilentTask):
    """A task that says which contrasts its params ask for."""

    name = "low-contrast-task"

    def shown_contrasts(self):
        return [(0.003, 0.5), (0.2, 0.5)]


class TestATaskDeclaresItsContrasts:
    """The launch path that calls the check: nothing guesses what a
    stimulus draws; the task says, and the session checks and records."""

    def bit_depth(self, tmp_path) -> dict[str, Any]:
        (card,) = (tmp_path / "data").rglob("session.json")
        return json.loads(card.read_text())["display"]["bit_depth"]

    def test_a_task_that_declares_nothing_is_not_checked(self, tmp_path, caplog):
        assert SilentTask(Params()).shown_contrasts() == ()
        with caplog.at_level(logging.WARNING):
            build_task(tmp_path, SilentTask(Params())).run()
        assert "contrasts" not in self.bit_depth(tmp_path)
        assert "cannot be encoded" not in caplog.text

    def test_declared_contrasts_are_checked_at_launch_and_recorded(self, tmp_path, caplog):
        with caplog.at_level(logging.WARNING):
            build_task(tmp_path, LowContrastTask(Params())).run()
        low, high = self.bit_depth(tmp_path)["contrasts"]
        assert low["requested"] == 0.003 and low["representable"] is False
        assert low["assumed"] is True and low["bits"] == 8
        # mid-grey sits between two codes, so the endpoints land one apart
        assert (low["low_code"], low["high_code"]) == (127, 128)
        assert low["encoded_contrast"] == pytest.approx(1 / 255)
        assert high["requested"] == 0.2 and high["representable"] is True
        assert caplog.text.count("cannot be encoded as asked") == 1
        assert "0.3%" in caplog.text

    def test_a_malformed_declaration_stops_the_launch(self, tmp_path):
        class Wrong(SilentTask):
            name = "wrong-contrast-task"

            def shown_contrasts(self):
                return [0.003]

        with pytest.raises(DisplayError, match=r"shown_contrasts\(\) entry 0.003"):
            build_task(tmp_path, Wrong(Params()))

    def test_the_declared_contrasts_use_a_confirmed_modes_bits(self):
        precision = OutputPrecision(16, "M16 read back")
        (record,) = bit_depth.declared_contrast_records(precision, [(0.003, 0.5)])
        assert record["representable"] is True and record["assumed"] is False
