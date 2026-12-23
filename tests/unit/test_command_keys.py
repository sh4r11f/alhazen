from __future__ import annotations

import pytest
import yaml

from alhazen.config.loader import load_rig
from alhazen.core.commands import (
    DEFAULT_KEYMAP,
    Command,
    KeyboardCommands,
    MergedCommands,
    chord_name,
)
from alhazen.errors import ConfigError
from alhazen.session.operator_commands import OperatorCommands
from alhazen.session.pause import build_pause_menu, command_key_help
from support import MONITOR


def bindings():
    return {
        "skip_trial": "Ctrl+S",
        "pause": "ctrl+p",
        "calibrate": None,
        "quit": ["Alt+CTRL+Q", "F12"],
        "manual_reward": "ctrl+r",
        "promote_stage": None,
        "demote_stage": None,
        "hold_stage": "ctrl+h",
    }


def load(tmp_path, command_keys):
    path = tmp_path / "rig.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "monitor": MONITOR.model_dump(mode="json"),
                "data_root": str(tmp_path),
                "command_keys": command_keys,
            }
        ),
        encoding="utf-8",
    )
    return load_rig(path)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"spoelling": "f10"}, "unknown command name.*spoelling"),
        ({"quit": None}, "quit must have"),
        ({"quit": []}, "quit needs"),
        ({"pause": []}, "pause needs"),
        ({"pause": "ctrl+ctrl+p"}, "invalid key binding"),
        ({"pause": "meta+p"}, "invalid key binding"),
        ({"pause": "ctrl+"}, "invalid key binding"),
        ({"pause": "beep"}, "invalid key binding"),
        ({"pause": "CTRL+R"}, "bound to both"),
        ({"pause": "ctrl+alt+q"}, "bound to both"),
        ({"pause": "]", "manual_reward": "bracketright"}, "bound to both"),
    ],
)
def test_invalid_config_is_refused_at_load(tmp_path, changes, message):
    with pytest.raises(ConfigError, match=message):
        load(tmp_path, bindings() | changes)


def test_each_command_needs_an_explicit_setting(tmp_path):
    with pytest.raises(ConfigError, match="missing: hold_stage"):
        load(tmp_path, {key: value for key, value in bindings().items() if key != "hold_stage"})


def test_configuration_loads_and_default_is_unchanged(tmp_path):
    assert load(tmp_path, bindings()).command_keys == bindings()
    assert load(tmp_path, None).command_keys is None
    source = KeyboardCommands()
    assert source.keymap == DEFAULT_KEYMAP
    assert source.reserved_keys()["c"] is Command.CALIBRATE
    assert "ctrl+c" not in source.reserved_keys()


def test_only_plain_unmatched_keys_pass_through_and_late_chords_still_run():
    batches = iter(
        [
            [("p", {}), ("p", {"shift": True}), ("p", {"ctrl": True})],
            [("p", {"ctrl": True}), ("p", {}), ("x", {})],
            [],
        ]
    )
    source = MergedCommands(
        KeyboardCommands(
            {"ctrl+p": Command.PAUSE, "escape": Command.QUIT}, lambda _: next(batches, [])
        ),
        lambda: None,
    )
    assert source.keymap["ctrl+p"] is Command.PAUSE
    assert source.reserved_keys() == {"escape": Command.QUIT}
    assert source.poll() == [Command.PAUSE]
    assert source.read_response_keys(["p"]) == ["p", "p", "p"]
    assert source.poll() == [Command.PAUSE]
    assert source.take_unmatched_keys() == []


def test_shared_queue_keeps_the_earliest_answer_first_even_if_it_is_not_a_command_base():
    queue = [("a", {}), ("p", {}), ("p", {"ctrl": True})]

    def get_keys(names):
        matches = [event for event in queue if names is None or event[0] in names]
        queue[:] = [event for event in queue if event not in matches]
        return matches

    source = MergedCommands(KeyboardCommands({"ctrl+p": Command.PAUSE}, get_keys), lambda: None)
    source.share_response_keys(("a", "p", "z"))
    assert source.poll() == [Command.PAUSE]
    queue.append(("z", {}))
    assert source.read_response_keys(["a", "p", "z"]) == ["a", "p", "z"]


def test_custom_screen_and_help_bindings():
    keymap = {
        "ctrl+q": Command.QUIT,
        "f12": Command.QUIT,
        "ctrl+r": Command.MANUAL_REWARD,
        "shift+f1": Command.SKIP_TRIAL,
    }
    menu = build_pause_menu(keymap=keymap, has_reward=True, has_tracker=True, has_training=True)
    assert menu.action_for_key("ctrl+q") == menu.action_for_key("f12") == "quit"
    assert menu.action_for_key("escape") is None
    assert menu.action_for_key("ctrl+r") == "manual_reward"
    assert menu.action_for_key("r") is None
    assert "SHIFT+F1" in menu.render()
    assert "recalibrate" not in menu.render()
    assert "hold" not in menu.render()

    operator = OperatorCommands(None, keymap=keymap)
    keys = operator.controls("running")["keys"]
    assert keys["quit"] == "CTRL+Q or F12"
    assert keys["skip_trial"] == "SHIFT+F1"
    assert "pause" not in keys
    assert operator.controls("paused")["keys"]["quit"] == keys["quit"]

    help_text = command_key_help(keymap)
    assert "CTRL+Q or F12: end the session" in help_text
    assert "CTRL+R: deliver one reward" in help_text
    assert "recalibrate" not in help_text


# What origin/main does with the default keymap, written out. Lock keys and
# Shift and Alt never mattered there; Ctrl turned a key into "ctrl+key" for
# the trial poll, and the pause menu read the bare key whatever was held.
HELD = {
    "none": {},
    "shift": {"shift": True},
    "alt": {"alt": True},
    "ctrl": {"ctrl": True},
    "ctrl+shift": {"ctrl": True, "shift": True},
    "capslock": {"capslock": True},
    "numlock": {"numlock": True},
}
WITHOUT_CTRL = ("none", "shift", "alt", "capslock", "numlock")
WITH_CTRL = ("ctrl", "ctrl+shift")
TRIAL_COMMAND = {
    "escape": Command.SKIP_TRIAL,
    "p": Command.PAUSE,
    "c": Command.CALIBRATE,
    "r": Command.MANUAL_REWARD,
    "bracketright": Command.PROMOTE_STAGE,
    "bracketleft": Command.DEMOTE_STAGE,
    "h": Command.HOLD_STAGE,
    "f": None,
}
MENU_ACTION = {
    "escape": "quit",
    "p": None,
    "c": "calibrate",
    "r": "manual_reward",
    "bracketright": "promote_stage",
    "bracketleft": "demote_stage",
    "h": "hold_stage",
    "f": None,
}
DEFAULT_MATRIX = [
    (key, held, TRIAL_COMMAND[key], key, MENU_ACTION[key])
    for key in TRIAL_COMMAND
    for held in WITHOUT_CTRL
] + [
    # Ctrl in a trial: only ctrl+c is bound, every other key runs nothing.
    # On the menu the bare key is read, except c: main read ctrl+c as "c"
    # and started a calibration; now it is "ctrl+c", which is no menu row.
    (
        key,
        held,
        Command.QUIT if key == "c" else None,
        "ctrl+c" if key == "c" else key,
        None if key == "c" else MENU_ACTION[key],
    )
    for key in TRIAL_COMMAND
    for held in WITH_CTRL
]


@pytest.mark.parametrize(
    ("key", "held", "command", "raw", "action"),
    DEFAULT_MATRIX,
    ids=[f"{held}-{key}" for key, held, *_ in DEFAULT_MATRIX],
)
def test_default_keymap_reads_modifiers_as_main_does(key, held, command, raw, action):
    source = KeyboardCommands(key_getter=lambda _: [(key, dict(HELD[held]))])
    menu = build_pause_menu(
        has_tracker=True, has_reward=True, has_training=True, has_live_monitor=True
    )
    assert source.poll() == ([] if command is None else [command])
    assert source.take_unmatched_keys() == (["f"] if key == "f" else [])
    assert source.poll_raw_keys() == [raw]
    assert menu.action_for_key(raw) == action


def read(keymap, *presses):
    """(commands, answers) for presses read by the poll, then by the response."""
    source = KeyboardCommands(keymap, lambda _: list(presses))
    commands = source.poll()
    return commands, source.take_unmatched_keys()


def late(keymap, *presses):
    """The same presses arriving after the poll, read by the response."""
    queue = [[], list(presses), []]
    source = KeyboardCommands(keymap, lambda _: queue.pop(0))
    assert source.poll() == []
    answers = source.read_response_keys(None)
    return source.poll(), answers


@pytest.mark.parametrize("reader", [read, late])
def test_an_unused_modifier_never_loses_an_answer(reader):
    keymap = {"ctrl+p": Command.PAUSE, "ctrl+q": Command.QUIT}
    presses = [("p", {"shift": True}), ("z", {"shift": True}), ("p", {"alt": True}), ("p", {})]
    assert reader(keymap, *presses) == ([], ["p", "z", "p", "p"])
    assert reader(keymap, ("p", {"ctrl": True, "shift": True})) == ([Command.PAUSE], [])
    assert reader(keymap, ("z", {"ctrl": True})) == ([], ["z"])


@pytest.mark.parametrize("reader", [read, late])
def test_an_exact_binding_wins_and_a_missed_chord_is_nothing(reader):
    both = {"p": Command.PAUSE, "shift+p": Command.MANUAL_REWARD, "ctrl+q": Command.QUIT}
    assert reader(both, ("p", {})) == ([Command.PAUSE], [])
    assert reader(both, ("p", {"shift": True})) == ([Command.MANUAL_REWARD], [])
    assert reader(both, ("p", {"alt": True, "shift": True})) == ([Command.MANUAL_REWARD], [])
    assert reader(both, ("p", {"alt": True})) == ([Command.PAUSE], [])

    deep = {"ctrl+alt+shift+p": Command.PAUSE, "ctrl+q": Command.QUIT}
    assert reader(deep, ("p", {"ctrl": True, "alt": True, "shift": True})) == ([Command.PAUSE], [])
    assert reader(deep, ("p", {"ctrl": True, "alt": True})) == ([], [])
    assert reader(deep, ("p", {"shift": True})) == ([], [])
    assert reader(deep, ("p", {})) == ([], ["p"])


def test_ctrl_is_not_ignored_to_reach_a_command_in_a_trial():
    assert read(None, ("p", {"ctrl": True})) == ([], [])
    assert read(None, ("p", {"ctrl": True, "shift": True})) == ([], [])
    # ...but it is not kept from the subject where ignoring it leaves a plain key.
    assert read({"alt+p": Command.PAUSE, "ctrl+q": Command.QUIT}, ("p", {"ctrl": True})) == (
        [],
        ["p"],
    )


def test_modal_screens_read_keys_by_the_same_rule():
    presses = [
        ("p", {"shift": True}),
        ("p", {"ctrl": True, "shift": True}),
        ("]", {"shift": True}),
        ("v", {"alt": True}),
        ("p", {"alt": True}),
    ]
    source = KeyboardCommands(
        {"ctrl+p": Command.PAUSE, "ctrl+q": Command.QUIT, "alt+]": Command.PROMOTE_STAGE},
        lambda _: list(presses),
    )
    assert source.poll_raw_keys() == ["p", "ctrl+p", "bracketright", "v", "p"]
    assert chord_name("space", {"shift": True}, ["ctrl+space", "escape"]) == "space"
    assert chord_name("space", {"ctrl": True, "alt": True}, ["ctrl+space"]) == "ctrl+space"
    assert chord_name("space", {"ctrl": True}, ["ctrl+shift+space"]) == "ctrl+space"
