"""The display, the hardware and the installed packages, on record with the
run before its first trial (scientific review 3.2).

session.json said which backend each device was and what the refresh
measured, and nothing of the window itself: whether it was fullscreen, what
drew it, at what depth, whether a compositor or variable refresh sat between
a flip and the panel. Nor which DATAPixx, on which firmware, or which
packages the interpreter had.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from tests.unit.test_gamma_launch_paths import build, rig_file
from tests.unit.test_measure_jobs import MONITOR

from alhazen.config.loader import load_rig
from alhazen.config.models import ConfigError, DisplayConfig
from alhazen.data.environment import environment_record, installed_packages, packages_lock
from alhazen.devices import vpixx
from alhazen.display import record as display_record
from alhazen.display.psychopy_backend import PsychoPyDisplay
from alhazen.display.simulated import SimulatedDisplay
from fake_sdk import install_fake_libdpx


def card_of(tmp_path: Path) -> dict[str, Any]:
    found = list((tmp_path / "data").rglob("session.json"))
    assert len(found) == 1
    return json.loads(found[0].read_text(encoding="utf-8"))


def run_dir_of(tmp_path: Path) -> Path:
    return next((tmp_path / "data").rglob("session.json")).parent


class Window:
    """What PsychoPyDisplay.describe reads of a PsychoPy window."""

    def __init__(self, fullscreen: bool = True, size=(1920, 1080)) -> None:
        self._isFullScr = fullscreen
        self.frameBufferSize = size
        self.size = size


def psychopy_display(window: Window | None, *, windowed: bool = False) -> PsychoPyDisplay:
    display = PsychoPyDisplay(MONITOR, windowed=windowed)
    display.window = window
    return display


def window_record(**changes: Any) -> dict[str, Any]:
    record = {
        "backend": "psychopy",
        "window": True,
        "fullscreen": True,
        "compositor": {"state": "off", "how": "test"},
        "variable_refresh": {"state": "off", "how": "test"},
    }
    record.update(changes)
    return record


class TestTheDisplayBlock:
    def test_it_is_in_session_json_before_the_first_trial(self, tmp_path):
        seen: list[dict[str, Any]] = []
        runner = build(rig_file(tmp_path))
        inner = runner._build_trial

        def build_trial(setup):
            seen.append(card_of(tmp_path))
            return inner(setup)

        runner._build_trial = build_trial
        runner.run()

        assert seen, "no trial was built"
        display = seen[0]["display"]
        assert display["backend"] == "simulated"
        assert display["window"] is False
        assert display["refresh"]["rate_hz"] == pytest.approx(MONITOR.refresh_rate_hz)
        assert display["refresh"]["source"] in ("refresh_rate_check", "frame_period_measurement")
        for key in ("fullscreen", "framebuffer", "gl", "bits_per_channel"):
            assert key in display and display[key] is None
        assert display["compositor"]["state"] == "off"
        assert display["variable_refresh"]["state"] == "unknown"
        # The gamma record of 3.1 is still there, and display_timing where
        # readers already look for it.
        assert display["gamma"]["applied"] is False
        assert seen[0]["display_timing"]["refresh_rate_hz"] == display["refresh"]["rate_hz"]

    def test_the_measured_spread_is_carried_and_is_not_called_an_onset(self):
        timing = {
            "source": "frame_period_measurement",
            "refresh_rate_hz": 120.0,
            "measured": {
                "sd_s": 1e-5,
                "min_s": 0.0083,
                "max_s": 0.0084,
                "n_intervals": 239,
                "n_missed_refreshes": 0,
                "time_base": "session clock at flip() return",
            },
        }
        refresh = display_record.refresh_record(timing)
        assert refresh["sd_s"] == 1e-5
        assert (refresh["min_s"], refresh["max_s"]) == (0.0083, 0.0084)
        assert "flip() return" in refresh["time_base"]

    def test_a_psychopy_window_reports_fullscreen_and_its_framebuffer(self):
        facts = psychopy_display(Window(fullscreen=True, size=(1920, 1080))).describe()
        assert facts["backend"] == "psychopy"
        assert facts["window"] is True
        assert facts["fullscreen"] is True
        assert facts["framebuffer"] == {"width_px": 1920, "height_px": 1080}
        assert facts["configured"]["width_px"] == MONITOR.width_px
        # No GL context in a test: unread, and not made up.
        assert "gl" in facts and "bits_per_channel" in facts

    def test_a_windowed_run_is_recorded_as_one(self):
        facts = psychopy_display(Window(fullscreen=False), windowed=True).describe()
        assert facts["fullscreen"] is False
        assert facts["requested_fullscreen"] is False

    def test_a_display_that_cannot_describe_itself_is_recorded_with_nothing_guessed(self):
        class Bare:
            pass

        record = display_record.describe_display(Bare())
        assert record["backend"] == "Bare"
        assert record["fullscreen"] is None and record["gl"] is None
        # not knowing is not "no window"
        assert record["window"] is None
        assert "describe" in record["not_read"]
        assert record["compositor"]["how"] != "no window: nothing is drawn to a screen"

    def test_a_describe_that_raises_is_recorded_and_does_not_raise(self):
        class Broken:
            def describe(self):
                raise RuntimeError("GL context lost")

        record = display_record.describe_display(Broken())
        assert record["window"] is None and record["fullscreen"] is None
        assert "GL context lost" in record["not_read"]

    def test_a_describe_that_returns_nonsense_is_recorded_as_unknown(self):
        class Odd:
            def describe(self):
                return ["not", "a", "mapping"]

        record = display_record.describe_display(Odd())
        assert record["window"] is None and "mapping" in record["not_read"]

    def test_a_window_value_that_is_not_a_bool_is_unknown(self):
        class Vague:
            def describe(self):
                return {"backend": "vague", "window": 0}

        assert display_record.describe_display(Vague())["window"] is None

    def test_the_declared_variable_refresh_is_recorded(self):
        record = display_record.describe_display(
            SimulatedDisplay(120.0), declared_variable_refresh="on"
        )
        assert record["variable_refresh"]["state"] == "on"
        assert "declared" in record["variable_refresh"]["how"]


class TestCompositor:
    def test_macos_always_composites(self):
        assert display_record.compositor(platform="darwin")["state"] == "on"

    def test_a_wayland_session_composites(self, monkeypatch):
        monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
        assert display_record.compositor(platform="linux")["state"] == "on"

    def test_no_display_server_is_unknown_not_off(self, monkeypatch):
        for name in ("WAYLAND_DISPLAY", "XDG_SESSION_TYPE", "DISPLAY"):
            monkeypatch.delenv(name, raising=False)
        assert display_record.compositor(platform="linux")["state"] == "unknown"

    def test_a_query_that_fails_is_unknown_and_does_not_raise(self, monkeypatch):
        monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
        monkeypatch.delenv("XDG_SESSION_TYPE", raising=False)
        monkeypatch.setenv("DISPLAY", ":0")

        def broken(screen_index):
            raise OSError("no X")

        monkeypatch.setattr(display_record, "_x11_compositor", broken)
        state = display_record.compositor(platform="linux")
        assert state["state"] == "unknown" and "no X" in state["how"]


class TestRefusals:
    def test_nothing_is_refused_by_default(self):
        assert DisplayConfig().refuse == ()
        record = window_record(
            fullscreen=False,
            compositor={"state": "on", "how": "test"},
            variable_refresh={"state": "unknown", "how": "test"},
        )
        assert display_record.refusals(record, DisplayConfig().refuse) == []

    def test_a_named_state_that_is_on_is_refused(self):
        record = window_record(fullscreen=False, compositor={"state": "on", "how": "DWM"})
        reasons = display_record.refusals(record, ("windowed", "compositor"))
        assert len(reasons) == 2
        assert "not fullscreen" in reasons[0] and "DWM" in reasons[1]

    def test_a_named_state_that_cannot_be_read_is_refused_too(self):
        record = window_record(variable_refresh={"state": "unknown", "how": "not declared"})
        (reason,) = display_record.refusals(record, ("variable_refresh",))
        assert "could not be shown to be off" in reason

    def test_states_known_to_be_off_pass(self):
        assert display_record.refusals(window_record(), display_record.REFUSABLE) == []

    def test_a_display_with_no_window_is_never_refused(self):
        record = display_record.describe_display(SimulatedDisplay(120.0))
        assert display_record.refusals(record, display_record.REFUSABLE) == []

    def test_a_display_that_cannot_describe_itself_is_refused_when_the_rig_refuses(self):
        class Bare:
            pass

        record = display_record.describe_display(Bare(), declared_variable_refresh="off")
        reasons = display_record.refusals(record, ("windowed",))
        assert len(reasons) == 1 and "could not be shown fullscreen" in reasons[0]
        # and nothing is refused by default
        assert display_record.refusals(record, ()) == []

    def test_a_describe_that_raises_is_refused_when_the_rig_refuses(self):
        class Broken:
            def describe(self):
                raise RuntimeError("GL context lost")

        record = display_record.describe_display(Broken())
        (reason,) = display_record.refusals(record, ("windowed",))
        assert "GL context lost" in reason

    def test_a_malformed_state_is_unknown_and_refused(self):
        record = window_record(compositor="off")
        (reason,) = display_record.refusals(record, ("compositor",))
        assert "could not be shown to be off" in reason

    def test_a_describe_that_raises_does_not_stop_a_default_launch(self, tmp_path, monkeypatch):
        def broken(self):
            raise RuntimeError("GL context lost")

        monkeypatch.setattr(SimulatedDisplay, "describe", broken)
        build(rig_file(tmp_path)).run()
        display = card_of(tmp_path)["display"]
        assert display["window"] is None and "GL context lost" in display["not_read"]

    def test_a_describe_that_raises_stops_a_launch_that_refuses(self, tmp_path, monkeypatch):
        path = rig_file(tmp_path)
        rig = yaml.safe_load(path.read_text())
        rig["display"]["refuse"] = ["windowed"]
        path.write_text(yaml.safe_dump(rig))

        def broken(self):
            raise RuntimeError("GL context lost")

        monkeypatch.setattr(SimulatedDisplay, "describe", broken)
        with pytest.raises(ConfigError, match="could not be shown fullscreen"):
            build(path)

    def test_the_session_is_refused_before_it_is_built(self, tmp_path, monkeypatch):
        path = rig_file(tmp_path)
        rig = yaml.safe_load(path.read_text())
        rig["display"]["refuse"] = ["windowed"]
        path.write_text(yaml.safe_dump(rig))
        monkeypatch.setattr(
            SimulatedDisplay,
            "describe",
            lambda self: {"backend": "psychopy", "window": True, "fullscreen": False},
        )
        with pytest.raises(ConfigError, match="not fullscreen"):
            build(path)

    def test_an_unknown_state_in_the_rig_file_is_a_config_error(self, tmp_path):
        path = rig_file(tmp_path)
        rig = yaml.safe_load(path.read_text())
        rig["display"]["refuse"] = ["tearing"]
        path.write_text(yaml.safe_dump(rig))
        with pytest.raises(ConfigError):
            load_rig(path)

    def test_a_rig_file_without_the_new_keys_still_loads(self, tmp_path):
        rig = load_rig(rig_file(tmp_path))
        assert rig.display.refuse == () and rig.display.variable_refresh is None


class Holder:
    pass


def vendor_production_info() -> dict[str, str]:
    """The shape pypixxlib's DPxReadProductionInfo returns (dpxDevice.py)."""
    return {
        "Part Number": "VPX-DPX-3000A",
        "Shipping Date": "2021-03-04",
        "Assembly REV": "C",
        "Expiration Date": "2024-03-04",
        "S/N": "S0001234",
    }


class TestHardware:
    @pytest.fixture
    def link(self, monkeypatch):
        lib = install_fake_libdpx(monkeypatch)
        link = vpixx.dpx_link(lib)
        link.holder = Holder()
        with link.lock:
            link.connect(link.holder)
        yield link
        with link.lock:
            link.release(link.holder)

    def test_no_open_device_records_nothing(self):
        assert vpixx.vpixx_records([Holder(), None]) == []

    def test_part_number_and_firmware_are_read_from_the_device(self, link):
        (record,) = vpixx.vpixx_records([link.holder])
        assert record["device"] == vpixx.HOST_DEVICE
        assert record["part_number"] == link.libdpx.part_number
        assert record["firmware_revision"] == link.libdpx.firmware_rev

    def test_a_call_this_pypixxlib_lacks_is_named_and_not_guessed(self, link):
        (record,) = vpixx.vpixx_records([link.holder])
        assert "serial" not in record
        assert "DPxReadProductionInfo" in record["not_read"]["serial"]
        assert record["interface_video"] == {}
        assert "DPxGetVidMode" in record["not_read"]["video_mode"]

    def test_the_serial_is_the_production_records_and_nothing_else_of_it_is_kept(self, link):
        lib = link.libdpx
        lib.DPxReadProductionInfo = vendor_production_info
        lib.DPxGetID = lambda: 7
        (record,) = vpixx.vpixx_records([link.holder])
        assert record["serial"] == "S0001234" and record["id"] == 7
        assert "serial" not in record.get("not_read", {})
        text = json.dumps(record)
        for kept_out in ("Shipping", "2021-03-04", "Expiration", "2024-03-04", "Assembly"):
            assert kept_out not in text

    @pytest.mark.parametrize(
        ("info", "why"),
        [
            ({"Part Number": "VPX"}, "no 'S/N' field"),
            (None, "no 'S/N' field"),
            ({"S/N": ""}, "empty"),
            ({"S/N": None}, "not a serial number"),
        ],
    )
    def test_a_production_record_without_a_serial_is_not_read(self, link, info, why):
        link.libdpx.DPxReadProductionInfo = lambda: info
        (record,) = vpixx.vpixx_records([link.holder])
        assert "serial" not in record and why in record["not_read"]["serial"]

    def test_a_production_read_that_raises_is_not_read(self, link):
        def broken():
            raise RuntimeError("SPI busy")

        link.libdpx.DPxReadProductionInfo = broken
        (record,) = vpixx.vpixx_records([link.holder])
        assert "SPI busy" in record["not_read"]["serial"]
        assert record["part_number"] == link.libdpx.part_number

    def test_the_interfaces_video_registers_are_recorded_as_the_interfaces(self, link):
        lib = link.libdpx
        lib.present.add("VIEWPIXX")
        lib.DPxGetVidMode = lambda: "L48"
        lib.DPxIsVidScanningBacklight = lambda: 1
        (record,) = vpixx.vpixx_records([link.holder])
        assert record["interface_video"] == {
            "video_mode": "L48",
            "scanning_backlight_register": True,
        }
        assert "scanning_backlight" not in record and "video" not in record

    @pytest.mark.parametrize("value", [None, "yes", 1.5, object()])
    def test_a_flag_that_is_not_a_number_is_not_read_as_false(self, link, value):
        link.libdpx.present.add("VIEWPIXX")
        link.libdpx.DPxGetVidMode = lambda: "L48"
        link.libdpx.DPxIsVidScanningBacklight = lambda: value
        (record,) = vpixx.vpixx_records([link.holder])
        assert "scanning_backlight_register" not in record["interface_video"]
        assert "scanning_backlight_register" in record["not_read"]

    def test_without_a_viewpixx_the_scanning_backlight_is_not_asked(self, link):
        # A DATAPixx3 with no VIEWPixx: libdpx answers the read with
        # DPX_ERR_USB_SYSDEVSEL_INDEX and its DLL prints "ERROR: Invalid
        # device for current operation", so the read is not made at all.
        lib = link.libdpx
        assert "VIEWPIXX" not in lib.present
        asked = []

        def scanning_backlight():
            asked.append(True)
            lib.error = "DPX_ERR_USB_SYSDEVSEL_INDEX"
            lib.error_string = "Illegal system device index"
            return 0

        lib.DPxGetVidMode = lambda: "M16"
        lib.DPxIsVidScanningBacklight = scanning_backlight
        (record,) = vpixx.vpixx_records([link.holder])
        assert asked == []
        assert record["interface_video"] == {"video_mode": "M16"}
        assert "not applicable" in record["not_read"]["scanning_backlight_register"]
        assert vpixx.dpx_fault(lib) is None

    def test_a_detection_that_faults_is_recorded_not_raised(self, link):
        lib = link.libdpx
        lib.DPxGetVidMode = lambda: "M16"

        def detect(name, offset=0):
            lib.error = "DPX_ERR_USB_SYSDEVSEL_INDEX"
            lib.error_string = "Illegal system device index"
            return 0

        lib.DPxDetectDevice = detect
        (record,) = vpixx.vpixx_records([link.holder])
        assert record["interface_video"] == {"video_mode": "M16"}
        assert "could not be read" in record["not_read"]["scanning_backlight_register"]

    def test_a_video_mode_of_none_is_not_read(self, link):
        link.libdpx.DPxGetVidMode = lambda: None
        (record,) = vpixx.vpixx_records([link.holder])
        assert "video_mode" not in record["interface_video"]
        assert "returned nothing" in record["not_read"]["video_mode"]

    def test_the_panel_is_unknown_with_the_reason(self):
        panel = vpixx.panel_video_unknown()
        for key in ("video_mode", "scanning_backlight"):
            assert panel[key]["state"] == "unknown"
            assert "not queried" in panel[key]["how"]

    def test_devices_that_cannot_be_looked_through_record_nothing(self, link):
        class Hostile:
            @property
            def __dict__(self):
                raise RuntimeError("no")

        assert vpixx.vpixx_records([Hostile()]) == []

    def test_a_read_that_raises_is_recorded_and_does_not_stop_the_session(self, link):
        def broken():
            raise RuntimeError("USB gone")

        link.libdpx.DPxGetVidMode = broken
        (record,) = vpixx.vpixx_records([link.holder])
        assert "USB gone" in record["not_read"]["video_mode"]

    def test_a_busy_link_is_recorded_as_not_read(self, link, monkeypatch):
        monkeypatch.setattr(vpixx, "LOCK_TIMEOUT_S", 0.01)
        with link.lock:
            (record,) = vpixx.vpixx_records([link.holder])
        assert "busy" in record["not_read"]["all"]

    def test_a_device_wrapped_by_another_is_found(self, link):
        class Wrapper:
            def __init__(self, inner):
                self._inner = inner

        (record,) = vpixx.vpixx_records([Wrapper(link.holder)])
        assert record["part_number"] == link.libdpx.part_number

    def test_a_link_another_object_holds_is_not_this_sessions(self, link):
        assert vpixx.vpixx_records([Holder()]) == []

    def test_the_session_records_it_with_the_display(self, tmp_path, link):
        from alhazen.devices.sync import NullSync

        link.libdpx.present.add("VIEWPIXX")
        link.libdpx.DPxGetVidMode = lambda: "M16"
        link.libdpx.DPxIsVidScanningBacklight = lambda: 0
        sync = NullSync()
        sync._device = link.holder  # a session device that holds the link
        build(rig_file(tmp_path), sync=sync).run()
        card = card_of(tmp_path)
        (device,) = card["hardware"]["vpixx"]
        assert device["firmware_revision"] == link.libdpx.firmware_rev
        assert "interface_video" not in device
        shown = card["display"]["vpixx"]
        # the DATAPixx3's registers are the interface's, not the panel's
        assert shown["interface"] == [
            {
                "device": vpixx.HOST_DEVICE,
                "video_mode": "M16",
                "scanning_backlight_register": False,
            }
        ]
        assert shown["panel"]["scanning_backlight"]["state"] == "unknown"
        assert shown["panel"]["video_mode"]["state"] == "unknown"
        # `devices` is still which backend each device was.
        assert "display" in card["devices"]

    def test_a_session_with_no_vpixx_device_has_no_hardware_key(self, tmp_path):
        build(rig_file(tmp_path)).run()
        card = card_of(tmp_path)
        assert "hardware" not in card and "vpixx" not in card["display"]


class TestPackageLock:
    def test_the_run_keeps_the_installed_packages_and_their_hash(self, tmp_path):
        build(rig_file(tmp_path)).run()
        card = card_of(tmp_path)
        lock = (run_dir_of(tmp_path) / "packages.lock").read_bytes()
        packages = card["environment"]["packages"]
        assert packages["file"] == card["files"]["packages"] == "packages.lock"
        assert packages["sha256"] == hashlib.sha256(lock).hexdigest()
        lines = lock.decode().splitlines()
        assert packages["n"] == len(lines) > 0
        assert lines == sorted(set(lines))
        assert any(line.startswith("numpy==") for line in lines)
        assert card["environment"]["python"].count(".") == 2

    def test_the_lock_is_in_the_manifest(self, tmp_path):
        build(rig_file(tmp_path)).run()
        manifest = (run_dir_of(tmp_path) / "manifest.yaml").read_text()
        assert "packages.lock" in manifest

    def test_the_lock_names_no_folder_or_machine(self, tmp_path):
        text = packages_lock().decode()
        record = environment_record(packages_lock())
        assert "/" not in text and "\\" not in text
        assert all("==" in line for line in installed_packages())
        assert record["project_lock"] is None
        assert str(tmp_path) not in json.dumps(record)

    def test_the_experiments_uv_lock_is_recorded_by_hash(self, tmp_path):
        (tmp_path / "uv.lock").write_bytes(b"version = 1\n")
        record = environment_record(b"a==1\n", tmp_path)
        assert record["project_lock"] == {
            "file": "uv.lock",
            "sha256": hashlib.sha256(b"version = 1\n").hexdigest(),
        }
        assert record["packages"]["n"] == 1


class TestARealGateIsFound:
    def test_a_datapixx_reward_gate_the_session_holds_is_recorded(self, tmp_path, monkeypatch):
        from alhazen.config.models import RewardHwConfig
        from alhazen.devices.reward import DatapixxReward

        lib = install_fake_libdpx(monkeypatch)
        pump = {"model": "WPI SP220i", "syringe_diameter_mm": 14.5, "rate_ul_per_min": 3000.0}
        gate = DatapixxReward(
            RewardHwConfig(backend="datapixx", channel="dout0", polarity="active_low", pump=pump)
        )
        try:
            (record,) = vpixx.vpixx_records([gate, None, None])
        finally:
            gate.close()
        assert record["firmware_revision"] == lib.firmware_rev
        assert vpixx.vpixx_records([gate]) == []


class TestTheInventoryNeverStopsALaunch:
    def test_a_metadata_listing_that_raises_is_recorded_and_the_run_starts(
        self, tmp_path, monkeypatch
    ):
        from alhazen.data import environment

        def broken():
            raise OSError("site-packages unreadable")

        # the inventory's own listing; the snapshot's older digest is not this PR's
        monkeypatch.setattr(environment, "installed_packages", broken)
        build(rig_file(tmp_path)).run()
        card = card_of(tmp_path)
        packages = card["environment"]["packages"]
        assert packages["file"] is None
        assert "site-packages unreadable" in packages["not_read"]
        assert "packages" not in card["files"]
        assert not (run_dir_of(tmp_path) / "packages.lock").exists()

    def test_one_unreadable_distribution_is_left_out(self, monkeypatch):
        from alhazen.data import environment

        class Good:
            metadata = {"Name": "Some_Pkg"}
            version = "1.2"

        class Bad:
            @property
            def metadata(self):
                raise ValueError("corrupt METADATA")

            version = "0"

        class Nameless:
            metadata = None
            version = "3"

        monkeypatch.setattr(
            environment.metadata, "distributions", lambda: [Bad(), Good(), Nameless()]
        )
        assert installed_packages() == ["some-pkg==1.2"]

    def test_the_record_says_it_is_an_inventory_not_proof_of_imports(self):
        what = environment_record(packages_lock())["packages"]["what"]
        assert "installed" in what and "not proof" in what
