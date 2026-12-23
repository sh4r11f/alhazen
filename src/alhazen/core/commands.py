"""Experimenter runtime commands.

The engine polls a `CommandSource` once per frame and acts on session-control
commands; everything else about *how* keys map to commands lives behind the
protocol, so a scripted source (tests), a null source (unattended simulated
runs), and the real keyboard are interchangeable. The default key map is the
one both source repos trained their experimenters on.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Protocol

from alhazen.config.command_keys import DEFAULT_KEYMAP as DEFAULT_KEYMAP
from alhazen.config.command_keys import KEY_ALIASES, MODIFIERS
from alhazen.config.command_keys import Command as Command

# A key getter is handed the filter it should apply — a list of key names, or
# None for "every key". See KeyboardCommands._get_keys for why the caller and
# not the getter decides that.
KeyGetter = Callable[[list[str] | None], list[tuple[str, dict[str, bool]]]]


def key_binding(key: str, modifiers: dict[str, bool]) -> str:
    """A press as a binding is written: "ctrl+alt+shift+key", with every held
    ctrl, alt and shift. Caps lock and num lock are states, not chords, and
    are never part of a name."""
    key = key.lower()
    held = [mod for mod in MODIFIERS if modifiers.get(mod)]
    if modifiers.get("option") and "alt" not in held:
        held.insert(int("ctrl" in held), "alt")
    held += [mod for mod in ("windows", "command") if modifiers.get(mod)]
    return "+".join([*held, key])


def _normal(binding: str) -> str:
    modifiers, separator, key = binding.rpartition("+")
    return modifiers + separator + KEY_ALIASES.get(key, key)


def chord_name(key: str, modifiers: dict[str, bool], bindings: Iterable[str]) -> str:
    """The binding a press is read as, among ``bindings``.

    An exact binding wins. Otherwise the held modifiers that no binding of
    that key uses are ignored, and the rest is the name: with "p" and
    "ctrl+c" bound, shift+p is "p" and ctrl+shift+c is "ctrl+c". A chord
    left with a modifier that some binding of the key does use, and that
    matches none, keeps its modifiers, so it is no binding and no plain key
    (ctrl+alt+p when only ctrl+alt+shift+p is bound). A key with no binding
    at all is its plain name.
    """
    base = KEY_ALIASES.get(key.lower(), key.lower())
    exact = key_binding(base, modifiers)
    names = {_normal(name) for name in bindings}
    if exact in names:
        return exact
    used = {
        modifier
        for name in names
        if name.split("+")[-1] == base
        for modifier in name.split("+")[:-1]
    }
    kept = [modifier for modifier in exact.split("+")[:-1] if modifier in used]
    return "+".join([*kept, base])


def paused_only_refusal(label: str) -> str:
    """Why an eye-tracker procedure (calibrate, validate, drift correct) is
    refused while a trial runs: the one sentence the live monitor's page and
    the session's log both show, for a button or the rig's key."""
    return f"{label} works only while the task is paused; pause it first"


class CommandSource(Protocol):
    def poll(self) -> list[Command]:
        """Commands issued since the last poll, oldest first."""
        ...

    def poll_raw_keys(self) -> list[str]:
        """Raw key names since the last poll — for modal prompts (the pause
        menu) that read keys outside the command map."""
        ...


class NullCommands:
    """No experimenter present (unattended simulated sessions, CI)."""

    def reserved_keys(self) -> dict[str, Command]:
        return {}

    @property
    def keymap(self) -> dict[str, Command]:
        return {}

    def poll(self) -> list[Command]:
        return []

    def poll_raw_keys(self) -> list[str]:
        return []


class KeyboardCommands:
    """Real keyboard via a pluggable key getter. The production default reads
    PsychoPy's event queue (lazy import); tests inject a scripted getter.
    Keys arrive as (name, modifiers) pairs; 'c' with ctrl held maps to QUIT
    per the default map's 'ctrl+c'.

    The getter takes the key filter as its argument rather than deciding it,
    because the two polls want different filters and only the caller knows
    which is which — see ``_get_keys``.
    """

    def __init__(
        self,
        keymap: dict[str, Command] | None = None,
        key_getter: KeyGetter | None = None,
    ) -> None:
        self._keymap = dict(DEFAULT_KEYMAP if keymap is None else keymap)
        self._normal_keymap = {_normal(name): cmd for name, cmd in self._keymap.items()}
        self._key_getter = key_getter
        self._unmatched: list[str] = []
        self._deferred: list[Command] = []
        self._bases = self._base_keys()
        self._poll_keys: list[str] | None = self._bases

    def share_response_keys(self, names: tuple[str, ...] | None) -> None:
        """Read commands and event-backed responses together, in arrival order."""
        self._poll_keys = None if names is None else sorted({*self._bases, *names})

    @property
    def keymap(self) -> dict[str, Command]:
        return dict(self._keymap)

    def _base_keys(self) -> list[str]:
        """The map's keys, with modifier combinations reduced to the key that
        actually arrives from the keyboard ("ctrl+c" -> "c"); poll()
        re-applies the modifier."""
        bases = {name.split("+")[-1] for name in self._keymap}
        bases.update(alias for alias, key in KEY_ALIASES.items() if key in bases)
        return sorted(bases)

    def reserved_keys(self) -> dict[str, Command]:
        """Bare response keys the task cannot use without running a command."""
        reserved = {name: command for name, command in self._keymap.items() if "+" not in name}
        reserved.update(
            (alias, reserved[key]) for alias, key in KEY_ALIASES.items() if key in reserved
        )
        return reserved

    def _get_keys(self, names: list[str] | None) -> list[tuple[str, dict[str, bool]]]:
        """Read the queue, restricted to ``names`` (None means every key).

        Reading a key drains it. If the subject shares this queue, poll()
        reads both sets of keys in a single call and buffers responses.
        """
        if self._key_getter is not None:
            return self._key_getter(names)
        from psychopy import event

        if names is None:
            return event.getKeys(modifiers=True)
        return event.getKeys(keyList=names, modifiers=True)

    def poll(self) -> list[Command]:
        commands, self._deferred = self._deferred, []
        for key, modifiers in self._get_keys(self._poll_keys):
            cmd, is_plain = self._read(key, modifiers)
            if cmd is not None:
                commands.append(cmd)
            elif is_plain:
                self._unmatched.append(key)
        return commands

    def _read(self, key: str, modifiers: dict[str, bool]) -> tuple[Command | None, bool]:
        """One press during a trial: the command it runs, or whether it is a
        plain key the subject may have answered with (``chord_name``). A
        chord that is neither is dropped: it was aimed at a command and
        missed, and must not be scored as an answer.

        One case is decided here and not by that rule: a command is never
        reached by ignoring Ctrl. The rule alone would read ctrl+p as "p"
        when only "p" is bound and pause; it has always run nothing in a
        trial, and Ctrl held by mistake should not fire a command. The modal
        screens (``poll_raw_keys``) do read it as "p", as they always have.
        """
        name = chord_name(key, modifiers, self._normal_keymap)
        cmd = self._normal_keymap.get(name)
        if cmd is not None and modifiers.get("ctrl") and "ctrl" not in name.split("+"):
            return None, False
        return cmd, cmd is None and "+" not in name

    def take_unmatched_keys(self) -> list[str]:
        keys, self._unmatched = self._unmatched, []
        return keys

    def read_response_keys(self, names: list[str] | None) -> list[str]:
        """Read remaining window keys, catching commands received after poll()."""
        keys = self.take_unmatched_keys()
        for key, modifiers in self._get_keys(names):
            cmd, is_plain = self._read(key, modifiers)
            if cmd is not None:
                self._deferred.append(cmd)
            elif is_plain:
                keys.append(key)
        return keys if names is None else [key for key in keys if key in names]

    def poll_raw_keys(self) -> list[str]:
        self._unmatched.clear()
        self._deferred.clear()
        return [
            chord_name(key, modifiers, self._normal_keymap)
            for key, modifiers in self._get_keys(None)
        ]


# Where a poll's commands came from (``MergedCommands.last_source``). A
# source that says nothing is the keyboard: every other one is local.
LOCAL_SOURCE = "keyboard"
REMOTE_SOURCE = "live_monitor"


class MergedCommands:
    """The keyboard and a second, remote source of commands, as one source.

    The live monitor's buttons reach a running trial through here: the engine
    polls this exactly as it polls the keyboard, so a Pause clicked in the
    browser and P pressed at the rig end the trial through the same branch of
    ``TrialEngine._handle_commands`` and are recorded the same way.

    ``remote`` hands over at most one command per call, or None. It is asked
    only on a frame on which ``local`` produced nothing. The engine acts on
    the first trial-ending command of a poll and drops the rest, so a remote
    command that shared a poll with a key could be dropped after the remote
    side had already said it was taken; asked alone, it never shares one, and
    a command left waiting is taken on the next frame. The keyboard comes
    first because it is the control surface at the rig.

    ``poll_raw_keys`` is the keyboard's alone: the pause menu reads the
    browser's choices through its own path (session/pause_control.py).
    """

    def __init__(self, local: CommandSource, remote: Callable[[], Command | None]) -> None:
        self._local = local
        self._remote = remote
        # Where the last poll's commands came from: LOCAL_SOURCE (the
        # keyboard) or REMOTE_SOURCE. The engine reads it to tell whoever
        # records commands which were keys at the rig.
        self.last_source = LOCAL_SOURCE

    def poll(self) -> list[Command]:
        commands = self._local.poll()
        if commands:
            self.last_source = LOCAL_SOURCE
            return commands
        remote = self._remote()
        if remote is None:
            return []
        self.last_source = REMOTE_SOURCE
        return [remote]

    def poll_raw_keys(self) -> list[str]:
        return self._local.poll_raw_keys()

    @property
    def keymap(self) -> dict[str, Command]:
        return dict(getattr(self._local, "keymap", {}))

    def take_unmatched_keys(self) -> list[str]:
        take = getattr(self._local, "take_unmatched_keys", None)
        return list(take()) if take is not None else []

    def share_response_keys(self, names: tuple[str, ...] | None) -> None:
        share = getattr(self._local, "share_response_keys", None)
        if share is not None:
            share(names)

    def read_response_keys(self, names: list[str] | None) -> list[str]:
        reader = getattr(self._local, "read_response_keys", None)
        return list(reader(names)) if reader is not None else []

    def reserved_keys(self) -> dict[str, Command]:
        reserved = getattr(self._local, "reserved_keys", None)
        return dict(reserved()) if reserved is not None else {}


def refuse_command_keys(
    commands: object, phases: object, *, timestamped_keyboard: bool = False
) -> None:
    """ValueError if a phase binds a response key the command source reserves.

    A phase says which keys it reads through a ``response_keys`` attribute
    (``ResponseWindow``, ``AdjustmentLoop``). A command source says which it
    takes through ``reserved_keys()``; one without it reserves nothing. The
    command keys are read from every keyboard, so the check holds also when
    the subject answers on a device of their own.
    """
    reserved_keys = getattr(commands, "reserved_keys", None)
    reserved = reserved_keys() if reserved_keys is not None else {}
    # PTB reports only base names from a second OS queue, without modifiers.
    # It cannot reliably separate a chord from a plain press of the same key.
    modified_bases = {
        name.split("+")[-1]
        for name in getattr(commands, "keymap", {})
        if timestamped_keyboard and "+" in name
    }
    ptb_only = (
        modified_bases | {alias for alias, key in KEY_ALIASES.items() if key in modified_bases}
    ) - reserved.keys()
    if not reserved and not ptb_only:
        return
    for phase in phases:  # type: ignore[attr-defined]
        response_keys = set(getattr(phase, "response_keys", ()))
        clash = sorted(response_keys & reserved.keys())
        if clash:
            listed = ", ".join(f"{key!r} ({reserved[key].name})" for key in clash)
            raise ValueError(
                f"{type(phase).__name__} binds response key(s) that are experimenter command "
                f"keys: {listed}. A press would run the command and never reach the task. "
                f"Bind other keys for the response, or give the session a command keymap "
                f"without them."
            )
        if ptb_clash := sorted(response_keys & ptb_only):
            raise ValueError(
                f"{type(phase).__name__} binds response key(s) {', '.join(ptb_clash)} also "
                "used in experimenter shortcuts. The PTB keyboard can't distinguish modifier "
                "bindings; choose other command keys or use devices.response.backend: event."
            )
