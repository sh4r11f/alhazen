"""Which of a session's devices are real, and which are stand-ins.

A stand-in is a fake implementation of a device: it produces or accepts what
the real one would, and measures or drives nothing. A session that records
real data on one files synthetic observations where the analysis looks for
measured ones, so a mode that drives a real subject refuses every stand-in it
was not explicitly asked for (`stand_in_refusal`), and every session records
what each of its devices was (`device_identities`, session.json's
``devices``; docs/rigs.md §5).

One function decides it, from the rig as it will be built and, once the
builder has them, from the devices it actually constructed — so the gate
before a session and the session's own record cannot answer differently.

What counts:

- A device the rig does not configure, or configures as ``none`` (sync), is
  **absent**: nothing stands in for it, and a rig with no reward line or no
  recorder is still a real rig.
- A device the rig configures with a fake backend (`STAND_IN_BACKENDS`) is a
  **stand-in**. So is a device the builder constructed whose class says so
  (``is_stand_in = True``; a display whose ``kind`` is ``"simulated"``),
  whatever the rig file named.
- A device handed to ``build_session`` as an object, in the rig's place, is a
  **stand-in** unless its class says ``is_stand_in = False``: an object the
  rig file does not describe is a scripted replay or an autopilot far more
  often than hardware, and the safe reading of "unknown" is "not measured".
- Everything else is **real**.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any

from alhazen.config.models import RigConfig

REAL = "real"
STAND_IN = "stand-in"
ABSENT = "absent"
# Configured in the rig, but never opened by this session (the reward line of
# a human session; task/subject_kind.py).
UNUSED = "unused"

# The devices a session records, in the order they are listed. The first six
# are what a rig file configures (``display`` and the keys of ``devices``);
# ``response`` is the subject's keyboard, which the builder makes itself and
# a caller can replace with an object.
RIG_DEVICES = ("display", "eyetracker", "reward", "sync", "recording", "spikes")
DEVICES = (*RIG_DEVICES, "response")

# The rig-file backends that are fake implementations, per device. Every
# other value a rig file can name drives hardware (or, for spikes'
# ``sorted_stream``, reads what a real sorter publishes).
STAND_IN_BACKENDS: dict[str, frozenset[str]] = {
    "display": frozenset({"simulated"}),
    "eyetracker": frozenset({"mouse_sim", "scripted"}),
    "reward": frozenset({"simulated"}),
    "sync": frozenset({"simulated"}),
    "recording": frozenset({"simulated"}),
    "spikes": frozenset({"simulated"}),
}

# The rig-file backends that say "this rig has none", per device: the same as
# leaving the device out, and never a stand-in.
ABSENT_BACKENDS: dict[str, frozenset[str]] = {"sync": frozenset({"none"})}

# The modes that drive a real subject on the rig as written (run and
# training; alhazen.modes.Mode.drives_subject, which a test holds this to).
# Spelled here because the builder, which makes the second check, sits below
# alhazen.modes and is handed the mode as its recorded name.
REAL_SUBJECT_MODES = frozenset({"run", "training"})

# What session.json's ``simulated.devices`` calls each device: the names
# ``--simulate`` takes (alhazen.modes.simulation.SIMULATABLE), with the
# display and the response device beside them.
_SIMULATED_NAMES = {"eyetracker": "tracker"}
_SIMULATED_ORDER = ("display", "tracker", "reward", "sync", "recording", "spikes", "response")


@dataclass(frozen=True)
class DeviceIdentity:
    """What one device of a session was."""

    device: str
    # The rig file's backend name; the class name of an object handed in;
    # None for a device that is absent.
    backend: str | None
    role: str
    # "rig" for a device the rig file configures, "builder" for one the
    # builder makes itself (the subject's keyboard), "handed in" for an
    # object passed to build_session in the rig's place; None when absent.
    source: str | None = None
    # The class of the constructed device, once there is one.
    implementation: str | None = None

    @property
    def stand_in(self) -> bool:
        return self.role == STAND_IN

    def record(self) -> dict[str, Any]:
        """The entry session.json keeps for this device."""
        return {
            "backend": self.backend,
            "role": self.role,
            "source": self.source,
            "implementation": self.implementation,
        }


def _configured(rig: RigConfig, device: str) -> Any:
    if device == "display":
        return rig.display
    return getattr(rig.devices, device, None)


def _declares_stand_in(device: str, obj: object) -> bool | None:
    """What a constructed device says of itself: True, False, or None when
    it says nothing."""
    if device == "display" and getattr(obj, "kind", None) == "simulated":
        return True
    declared = getattr(obj, "is_stand_in", None)
    return declared if isinstance(declared, bool) else None


def device_identities(
    rig: RigConfig,
    *,
    handed_in: Mapping[str, object | None] | None = None,
    built: Mapping[str, object | None] | None = None,
    unused: Collection[str] = (),
    substituted: Collection[str] = (),
) -> dict[str, DeviceIdentity]:
    """What each device of a session on ``rig`` is: real, a stand-in, absent
    or unused (the module docstring says which values count).

    ``rig`` is the rig as the session will be built from it — after the
    mode's own substitutions (alhazen.modes.session.rig_for_mode) — so with
    nothing else this answers from the rig file alone, which is all there is
    before anything is constructed. ``handed_in`` are the objects passed to
    ``build_session`` in the rig's place (None entries are ignored); they are
    known before anything is constructed too. ``built`` are the devices the
    builder ended up with, by name (None for one it did not construct), for
    the second check: a constructed device that says it is a stand-in is one,
    whatever the rig file named. ``unused`` names devices this session never
    opens although the rig configures them. ``substituted`` names devices
    whose stand-in the launch put there (``--simulate``, simulate mode,
    ``--headless``) and not the rig file: their ``source`` is ``"launch"``.

    ``response`` appears only when it was handed in or ``built`` names it:
    the rig file does not configure it.
    """
    handed = {name: obj for name, obj in (handed_in or {}).items() if obj is not None}
    identities: dict[str, DeviceIdentity] = {}
    for device in DEVICES:
        obj = built.get(device) if built is not None else None
        implementation = type(obj).__name__ if obj is not None else None
        if device in handed:
            given = handed[device]
            role = REAL if _declares_stand_in(device, given) is False else STAND_IN
            identities[device] = DeviceIdentity(
                device, type(given).__name__, role, "handed in", type(given).__name__
            )
            continue
        if device == "response":
            if built is None:
                continue
            if obj is None:
                identities[device] = DeviceIdentity(device, None, ABSENT)
            else:
                role = STAND_IN if _declares_stand_in(device, obj) else REAL
                identities[device] = DeviceIdentity(
                    device, implementation, role, "builder", implementation
                )
            continue
        cfg = _configured(rig, device)
        if cfg is None:
            identities[device] = DeviceIdentity(device, None, ABSENT)
            continue
        backend = str(cfg.backend)
        if backend in ABSENT_BACKENDS.get(device, ()):
            identities[device] = DeviceIdentity(device, backend, ABSENT, "rig", implementation)
        elif device in unused:
            identities[device] = DeviceIdentity(device, backend, UNUSED, "rig", implementation)
        else:
            fake = backend in STAND_IN_BACKENDS[device] or (
                obj is not None and _declares_stand_in(device, obj) is True
            )
            source = "launch" if fake and device in substituted else "rig"
            identities[device] = DeviceIdentity(
                device, backend, STAND_IN if fake else REAL, source, implementation
            )
    return identities


def stand_ins(identities: Mapping[str, DeviceIdentity]) -> list[DeviceIdentity]:
    """The stand-ins among ``identities``, in `DEVICES` order."""
    return [
        identities[name] for name in DEVICES if name in identities and identities[name].stand_in
    ]


def devices_record(identities: Mapping[str, DeviceIdentity]) -> dict[str, dict[str, Any]]:
    """session.json's ``devices``: one entry per device, in `DEVICES` order."""
    return {name: identities[name].record() for name in DEVICES if name in identities}


def simulated_record(
    identities: Mapping[str, DeviceIdentity], chosen: Mapping[str, Any] | None = None
) -> dict[str, Any] | None:
    """session.json's ``simulated``: what the launch chose to stand in for
    (``chosen``, {devices, gaze}) together with every device that was in fact
    a stand-in, or None when neither names anything.

    ``gaze`` is the launch's choice when it made one; otherwise ``"mouse"``
    when the tracker is the mouse stand-in, and None.
    """
    names = set((chosen or {}).get("devices") or ())
    found = stand_ins(identities)
    names.update(_SIMULATED_NAMES.get(one.device, one.device) for one in found)
    if not names:
        return None
    gaze = (chosen or {}).get("gaze")
    tracker = identities.get("eyetracker")
    by_mouse = tracker is not None and (
        tracker.backend == "mouse_sim" or tracker.implementation == "MouseSimTracker"
    )
    if gaze is None and tracker is not None and tracker.stand_in and by_mouse:
        gaze = "mouse"
    ordered = [name for name in _SIMULATED_ORDER if name in names]
    ordered += sorted(names - set(_SIMULATED_ORDER))
    return {"devices": ordered, "gaze": gaze}


def _where(identity: DeviceIdentity) -> str:
    if identity.source == "handed in":
        return f"{identity.device} (a {identity.backend} object handed to build_session)"
    key = (
        "display.backend" if identity.device == "display" else f"devices.{identity.device}.backend"
    )
    if identity.backend in STAND_IN_BACKENDS.get(identity.device, ()):
        return f"{identity.device} ({key}: {identity.backend})"
    return (
        f"{identity.device} ({key}: {identity.backend}, built as the stand-in "
        f"{identity.implementation})"
    )


def stand_in_refusal(
    mode: str | None,
    identities: Mapping[str, DeviceIdentity],
    *,
    rig_file: str | None = None,
    chosen: bool = False,
) -> str | None:
    """Why this session cannot start on these devices, or None when it can.

    A mode that drives a real subject (`REAL_SUBJECT_MODES`) refuses every
    stand-in the launch did not choose: the rig file naming a fake backend is
    not a decision to rehearse, and a session on one would be filed as
    measured. ``chosen`` is whether the launch simulates anything on purpose
    (``--simulate``), which makes it a rehearsal — filed apart, with what was
    simulated recorded — and so is never refused here.

    One function, called by everything that can start such a session — the
    command line as soon as the rig is read, ``build_mode_session``, and
    ``build_session`` both before the run folder exists and again on the
    devices it constructed — so the rule and its words live in one place.
    ``rig_file`` names the rig in the message; None for a rig built in code.
    """
    if mode not in REAL_SUBJECT_MODES or chosen:
        return None
    found = stand_ins(identities)
    if not found:
        return None
    what = "records real data" if mode == "run" else "drives a real subject"
    which = "; ".join(_where(identity) for identity in found)
    rig = f"the rig file {rig_file}" if rig_file is not None else "this rig (built in code)"
    if len(found) > 1:
        these, them, each = "these devices are stand-ins", "them", "each device"
    else:
        these, them, each = "this device is a stand-in", "it", "the device"
    # Test mode is a person at a window; with the display a stand-in there is
    # none, so the rehearsal named is the one that needs nobody.
    windowless = any(identity.device == "display" for identity in found)
    rehearse = "--mode simulate --headless" if windowless else "--mode test"
    return (
        f"{mode} mode {what}, and {these} in {rig}: {which}. A session on a stand-in "
        f"would be filed as measured data. Nothing was started and nothing was written.\n"
        f"  To rehearse on {them}, use {rehearse}, or add --simulate (naming what to stand "
        f"in for) to keep this mode: the data then goes to the rehearsal root and "
        f"session.json records what was simulated. Code that calls build_session itself "
        f"passes rehearsal=True for the same.\n"
        f"  To record real data, fix the rig: name the real backend for {each}, or remove a "
        f"device this rig does not have (docs/rigs.md §5)."
    )
