from __future__ import annotations

import re
from enum import Enum, auto


class Command(Enum):
    SKIP_TRIAL = auto()
    PAUSE = auto()
    CALIBRATE = auto()
    QUIT = auto()
    MANUAL_REWARD = auto()
    PROMOTE_STAGE = auto()
    DEMOTE_STAGE = auto()
    HOLD_STAGE = auto()


DEFAULT_KEYMAP: dict[str, Command] = {
    "escape": Command.SKIP_TRIAL,
    "p": Command.PAUSE,
    "c": Command.CALIBRATE,
    "ctrl+c": Command.QUIT,
    "r": Command.MANUAL_REWARD,
    "bracketright": Command.PROMOTE_STAGE,
    "bracketleft": Command.DEMOTE_STAGE,
    "]": Command.PROMOTE_STAGE,
    "[": Command.DEMOTE_STAGE,
    "h": Command.HOLD_STAGE,
}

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
