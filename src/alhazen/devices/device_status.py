"""What a session can say about each device it uses, for the operator's view.

One small summary of the devices a session actually runs with, built from
what the session already holds: which device is real and which a stand-in
(devices/stand_ins.py), the rig config, the recorder's last stored answer
(devices/recording.py) and the reward queue's fault latch. Nothing here asks
a device anything: no probe, no open, no write. It is read between trials
and travels in the live monitor's state, outside the frame loop.

The states, and what each one is allowed to mean:

``live``
    The session holds evidence from this run that the device is working: it
    is drawing on the display, reading the tracker's samples, or the recorder
    answered that it is saving this run.
``unverified``
    The device is configured and the session commands it, but nothing reads
    back what it did. A reward line and an event line are always this: a
    pulse written is not juice seen to flow, nor a pulse seen on the line.
``simulated``
    A stand-in runs in the device's place. Never shown as connected.
``fault``
    The session knows of a failure: a latched reward fault, a recorder that
    answered it is not saving.
``unused``
    The rig configures the device and this session does not drive it.
``ended``
    The session is over: what was live or unverified is the last known, not
    the present.

What can be known, device by device (``KNOWABLE``), is part of the answer so
the page can say it and so the list is tested rather than remembered.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from alhazen.devices.stand_ins import ABSENT, STAND_IN, UNUSED, DeviceIdentity

LIVE = "live"
UNVERIFIED = "unverified"
SIMULATED = "simulated"
FAULT = "fault"
NOT_USED = "unused"
ENDED = "ended"

# The order the devices are always listed in.
ORDER = ("display", "eyetracker", "reward", "sync", "recording", "spikes")

# The states each device can truthfully be shown in.
KNOWABLE: dict[str, tuple[str, ...]] = {
    "display": (LIVE, SIMULATED, ENDED),
    "eyetracker": (LIVE, SIMULATED, ENDED),
    "reward": (UNVERIFIED, SIMULATED, FAULT, NOT_USED, ENDED),
    "sync": (UNVERIFIED, SIMULATED, ENDED),
    "recording": (LIVE, UNVERIFIED, SIMULATED, FAULT, ENDED),
    "spikes": (UNVERIFIED, SIMULATED, ENDED),
}

_ROLE_LABELS = {
    "display": "Display",
    "eyetracker": "Eye tracker",
    "reward": "Reward",
    "sync": "Event lines",
    "recording": "Recording",
    "spikes": "Spikes",
}

# The hardware a backend names: the picture drawn for it and its name.
_HARDWARE: dict[tuple[str, str], tuple[str, str]] = {
    ("display", "psychopy"): ("display", "Display"),
    ("eyetracker", "eyelink"): ("eyelink", "EyeLink"),
    ("eyetracker", "viewpixx"): ("trackpixx", "TRACKPixx3"),
    ("reward", "nidaq"): ("nidaq", "NI-DAQ"),
    ("sync", "nidaq"): ("nidaq", "NI-DAQ"),
    ("reward", "datapixx"): ("datapixx", "DATAPixx3"),
    ("sync", "datapixx"): ("datapixx", "DATAPixx3"),
    ("recording", "spikeglx"): ("spikeglx", "SpikeGLX"),
    ("spikes", "spikeglx"): ("probe", "Neuropixels"),
    ("spikes", "sorted_stream"): ("probe", "Sorted spike stream"),
}
# One box can carry both of these: they are then one unit with two roles.
_SHARED = frozenset({"nidaq", "datapixx"})

_WORDS = {
    LIVE: "Live",
    UNVERIFIED: "Not verified",
    SIMULATED: "Simulated",
    FAULT: "Fault",
    NOT_USED: "Not used",
    ENDED: "Ended",
}
# The worst state of a unit's roles is the unit's.
_RANK = (FAULT, UNVERIFIED, LIVE, SIMULATED, NOT_USED, ENDED)


def _config(rig: Any, device: str) -> Any:
    if device == "display":
        return getattr(rig, "display", None)
    return getattr(getattr(rig, "devices", None), device, None)


def _reading(rig: Any, device: str) -> str:
    cfg = _config(rig, device)
    if device == "display":
        monitor = getattr(rig, "monitor", None)
        parts = []
        if monitor is not None:
            width, height = getattr(monitor, "width_px", None), getattr(monitor, "height_px", None)
            if width and height:
                parts.append(f"{width} × {height} px")
            rate = getattr(monitor, "refresh_rate_hz", None)
            if rate:
                parts.append(f"{rate:g} Hz")
        return " · ".join(parts)
    if cfg is None:
        return ""
    wanted = {
        "eyetracker": ("calibration_type",),
        "reward": ("device", "channel"),
        "sync": ("device",),
        "recording": (),
        "spikes": (),
    }[device]
    return " · ".join(str(v) for v in (getattr(cfg, name, None) for name in wanted) if v)


def _role(
    device: str,
    identity: DeviceIdentity,
    rig: Any,
    *,
    recording: Mapping[str, Any] | None,
    reward_fault: str | None,
) -> dict[str, Any]:
    """One role's state, with the evidence for it in words."""
    row: dict[str, Any] = {
        "role": device,
        "label": _ROLE_LABELS[device],
        "backend": identity.backend,
        "reading": _reading(rig, device),
        "knowable": list(KNOWABLE[device]),
    }

    def say(state: str, evidence: str, *, word: str | None = None, action: str = "") -> dict:
        row.update(state=state, word=word or _WORDS[state], evidence=evidence)
        if action:
            row["action"] = action
        return row

    if identity.role == UNUSED:
        return say(NOT_USED, "The rig config has it; this session does not drive it.")
    if identity.role == STAND_IN:
        return say(SIMULATED, "A stand-in runs in its place. No hardware is connected for it.")
    if device == "display":
        return say(LIVE, "The session opened this window and draws every frame on it.")
    if device == "eyetracker":
        return say(LIVE, "The session opened the tracker's link and reads its samples.")
    if device == "reward":
        if reward_fault:
            return say(
                FAULT,
                reward_fault,
                action="Every further reward is refused until the fault is reset.",
            )
        return say(
            UNVERIFIED,
            "Pulses are written to the line. Nothing reads back whether juice flowed.",
            word="Commanded",
        )
    if device == "sync":
        return say(
            UNVERIFIED,
            "Event pulses are written to the lines. Nothing reads the lines back.",
            word="Commanded",
        )
    if device == "recording":
        verify = getattr(_config(rig, device), "verify", "off")
        if verify == "off":
            return say(
                UNVERIFIED,
                "recording.verify is off in the rig config: the recorder is not asked.",
                word="Not checked",
            )
        if not recording:
            return say(UNVERIFIED, "The recorder has not answered yet.", word="Waiting")
        row["queried"] = str(recording.get("queried") or "")
        if recording.get("verified"):
            base = recording.get("file_base")
            return say(
                LIVE,
                "The recorder answered that it is saving"
                + (f" {base}" if base else " this run")
                + ". Its own answer; the probes are not looked at.",
                word="Saving",
            )
        return say(
            FAULT,
            str(recording.get("reason") or recording.get("state") or "Not verified"),
            word="Not saving",
            action="Check the recorder before trusting this run's recording.",
        )
    return say(
        UNVERIFIED,
        "The session reads the spike stream. Probe health is not known from here.",
        word="Stream open",
    )


def device_status(
    identities: Mapping[str, DeviceIdentity],
    rig: Any,
    *,
    recording: Mapping[str, Any] | None = None,
    reward_fault: str | None = None,
    ended: bool = False,
) -> list[dict[str, Any]]:
    """The session's devices as units of hardware, in a fixed order.

    One unit per piece of hardware the session uses, each with the roles it
    plays: an NI-DAQ that pays the reward and carries the event lines is one
    unit with two roles, each with its own state. A device the rig does not
    have is left out; one it has is never left out, whatever its state.
    """
    units: list[dict[str, Any]] = []
    by_kind: dict[str, dict[str, Any]] = {}
    for device in ORDER:
        identity = identities.get(device)
        if identity is None or identity.role == ABSENT or identity.backend is None:
            continue
        role = _role(device, identity, rig, recording=recording, reward_fault=reward_fault)
        if ended and role["state"] in (LIVE, UNVERIFIED):
            role.update(
                state=ENDED,
                was=role["word"],
                word=_WORDS[ENDED],
                evidence="The session has ended. Last known: " + role["evidence"],
            )
        kind, name = _HARDWARE.get(
            (device, identity.backend),
            ("stand-in" if identity.role == STAND_IN else device, _ROLE_LABELS[device]),
        )
        if identity.role == STAND_IN:
            kind = {"display": "display", "eyetracker": "eyetracker"}.get(device, device)
            name = _ROLE_LABELS[device]
        unit = by_kind.get(kind) if kind in _SHARED else None
        if unit is None:
            unit = {"id": device, "kind": kind, "name": name, "roles": []}
            units.append(unit)
            if kind in _SHARED:
                by_kind[kind] = unit
        unit["roles"].append(role)
    for unit in units:
        states = [role["state"] for role in unit["roles"]]
        unit["state"] = min(states, key=_RANK.index)
        lead = next(role for role in unit["roles"] if role["state"] == unit["state"])
        unit["word"] = lead["word"]
    return units
