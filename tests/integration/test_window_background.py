from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import pytest

from alhazen import Duration, Task, TrialPlan, build_session, outcomes
from alhazen.config.models import DisplayConfig, Model, MonitorConfig, PhotodiodeConfig, RigConfig
from alhazen.core.events import EventSchema
from alhazen.display.psychopy_backend import PsychoPyDisplay
from alhazen.display.simulated import SimulatedDisplay
from alhazen.errors import ConfigError
from alhazen.paradigms.config import SchedulerConfig
from support import RunForFrames


class Params(Model):
    paradigm: SchedulerConfig = SchedulerConfig(kind="sequence", n_per_condition=2)
    rgb: tuple[float, float, float] = (1.0, 1.0, 1.0)


class DefaultTask(Task):
    name = "background-test"
    events = EventSchema(("STIM_ON",))
    outcomes = outcomes(DONE=dict(completed=True, success=True))
    params_model = Params

    def build_trial(self, setup):
        phase = RunForFrames(0, self.outcomes["DONE"], emit_on_enter="STIM_ON")
        if setup.display.kind == "psychopy":
            from psychopy import visual

            stimulus = visual.Rect(
                setup.display.window, size=(100, 100), fillColor=(1, -1, -1), units="pix"
            )
            on_frame = phase.on_frame

            def draw(ctx):
                stimulus.draw()
                return on_frame(ctx)

            phase.on_frame = draw
        return TrialPlan(phases=[phase])


class ColouredTask(DefaultTask):
    def background_color(self):
        return self.params.rgb


def rig_for(tmp_path, backend):
    return RigConfig(
        monitor=MonitorConfig(
            width_px=320, height_px=240, width_cm=32, distance_cm=57, refresh_rate_hz=60
        ),
        display=DisplayConfig(
            backend=backend,
            feedback_beeps=False,
            refresh_measurement_flips=0,
            photodiode=PhotodiodeConfig(size_px=20, events=["STIM_ON"]),
        ),
        data_root=tmp_path,
    )


def session_for(tmp_path, task, backend):
    return build_session(
        rig=rig_for(tmp_path, backend),
        task=task,
        subject="s01",
        session=1,
        run=1,
        seed=1,
        experiment_version="0.1.0",
        windowed=True,
        iti=Duration(ms=20),
        iti_timed_from="after_bookkeeping",
        simulated_frame_period_s=0.0 if backend == "simulated" else None,
    )


@pytest.mark.parametrize(
    ("task", "expected"),
    [
        (DefaultTask(Params()), (0.0, 0.0, 0.0)),
        (ColouredTask(Params()), (1.0, 1.0, 1.0)),
        (ColouredTask(Params(rgb=(-1, -1, -1))), (-1.0, -1.0, -1.0)),
    ],
)
def test_background_and_trial_end_patch_in_a_simulated_session(tmp_path, task, expected):
    assert task.background_color() == expected
    runner = session_for(tmp_path, task, "simulated")
    assert runner._display.background_color == expected
    assert runner._display.describe()["background_color"] == list(expected)
    runner.run()
    (record,) = tmp_path.rglob("session.json")
    assert json.loads(record.read_text())["display"]["background_color"] == list(expected)
    (patch,) = runner._engine._flip_markers
    assert patch.states == [True, False, True, False]


@pytest.mark.parametrize(
    "bad",
    [
        (),
        (0, 0),
        (0, 0, "0"),
        (0, True, 0),
        (2, 0, 0),
        (0, 0, float("inf")),
        (0, float("nan"), 0),
        "rgb",
        None,
    ],
)
def test_bad_task_background_is_refused_before_opening_a_display(tmp_path, bad):
    class Invalid(DefaultTask):
        def background_color(self):
            return bad

    rig = rig_for(tmp_path, "psychopy")
    with pytest.raises(ConfigError, match="background_color must be three finite RGB numbers"):
        session_for(tmp_path, Invalid(Params()), "simulated")
    for constructor, args in ((SimulatedDisplay, (60,)), (PsychoPyDisplay, (rig.monitor,))):
        with pytest.raises(ConfigError, match="background_color"):
            constructor(*args, background_color=bad)
    assert not list(tmp_path.iterdir())


def test_background_must_be_declared_as_a_method():
    with pytest.raises(TypeError, match="background_color.*must be a method"):

        class Invalid(Task):
            background_color = (1, 1, 1)


def test_movie_mode_passes_task_background_to_the_compositor(tmp_path, monkeypatch):
    from alhazen.cli.main import _movie_task
    from alhazen.modes import movie
    from alhazen.stimuli.image import blank_frame

    class MovieTask(ColouredTask):
        def movie_clips(self, setup):
            r, g, b = setup.background_color
            frame = blank_frame(setup.screen, ((r + 1) / 2, (g + 1) / 2, (b + 1) / 2))
            return [movie.MovieClip(name="blank", frames=lambda: iter([frame]))]

    pixels = []

    def record_clip(clip, *args, **kwargs):
        pixels.append(tuple(next(clip.frames())[0, 0]))
        return 1

    monkeypatch.setattr(movie, "record_clip", record_clip)
    rig = rig_for(tmp_path, "simulated")
    params = Params(rgb=(-1, 0, 1))
    args = SimpleNamespace(sheet=None, out=tmp_path, clip=[], columns=None, scale=1, seed=1)
    assert _movie_task(args, rig, MovieTask(params), params) == 0
    assert pixels == [(0, 128, 255)]


@pytest.mark.display
@pytest.mark.parametrize(
    ("task", "level"),
    [
        pytest.param(ColouredTask(Params(rgb=(-1, -1, -1))), 0, id="black"),
        pytest.param(ColouredTask(Params()), 255, id="white"),
        pytest.param(DefaultTask(Params()), 128, id="default"),
    ],
)
def test_real_display_pixels_at_trial_end_and_during_iti(tmp_path, monkeypatch, task, level):
    # A software GL display doesn't synchronize swaps to a physical panel.
    monkeypatch.setattr(PsychoPyDisplay, "measure_refresh_rate", lambda self, n_flips: 60.0)
    runner = session_for(tmp_path, task, "psychopy")
    display = runner._display
    flipped, blank, iti = [], [], []

    def pixels():
        window = display.window
        if sys.platform == "linux":
            from PIL import ImageGrab

            # Mesa on Xvfb can return all zeros for GL_FRONT after swapping.
            # Read the pixels the window actually presented to X11 instead.
            x, y = window.winHandle.get_location()
            width, height = window.size
            image = ImageGrab.grab(bbox=(x, y, x + int(width), y + int(height)), xdisplay="")
        else:
            image = window._getFrame(buffer="front")
        return image.getpixel((160, 120)), image.getpixel((310, 230))

    original_flip = display.flip

    def read_flip(*args, **kwargs):
        original_flip(*args, **kwargs)
        flipped.append(pixels())

    def read_blank(trial_index, t):
        blank.append(pixels())

    wait = runner._wait

    def read_iti(seconds):
        assert seconds > 0
        wait(seconds / 2)
        iti.append(pixels())
        wait(seconds / 2)

    monkeypatch.setattr(display, "flip", read_flip)
    monkeypatch.setattr(runner._engine, "_on_trial_end", read_blank)
    monkeypatch.setattr(runner, "_wait", read_iti)
    runner.run()

    cleared = ((level, level, level), (0, 0, 0))
    stimulus = ((255, 0, 0), (255, 255, 255))
    assert flipped == [stimulus, cleared, stimulus, cleared]
    assert blank == iti == [cleared, cleared]
    (record,) = tmp_path.rglob("session.json")
    assert json.loads(record.read_text())["display"]["background_color"] == list(
        task.background_color()
    )
