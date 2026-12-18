"""`alhazen.commands` entry points: other packages add subcommands to `alhazen`."""

from __future__ import annotations

import argparse
import importlib
import types

import pytest

cli_main = importlib.import_module("alhazen.cli.main")


class _Point:
    def __init__(self, name: str, obj: object = None, error: Exception | None = None) -> None:
        self.name, self._obj, self._error = name, obj, error

    def load(self) -> object:
        if self._error is not None:
            raise self._error
        return self._obj


def _plugin() -> types.SimpleNamespace:
    seen: list[argparse.Namespace] = []

    def add_parser(sub: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
        p = sub.add_parser("hello", help="say hello")
        p.add_argument("--name", default="world")

    def run(args: argparse.Namespace) -> int:
        seen.append(args)
        return 7

    return types.SimpleNamespace(add_parser=add_parser, run=run, seen=seen)


def _with_points(monkeypatch: pytest.MonkeyPatch, points: list[_Point]) -> None:
    import importlib.metadata as md

    monkeypatch.setattr(
        md, "entry_points", lambda group=None: points if group == cli_main.PLUGIN_GROUP else []
    )


def test_a_plugin_command_parses_and_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    plugin = _plugin()
    _with_points(monkeypatch, [_Point("hello", plugin)])
    assert cli_main.main(["hello", "--name", "rig"]) == 7
    assert plugin.seen[0].name == "rig"


def test_a_plugin_never_replaces_a_built_in(monkeypatch: pytest.MonkeyPatch) -> None:
    impostor = types.SimpleNamespace(add_parser=lambda sub: None, run=lambda args: 99)
    _with_points(monkeypatch, [_Point("rigs", impostor)])
    assert "rigs" not in cli_main._plugin_commands()


def test_a_broken_plugin_warns_and_alhazen_still_runs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _with_points(monkeypatch, [_Point("broken", error=ImportError("no such module"))])
    assert cli_main.main([]) == 0
    assert "broken" in capsys.readouterr().err
