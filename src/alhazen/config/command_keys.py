"""The experimenter's commands and the keys that run them.

The commands a session understands, the default key map, and the check a
rig's own map (``command_keys``) must pass when the rig file is loaded: every
command bound or switched off by name, no key shared by two commands, and
quitting always possible. ``core.commands`` reads the keyboard with the map
this module produces.
"""

from __future__ import annotations

import re
from enum import Enum, auto


class Command(Enum):
    SKIP_TRIAL = auto()  # abort this trial, keep the session going
    PAUSE = auto()  # end the trial as PAUSED; runner opens the pause menu
    # Recalibrate the eye tracker. Only while paused (the pause menu's C row):
    # in a trial the engine refuses it with ``paused_only_refusal`` and the
    # trial goes on, the same rule the live monitor's Calibrate button has.
    CALIBRATE = auto()
    QUIT = auto()  # end the whole session (data collected so far is saved)
    MANUAL_REWARD = auto()  # deliver a reward now; does not end the trial
    # Training controls. None of these ends the trial: the runner applies
    # them between trials, because a stage change mid-trial would record one
    # row at a difficulty that was only true for part of it.
    PROMOTE_STAGE = auto()
    DEMOTE_STAGE = auto()
    HOLD_STAGE = auto()  # toggle: suspend automatic transitions


DEFAULT_KEYMAP: dict[str, Command] = {
    "escape": Command.SKIP_TRIAL,
    "p": Command.PAUSE,
    "c": Command.CALIBRATE,
    "ctrl+c": Command.QUIT,
    "r": Command.MANUAL_REWARD,
    # Bracket keys for the stage the subject is on: right for forward, left
    # for back, and 'h' to hold where it is. PsychoPy/pyglet reports these two
    # by name, never as the literal character, so the names are what a real
    # rig binds; the literals stay for scripted callers that spell them out.
    "bracketright": Command.PROMOTE_STAGE,
    "bracketleft": Command.DEMOTE_STAGE,
    "]": Command.PROMOTE_STAGE,
    "[": Command.DEMOTE_STAGE,
    "h": Command.HOLD_STAGE,
}

# A bare key in the map is reserved: the command poll takes it off the
# keyboard during a trial, so a subject's response bound to it would never
# arrive, or would arrive as the command, and the engine refuses a phase that
# binds one (``core.commands.refuse_command_keys``). A binding with a
# modifier reserves nothing: the plain key still reaches the subject.
MODIFIERS = ("ctrl", "alt", "shift")
KEY_ALIASES = {
    "enter": "return",
    "[": "bracketleft",
    "]": "bracketright",
    "-": "minus",
    "=": "equal",
    ",": "comma",
    ".": "period",
    "/": "slash",
    "\\": "backslash",
    ";": "semicolon",
    "'": "apostrophe",
    "`": "grave",
}
_NAMED_KEYS = frozenset(
    [
        "escape",
        "space",
        "return",
        "tab",
        "backspace",
        "delete",
        "insert",
        "home",
        "end",
        "pageup",
        "pagedown",
        "up",
        "down",
        "left",
        "right",
        "pause",
        "print",
        "menu",
        "num_enter",
        "num_add",
        "num_subtract",
        "num_multiply",
        "num_divide",
        "num_decimal",
        "num_equal",
        "minus",
        "equal",
        "comma",
        "period",
        "slash",
        "backslash",
        "semicolon",
        "apostrophe",
        "grave",
        "bracketleft",
        "bracketright",
    ]
)
_NUMBERED_KEY = re.compile(r"[a-z0-9]|f(?:[1-9]|1[0-9]|2[0-4])|num_[0-9]")

CommandBindings = dict[str, str | list[str] | None]


def normalize_binding(binding: str) -> str:
    *modifiers, key = (part.strip().lower() for part in binding.split("+"))
    key = KEY_ALIASES.get(key, key)
    if (
        len(modifiers) != len(set(modifiers))
        or any(modifier not in MODIFIERS for modifier in modifiers)
        or (key not in _NAMED_KEYS and _NUMBERED_KEY.fullmatch(key) is None)
    ):
        raise ValueError(f"invalid key binding {binding!r}; use a key name or ctrl/alt/shift+key")
    return "+".join([*(mod for mod in MODIFIERS if mod in modifiers), key])


def compile_keymap(bindings: CommandBindings) -> dict[str, Command]:
    by_name = {command.name.lower(): command for command in Command}
    unknown = sorted(bindings.keys() - by_name.keys())
    if unknown:
        raise ValueError(f"unknown command name(s): {', '.join(unknown)}")
    missing = sorted(by_name.keys() - bindings.keys())
    if missing:
        raise ValueError(f"give each command a binding or null; missing: {', '.join(missing)}")
    keymap: dict[str, Command] = {}
    for name, raw in bindings.items():
        if raw is None:
            if name == "quit":
                raise ValueError("quit must have at least one key binding; it cannot be disabled")
            continue
        keys = [raw] if isinstance(raw, str) else raw
        if not keys:
            raise ValueError(
                f"{name} needs a key binding; use null to disable a command other than quit"
            )
        for binding in keys:
            try:
                key = normalize_binding(binding)
            except ValueError as error:
                raise ValueError(f"{name}: {error}") from error
            previous = keymap.get(key)
            if previous is not None and previous is not by_name[name]:
                raise ValueError(f"{key!r} is bound to both {previous.name.lower()} and {name}")
            keymap[key] = by_name[name]
    return keymap
