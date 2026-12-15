"""The backlight pulse is a VIEWPixx's: a DATAPixx3 with none attached is not
asked for it (libdpx answers that read with DPX_ERR_USB_SYSDEVSEL_INDEX), and
every other read's fault still fails the reward gate and the sync lines.
Against tests/fake_sdk.py, which answers as the rig did.
"""

from __future__ import annotations

import pytest

from alhazen.config.models import (
    DevicesConfig,
    MonitorConfig,
    RewardHwConfig,
    RigConfig,
    SyncHwConfig,
)
from alhazen.devices import reward as reward_module
from alhazen.devices.reward import make_reward
from alhazen.devices.sync import make_sync
from alhazen.devices.vpixx import DpxFault, backlight_pulse
from alhazen.errors import RewardError, SyncError
from alhazen.session.checks import _check_reward
from fake_sdk import FakeLibdpx, install_fake_libdpx

PUMP = {"model": "WPI SP220i", "syringe_diameter_mm": 14.5, "rate_ul_per_min": 3000.0}
GATE = RewardHwConfig(backend="datapixx", channel="dout0", polarity="active_low", pump=PUMP)
SYNC_15 = SyncHwConfig(backend="datapixx", event_lines={"A": "DATAPIXX3/dout15"})
SYSDEVSEL = "DPX_ERR_USB_SYSDEVSEL_INDEX"
# Every read the gate makes besides the backlight pulse that the fake can fault.
GATE_READS = ["DPxUpdateRegCache", "DPxGetDoutValue", "DPxIsDoutPixelMode", "DPxIsDoutSchedRunning"]


@pytest.fixture
def libdpx(monkeypatch) -> FakeLibdpx:
    lib = install_fake_libdpx(monkeypatch)
    monkeypatch.setattr(reward_module.time, "sleep", lambda s: None)
    return lib


class TestHelper:
    def test_the_fake_faults_the_read_without_a_viewpixx_as_the_rig_did(self, libdpx):
        assert libdpx.DPxIsDoutBacklightPulse() == 0
        assert libdpx.DPxGetError() == SYSDEVSEL

    def test_without_a_viewpixx_the_read_is_not_made(self, libdpx):
        on, basis = backlight_pulse(libdpx)
        assert on is None and basis.startswith("not applicable: no VIEWPixx")
        assert "DPxIsDoutBacklightPulse" not in libdpx.call_log
        assert libdpx.DPxGetError() == "DPX_SUCCESS"

    @pytest.mark.parametrize("on", [False, True])
    def test_with_a_viewpixx_it_is_read_from_the_device(self, libdpx, on):
        libdpx.present.add("VIEWPIXX")
        libdpx.backlight_pulse = on
        assert backlight_pulse(libdpx) == (on, "read from the device")

    def test_a_fault_on_the_read_is_named_and_cleared_there(self, libdpx):
        libdpx.present.add("VIEWPIXX")
        libdpx.fault_on["DPxIsDoutBacklightPulse"] = "DPX_ERR_USB_REQ_FAILED"
        with pytest.raises(DpxFault, match="DPX_ERR_USB_REQ_FAILED.*from DPxIsDoutBacklightPulse"):
            backlight_pulse(libdpx)
        assert libdpx.DPxGetError() == "DPX_SUCCESS"

    def test_a_fault_on_the_detection_is_a_fault_not_an_absent_viewpixx(self, libdpx):
        libdpx.fault_on["DPxDetectDevice"] = "DPX_ERR_USB_REQ_FAILED"
        with pytest.raises(DpxFault, match="from DPxDetectDevice"):
            backlight_pulse(libdpx)

    def test_an_earlier_reads_fault_is_raised_as_it_was_left(self, libdpx):
        libdpx.error, libdpx.error_string = "DPX_ERR_USB_REQ_FAILED", "earlier"
        with pytest.raises(DpxFault, match=r"^DPX_ERR_USB_REQ_FAILED \(earlier\)$"):
            backlight_pulse(libdpx)
        assert "DPxDetectDevice" not in libdpx.call_log


class TestRewardGate:
    def test_without_a_viewpixx_the_gate_opens_and_says_not_applicable(self, libdpx):
        reward = make_reward(GATE)
        assert reward.preflight["backlight_pulse"] is None
        assert reward.preflight["backlight_pulse_basis"].startswith("not applicable")
        assert "DPxIsDoutBacklightPulse" not in libdpx.call_log
        assert libdpx.dout_writes == [(1, 1)]
        reward.close()

    def test_check_rig_passes_and_records_it(self, libdpx, tmp_path):
        rig = RigConfig(
            monitor=MonitorConfig(
                width_px=1920, height_px=1080, width_cm=52.0, distance_cm=57.0, refresh_rate_hz=120
            ),
            devices=DevicesConfig(reward=GATE),
            data_root=tmp_path,
        )
        result = _check_reward(rig, pulse=False)
        assert result.ok, result.detail
        assert result.evidence["preflight"]["backlight_pulse"] is None
        assert result.evidence["preflight"]["backlight_pulse_basis"].startswith("not applicable")

    def test_with_a_viewpixx_and_the_pulse_off_it_is_read_as_false(self, libdpx):
        libdpx.present.add("VIEWPIXX")
        reward = make_reward(GATE)
        assert reward.preflight["backlight_pulse"] is False
        assert reward.preflight["backlight_pulse_basis"] == "read from the device"
        reward.close()

    def test_with_a_viewpixx_and_the_pulse_on_it_is_refused_as_before(self, libdpx):
        libdpx.present.add("VIEWPIXX")
        libdpx.backlight_pulse = True
        with pytest.raises(
            RewardError, match="refused before any digital-output write.*backlight pulse is on"
        ):
            make_reward(GATE)
        assert libdpx.dout_writes == [] and libdpx.closes == 1

    @pytest.mark.parametrize("viewpixx", [False, True])
    @pytest.mark.parametrize("call", GATE_READS)
    def test_a_fault_on_another_read_still_fails_the_gate(self, libdpx, call, viewpixx):
        if viewpixx:
            libdpx.present.add("VIEWPIXX")
        libdpx.fault_on[call] = "DPX_ERR_USB_REQ_FAILED"
        with pytest.raises(
            RewardError,
            match=rf"reward gate DATAPIXX3/dout0: the DATAPIXX3 reported "
            rf"DPX_ERR_USB_REQ_FAILED \({call} failed\)$",
        ):
            make_reward(GATE)
        assert libdpx.dout_writes == [] and libdpx.closes == 1

    def test_a_fault_on_the_backlight_read_fails_the_gate_and_names_the_read(self, libdpx):
        libdpx.present.add("VIEWPIXX")
        libdpx.fault_on["DPxIsDoutBacklightPulse"] = "DPX_ERR_USB_REQ_FAILED"
        with pytest.raises(RewardError, match="reported DPX_ERR_USB_REQ_FAILED.*BacklightPulse"):
            make_reward(GATE)
        assert libdpx.dout_writes == []

    def test_a_pypixxlib_without_the_detection_opens_nothing(self, libdpx, monkeypatch):
        monkeypatch.delattr(FakeLibdpx, "DPxDetectDevice")
        with pytest.raises(RewardError, match="lacks DPxDetectDevice.*Nothing was opened"):
            make_reward(GATE)
        assert libdpx.opens == 0


class TestSyncLines:
    def test_without_a_viewpixx_dout_15_opens_and_says_not_applicable(self, libdpx):
        sync = make_sync(SYNC_15)
        assert sync.preflight["backlight_pulse"] is None
        assert sync.preflight["backlight_pulse_basis"].startswith("not applicable")
        assert "DPxIsDoutBacklightPulse" not in libdpx.call_log
        sync.close()

    def test_with_a_viewpixx_and_the_pulse_on_dout_15_is_refused_as_before(self, libdpx):
        libdpx.present.add("VIEWPIXX")
        libdpx.backlight_pulse = True
        with pytest.raises(SyncError, match="DOUT 15 refused: the backlight pulse is on"):
            make_sync(SYNC_15)
        assert libdpx.dout_writes == [] and libdpx.closes == 1

    def test_with_a_viewpixx_and_the_pulse_off_it_is_read_as_false(self, libdpx):
        libdpx.present.add("VIEWPIXX")
        sync = make_sync(SYNC_15)
        assert sync.preflight["backlight_pulse"] is False
        assert sync.preflight["backlight_pulse_basis"] == "read from the device"
        sync.close()

    @pytest.mark.parametrize("viewpixx", [False, True])
    @pytest.mark.parametrize("call", ["DPxUpdateRegCache", "DPxIsDoutPixelMode"])
    def test_a_fault_on_another_read_still_fails_sync(self, libdpx, call, viewpixx):
        if viewpixx:
            libdpx.present.add("VIEWPIXX")
        libdpx.fault_on[call] = "DPX_ERR_USB_REQ_FAILED"
        with pytest.raises(
            SyncError,
            match=rf"sync lines on the DATAPIXX3: it reported "
            rf"DPX_ERR_USB_REQ_FAILED \({call} failed\)$",
        ):
            make_sync(SYNC_15)
        assert libdpx.dout_writes == [] and libdpx.closes == 1

    def test_a_fault_on_the_backlight_read_fails_sync(self, libdpx):
        libdpx.present.add("VIEWPIXX")
        libdpx.fault_on["DPxIsDoutBacklightPulse"] = "DPX_ERR_USB_REQ_FAILED"
        with pytest.raises(SyncError, match="reported DPX_ERR_USB_REQ_FAILED.*BacklightPulse"):
            make_sync(SYNC_15)
