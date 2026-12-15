"""The device summary a session publishes (devices/device_status.py): what
each state claims, and that it claims no more than the session knows."""

from __future__ import annotations

from types import SimpleNamespace as NS

import pytest

from alhazen.devices import device_status as ds
from alhazen.devices.stand_ins import ABSENT, REAL, STAND_IN, UNUSED, DeviceIdentity


def _rig(**devices):
    return NS(
        monitor=NS(width_px=1920, height_px=1080, refresh_rate_hz=120.0),
        display=NS(backend="psychopy"),
        devices=NS(
            **{
                "eyetracker": None,
                "reward": None,
                "sync": None,
                "recording": None,
                "spikes": None,
                **devices,
            }
        ),
    )


def _ids(**backends):
    """Real devices by backend; a tuple is (backend, role)."""
    out = {}
    for device, value in backends.items():
        backend, role = value if isinstance(value, tuple) else (value, REAL)
        out[device] = DeviceIdentity(device=device, backend=backend, role=role, source="rig")
    return out


def _by_id(units):
    return {unit["id"]: unit for unit in units}


def _roles(units):
    return {role["role"]: role for unit in units for role in unit["roles"]}


def test_a_nidaq_that_pays_and_marks_is_one_unit_with_both_roles():
    rig = _rig(
        reward=NS(backend="nidaq", device="Dev1", channel="ao0"),
        sync=NS(backend="nidaq", device="Dev1"),
    )
    units = ds.device_status(_ids(display="psychopy", reward="nidaq", sync="nidaq"), rig)
    assert [unit["kind"] for unit in units] == ["display", "nidaq"]
    daq = units[1]
    assert daq["name"] == "NI-DAQ"
    assert [role["role"] for role in daq["roles"]] == ["reward", "sync"]
    assert [role["label"] for role in daq["roles"]] == ["Reward", "Event lines"]


def test_a_datapixx_reward_beside_a_nidaq_sync_stays_two_units():
    units = ds.device_status(
        _ids(display="psychopy", reward="datapixx", sync="nidaq"),
        _rig(reward=NS(backend="datapixx", device="", channel="dout0"), sync=NS(backend="nidaq")),
    )
    assert [unit["kind"] for unit in units] == ["display", "datapixx", "nidaq"]


def test_the_order_is_fixed_whatever_order_the_identities_come_in():
    ids = _ids(
        spikes="spikeglx",
        recording="spikeglx",
        sync="nidaq",
        reward="datapixx",
        eyetracker="eyelink",
        display="psychopy",
    )
    rig = _rig(recording=NS(backend="spikeglx", verify="off"))
    kinds = [unit["kind"] for unit in ds.device_status(ids, rig)]
    assert kinds == ["display", "eyelink", "datapixx", "nidaq", "spikeglx", "probe"]


def test_a_device_the_rig_lacks_is_left_out_and_one_it_has_never_is():
    ids = _ids(display="psychopy", eyetracker=(None, ABSENT), reward=("nidaq", UNUSED))
    units = _by_id(
        ds.device_status(ids, _rig(reward=NS(backend="nidaq", device="Dev1", channel="ao0")))
    )
    assert "eyetracker" not in units
    assert units["reward"]["state"] == ds.NOT_USED


@pytest.mark.parametrize(
    "device", ["display", "eyetracker", "reward", "sync", "recording", "spikes"]
)
def test_a_stand_in_is_simulated_and_never_any_connected_state(device):
    backend = {"display": "simulated", "eyetracker": "mouse_sim"}.get(device, "simulated")
    units = ds.device_status(_ids(**{device: (backend, STAND_IN)}), _rig())
    (role,) = _roles(units).values()
    assert role["state"] == ds.SIMULATED
    assert role["word"] == "Simulated"
    assert "No hardware" in role["evidence"]


def test_a_stand_in_built_for_a_real_backend_is_still_simulated():
    """Simulate mode keeps the rig's backend name on a stand-in object."""
    units = ds.device_status(_ids(reward=("nidaq", STAND_IN), sync=("nidaq", STAND_IN)), _rig())
    assert {role["state"] for role in _roles(units).values()} == {ds.SIMULATED}
    assert all(unit["name"] != "NI-DAQ" for unit in units), "no real hardware is named"


def test_reward_and_sync_are_commanded_never_live():
    rig = _rig(
        reward=NS(backend="nidaq", device="Dev1", channel="ao0"),
        sync=NS(backend="nidaq", device="Dev1"),
    )
    roles = _roles(ds.device_status(_ids(reward="nidaq", sync="nidaq"), rig))
    for name in ("reward", "sync"):
        assert roles[name]["state"] == ds.UNVERIFIED
        assert roles[name]["word"] == "Commanded"
        assert ds.LIVE not in roles[name]["knowable"]
    assert "juice flowed" in roles["reward"]["evidence"]


def test_a_latched_reward_fault_is_a_fault_with_its_reason_and_the_sync_role_is_untouched():
    rig = _rig(
        reward=NS(backend="nidaq", device="Dev1", channel="ao0"),
        sync=NS(backend="nidaq", device="Dev1"),
    )
    units = ds.device_status(_ids(reward="nidaq", sync="nidaq"), rig, reward_fault="write refused")
    roles = _roles(units)
    assert roles["reward"]["state"] == ds.FAULT
    assert roles["reward"]["evidence"] == "write refused"
    assert roles["reward"]["action"]
    assert roles["sync"]["state"] == ds.UNVERIFIED
    assert units[0]["state"] == ds.FAULT, "the unit shows its worst role"


def test_recording_verify_off_stays_not_checked_even_with_an_answer():
    rig = _rig(recording=NS(backend="spikeglx", verify="off"))
    answer = {"verified": True, "file_base": "run1", "queried": "12:00:01"}
    role = _roles(ds.device_status(_ids(recording="spikeglx"), rig, recording=answer))["recording"]
    assert (role["state"], role["word"]) == (ds.UNVERIFIED, "Not checked")


def test_recording_states_follow_the_recorders_cached_answer():
    rig = _rig(recording=NS(backend="spikeglx", verify="warn"))
    ids = _ids(recording="spikeglx", spikes="spikeglx")
    waiting = _roles(ds.device_status(ids, rig))["recording"]
    assert (waiting["state"], waiting["word"]) == (ds.UNVERIFIED, "Waiting")
    saving = _roles(
        ds.device_status(
            ids, rig, recording={"verified": True, "file_base": "run1", "queried": "t"}
        )
    )
    assert (saving["recording"]["state"], saving["recording"]["word"]) == (ds.LIVE, "Saving")
    assert "probes are not looked at" in saving["recording"]["evidence"]
    # The recorder saving says nothing of the probes.
    assert saving["spikes"]["state"] == ds.UNVERIFIED
    assert "Probe health is not known" in saving["spikes"]["evidence"]
    lost = _roles(
        ds.device_status(ids, rig, recording={"verified": False, "reason": "not recording"})
    )["recording"]
    assert (lost["state"], lost["evidence"]) == (ds.FAULT, "not recording")


def test_an_ended_session_keeps_faults_and_calls_the_rest_ended():
    rig = _rig(reward=NS(backend="nidaq", device="Dev1", channel="ao0"))
    ids = _ids(
        display="psychopy", eyetracker="eyelink", reward="nidaq", sync=("simulated", STAND_IN)
    )
    roles = _roles(ds.device_status(ids, rig, reward_fault="write refused", ended=True))
    assert roles["display"]["state"] == ds.ENDED
    assert roles["display"]["was"] == "Live"
    assert roles["eyetracker"]["evidence"].startswith("The session has ended. Last known:")
    assert roles["reward"]["state"] == ds.FAULT
    assert roles["sync"]["state"] == ds.SIMULATED


def test_every_state_a_role_reports_is_one_it_is_said_to_be_able_to_know():
    rig = _rig(
        reward=NS(backend="nidaq", device="Dev1", channel="ao0"),
        sync=NS(backend="nidaq", device="Dev1"),
        recording=NS(backend="spikeglx", verify="warn"),
    )
    real = _ids(
        display="psychopy", eyetracker="viewpixx", reward="nidaq", sync="nidaq",
        recording="spikeglx", spikes="spikeglx",
    )  # fmt: skip
    stand_ins = {k: DeviceIdentity(k, v.backend, STAND_IN) for k, v in real.items()}
    cases = [
        ds.device_status(real, rig),
        ds.device_status(real, rig, recording={"verified": True}),
        ds.device_status(real, rig, recording={"verified": False}, reward_fault="x"),
        ds.device_status(real, rig, ended=True),
        ds.device_status(stand_ins, rig),
    ]
    for units in cases:
        for role in _roles(units).values():
            assert role["state"] in ds.KNOWABLE[role["role"]], role


def test_the_summary_reads_no_device_and_is_plain_data():
    """Only names and cached answers go in: nothing here can touch hardware."""
    import json

    units = ds.device_status(_ids(display="psychopy", eyetracker="eyelink"), _rig())
    assert json.loads(json.dumps(units)) == units


def test_a_built_session_publishes_its_devices_as_the_builder_identified_them(tmp_path):
    """The runner is handed the builder's identities: a simulated rig's
    devices reach the monitor as stand-ins, and an ended session says ended
    for nothing that was only ever simulated."""
    from tests.unit.test_builder import build

    from alhazen.core.events import EventSchema

    runner = build(tmp_path, EventSchema(("FIX_ON",)))
    running = runner._device_summary("running")
    assert running, "a built session has a device summary"
    assert running[0]["id"] == "display"
    assert {unit["state"] for unit in running} == {ds.SIMULATED}
    assert runner._device_summary("complete") == running


def test_a_runner_given_no_identities_publishes_no_device_summary():
    """An older caller that builds a runner itself: the key is left out,
    and the page hides the view."""
    import inspect

    from alhazen.live_monitor.runtime import live_monitor_state

    assert inspect.signature(live_monitor_state).parameters["devices"].default is None


def test_the_live_session_report_carries_the_summary_and_none_from_an_older_session():
    from alhazen.cli.workspace_live import summarize

    units = ds.device_status(_ids(display="psychopy"), _rig())
    assert summarize({"status": "running", "devices": units})["devices"] == units
    assert summarize({"status": "running"})["devices"] is None
    assert summarize({"status": "running", "devices": "nonsense"})["devices"] is None


def test_the_monitor_page_carries_the_view_and_the_dashboard_serves_the_same_files():
    from alhazen.cli import dashboard
    from alhazen.live_monitor import runtime

    page = runtime.page_html('{"status": "complete"}')
    assert "const DeviceView" in page
    assert ".dv-unit" in page
    for path in ("/device_view.js", "/device_view.css"):
        name, _kind = dashboard.PAGE_ASSETS[path]
        served = (dashboard.ASSETS / name).read_text(encoding="utf-8")
        assert served.splitlines()[1] in page
