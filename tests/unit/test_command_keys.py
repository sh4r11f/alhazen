from __future__ import annotations

import pytest
import yaml

from alhazen.config.loader import load_rig
from alhazen.core.commands import DEFAULT_KEYMAP, Command, KeyboardCommands, MergedCommands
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
    assert source.read_response_keys(["p"]) == ["p", "p"]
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
