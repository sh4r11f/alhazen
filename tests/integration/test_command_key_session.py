from __future__ import annotations

import string
import sys
from types import SimpleNamespace

from alhazen import Duration, Task, TrialPlan, build_session, outcomes
from alhazen.config.models import DisplayConfig, Model, RigConfig
from alhazen.core.events import EventSchema
from alhazen.core.trial import PhaseAction
from alhazen.display.simulated import SimulatedDisplay
from alhazen.paradigms.config import SchedulerConfig
from alhazen.session import builder
from alhazen.testing import FakeClock
from support import MONITOR


class LetterParams(Model):
    paradigm: SchedulerConfig = SchedulerConfig(kind="sequence", n_per_condition=1)


def test_a_window_queue_delivers_all_plain_letters_but_never_command_chords(
    tmp_path, monkeypatch, capsys
):
    clock = FakeClock()

    class WindowClock:
        def now(self):
            return clock.now()

    pending = []
    letters = []
    seen = []

    def get_keys(keyList=None, modifiers=False):
        taken = [item for item in pending if keyList is None or item[0] in keyList]
        pending[:] = [item for item in pending if keyList is not None and item[0] not in keyList]
        return taken if modifiers else [name for name, _ in taken]

    monkeypatch.setitem(
        sys.modules,
        "psychopy",
        SimpleNamespace(
            event=SimpleNamespace(
                getKeys=get_keys,
                Mouse=lambda **_: SimpleNamespace(getWheelRel=lambda: (0, 0)),
            )
        ),
    )

    class Window(SimulatedDisplay):
        kind = "psychopy"

        def __init__(self, monitor, *, windowed, high_bit_depth, background_color):
            super().__init__(
                monitor.refresh_rate_hz, advance=clock.advance, background_color=background_color
            )

    class LetterTask(Task):
        name = "letter-input"
        events = EventSchema(())
        outcomes = outcomes(DONE=dict(completed=True, success=True))
        params_model = LetterParams

        def build_trial(self, setup):
            class ReadLetters:
                name = "read_letters"
                response_keys = tuple(string.ascii_lowercase)

                def on_enter(self, ctx):
                    pending.extend((key, {"ctrl": True}) for key in "chr")

                def on_frame(self, ctx):
                    seen.append(ctx.inputs.keys)
                    letters.extend(ctx.inputs.keys)
                    if len(seen) == 1:
                        pending.extend((key, {}) for key in string.ascii_lowercase)
                        return PhaseAction.CONTINUE
                    return task.outcomes["DONE"]

                def on_exit(self, ctx, outcome):
                    pass

            return TrialPlan(phases=[ReadLetters()])

    monkeypatch.setattr(builder, "PsychoPyDisplay", Window)
    rig = RigConfig(
        monitor=MONITOR,
        display=DisplayConfig(
            backend="psychopy", refresh_measurement_flips=0, feedback_beeps=False
        ),
        data_root=tmp_path,
        command_keys={
            "skip_trial": "ctrl+s",
            "pause": "ctrl+p",
            "calibrate": "ctrl+c",
            "quit": "ctrl+q",
            "manual_reward": "ctrl+r",
            "promote_stage": "ctrl+u",
            "demote_stage": "ctrl+d",
            "hold_stage": "ctrl+h",
        },
    )
    task = LetterTask(LetterParams())
    runner = build_session(
        rig=rig,
        task=task,
        subject="s01",
        session=1,
        run=1,
        seed=1,
        experiment_version="0.1.0",
        clock=WindowClock(),
        iti=Duration(ms=0),
    )
    commands = []
    runner._engine.observe_commands(lambda command, *_: commands.append(command))
    runner.run()

    assert seen[0] == ()
    assert set(letters) == set(string.ascii_lowercase)
    assert len(letters) == 26
    assert {command.name for command in commands} == {"CALIBRATE", "HOLD_STAGE", "MANUAL_REWARD"}
    assert "CTRL+P: pause" in capsys.readouterr().out
