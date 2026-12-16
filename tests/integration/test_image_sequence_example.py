"""The image-sequence example, end to end in simulation: the pictures are
prepared before the first trial, shown by item id on exact frames, announced
with the shared payload, recorded in session.json, and drawn into the movie.
"""

from __future__ import annotations

import csv
import json
import logging
from pathlib import Path

import numpy as np
import pytest

from alhazen import build_session
from alhazen.config.models import DisplayConfig, RigConfig
from alhazen.devices.eyetracker import GazeSample, ScriptedTracker
from alhazen.display.screen import Screen
from alhazen.stimuli import SimulatedImageStimulus, load_image_set
from alhazen.stimuli.imageprep import check_image_set
from alhazen.testing import FakeClock
from support import MONITOR, load_example_task

EXAMPLE = Path(__file__).parents[2] / "examples" / "image_sequence"
IDS = ["gabor-045", "walsh-2-3", "walsh-5-1"]


@pytest.fixture(scope="module")
def module():
    return load_example_task(EXAMPLE)


def read_rows(path: Path) -> list[dict[str, str]]:
    with path.open() as f:
        return list(csv.DictReader(f))


def run_session(module, tmp_path, *, rig=None, sources=None, **params):
    task = module.ImageSequenceTask(
        module.ImageSequenceParams(stimulus_frames=4, blank_frames=2, **params)
    )
    centre = GazeSample(gx=MONITOR.width_px / 2, gy=MONITOR.height_px / 2, t=0.0)
    clock = FakeClock()
    runner = build_session(
        rig=rig
        or RigConfig(
            monitor=MONITOR, display=DisplayConfig(backend="simulated"), data_root=tmp_path
        ),
        subject="demo",
        session=1,
        run=1,
        task=task,
        tracker=ScriptedTracker([(0.0, centre)], clock),
        clock=clock,
        seed=1,
        simulated_frame_period_s=0.0,
        date_yyyymmdd="20260826",
        **({"sources": sources} if sources else {}),
    )
    runner.run()
    return task


class TestTheCommittedSet:
    def test_it_loads_verifies_and_meets_its_targets(self):
        image_set = load_image_set(EXAMPLE / "imageset")
        assert list(image_set.ids) == IDS
        assert check_image_set(image_set).ok
        assert {item.licence for item in image_set.manifest.items} == {"CC0-1.0"}

    def test_it_is_under_50_kb(self):
        files = [p for p in (EXAMPLE / "imageset").rglob("*") if p.is_file()]
        assert sum(p.stat().st_size for p in files) < 50_000

    def test_the_generators_reproduce_its_pixels(self, tmp_path):
        import importlib.util

        spec = importlib.util.spec_from_file_location("example_make_set", EXAMPLE / "make_set.py")
        make_set = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(make_set)
        from alhazen.stimuli import prepare_image_set

        again = prepare_image_set(
            make_set.sources(),
            tmp_path / "again",
            name="image-sequence-example",
            version="1",
            settings=make_set.SETTINGS,
        ).image_set
        committed = load_image_set(EXAMPLE / "imageset")
        assert again.manifest.preparation == committed.manifest.preparation
        for item_id in IDS:
            assert np.array_equal(again.read(item_id), committed.read(item_id)), item_id


class TestASimulatedSession:
    def test_every_trial_shows_three_pictures_with_the_shared_payload(self, module, tmp_path):
        run_session(module, tmp_path)
        trials = read_rows(next(tmp_path.rglob("*_trials.csv")))
        assert len(trials) == 6 and {row["outcome"] for row in trials} == {"VIEWED"}
        assert {row["order"] for row in trials} == {
            " ".join(IDS[start:] + IDS[:start]) for start in range(3)
        }
        events = read_rows(next(tmp_path.rglob("*_events.csv")))
        codes = {item: index for index, item in enumerate(IDS, start=1)}
        frame_s = 1 / MONITOR.refresh_rate_hz
        for trial in trials:
            mine = [
                row
                for row in events
                if row["trial_index"] == trial["trial_index"] and row["event"].startswith("STIM_")
            ]
            assert [row["event"] for row in mine] == ["STIM_ON", "STIM_OFF"] * 3
            order = trial["order"].split()
            for index, row in enumerate(mine):
                payload = json.loads(row["payload_json"])
                item = order[index // 2]
                assert payload == {
                    "item": item,
                    "code": codes[item],
                    "presentation": index // 2 + 1,
                    "role": "test",
                }
            times = [float(row["t"]) for row in mine]
            # 4 frames up, 2 frames blank, on the flips themselves.
            assert np.diff(times) == pytest.approx([4 * frame_s, 2 * frame_s] * 2 + [4 * frame_s])

    def test_the_pictures_are_made_once_and_only_switched_after(
        self, module, tmp_path, monkeypatch
    ):
        made = []
        real_init = SimulatedImageStimulus.__init__

        def counting(self, *args, **kwargs):
            real_init(self, *args, **kwargs)
            made.append(self)

        monkeypatch.setattr(SimulatedImageStimulus, "__init__", counting)
        run_session(module, tmp_path)
        (stimulus,) = made
        assert stimulus.load_count == 3, "a picture was loaded after the first trial was built"
        # 6 trials, 3 presentations each, 4 frames each.
        assert stimulus.draw_count == 6 * 3 * 4
        assert sorted(set(stimulus.draws)) == IDS
        assert stimulus.scale == 1.0 and not stimulus.resampled
        committed = load_image_set(EXAMPLE / "imageset")
        assert np.array_equal(stimulus.frames[0][:, :, 0], committed.read(stimulus.draws[0]))

    def test_session_json_records_the_set_the_codes_and_the_gamma(self, module, tmp_path, caplog):
        with caplog.at_level(logging.INFO, logger="alhazen.stimuli.imageset"):
            run_session(module, tmp_path)
        card = json.loads(next(tmp_path.rglob("session.json")).read_text())
        record = card["display"]["image_sets"]
        committed = load_image_set(EXAMPLE / "imageset")
        (entry,) = record["sets"]
        assert entry["name"] == "image-sequence-example" and entry["version"] == "1"
        assert entry["manifest_sha256"] == committed.manifest_sha256
        assert record["codes"] == {"gabor-045": 1, "walsh-2-3": 2, "walsh-5-1": 3}
        assert [(item["item"], item["code"]) for item in entry["items"]] == list(
            record["codes"].items()
        )
        # No gamma file: said in session.json and in the session's own log.
        assert record["gamma"] == card["display"]["gamma"]
        assert record["gamma"]["applied"] is False
        assert entry["luminance"]["claimed"] is False
        assert "not claimed as luminance" in entry["luminance"]["statement"]
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert any("no stored gamma" in r.getMessage() for r in warnings)
        log_text = next(tmp_path.rglob("session.log")).read_text()
        assert "image set image-sequence-example 1" in log_text
        assert "no stored gamma was applied" in log_text

    def test_session_json_says_how_the_image_stimulus_used_the_set(self, module, tmp_path):
        run_session(module, tmp_path)
        card = json.loads(next(tmp_path.rglob("session.json")).read_text())
        assert card["status"] == "complete"
        (entry,) = card["display"]["image_sets"]["sets"]
        (usage,) = entry["image_stimuli"]
        assert usage["native_px"] == usage["size_px"] == [128, 128]
        assert usage["resampled"] is False and usage["scale"] == 1.0
        # One stimulus for the session; 6 trials of 3 pictures for 4 frames.
        assert usage["constructed"] == 1 and usage["draw_calls"] == 6 * 3 * 4
        assert entry["statistics_apply"] == "as_prepared"
        assert "not evidence of a flip" in entry["usage_scope"]
        # The rest of the display record is still there.
        assert set(card["display"]) >= {"gamma", "bit_depth", "image_sets"}

    def test_a_refused_budget_has_decoded_no_picture_from_loader_to_session(
        self, module, tmp_path, monkeypatch
    ):
        """The example's own path: its loader, its task, a session. With a
        budget the set does not fit, the session is refused and not one
        picture was ever decoded, by the loader or by the stimulus."""
        import alhazen.stimuli.imageset as imageset
        from alhazen.errors import ConfigError

        decoded = []
        real_decode = imageset.decode_png
        monkeypatch.setattr(
            imageset, "decode_png", lambda raw, what: decoded.append(what) or real_decode(raw, what)
        )
        task = module.ImageSequenceTask(module.ImageSequenceParams())
        assert list(task.image_set().ids) == IDS
        assert decoded == [], "the example's loader decoded a picture"

        with pytest.raises(ConfigError, match="over the budget.*Nothing was loaded"):
            run_session(module, tmp_path, image_max_mib=0.25)
        assert decoded == [], "a picture was decoded before the budget refused the set"

        # The same path with room: now, and only now, each is decoded once.
        run_session(module, tmp_path / "fits")
        assert len(decoded) == 3

    def test_a_changed_picture_stops_the_example_at_its_loader(self, module, tmp_path, monkeypatch):
        import shutil

        from alhazen.errors import ConfigError

        copy = tmp_path / "imageset"
        shutil.copytree(EXAMPLE / "imageset", copy)
        picture = copy / "images" / "walsh-2-3.png"
        picture.write_bytes(picture.read_bytes() + b"x")
        monkeypatch.setattr(module, "SET_DIR", copy)
        task = module.ImageSequenceTask(module.ImageSequenceParams())
        with pytest.raises(ConfigError, match="walsh-2-3.png.*not the file the manifest describes"):
            task.image_set()

    def test_a_set_object_shared_by_two_sessions_reports_each_sessions_own_use(
        self, module, tmp_path, monkeypatch
    ):
        from alhazen.stimuli import make_image

        shared = load_image_set(EXAMPLE / "imageset")
        monkeypatch.setattr(module.ImageSequenceTask, "image_set", lambda self: shared)

        def resampling(self, setup):
            if self._image is None:
                self._image = make_image(setup.display, setup.screen, shared, 2.0, resample="allow")
            return self._image

        with monkeypatch.context() as first:
            first.setattr(module.ImageSequenceTask, "_image_for", resampling)
            run_session(module, tmp_path / "one")
        run_session(module, tmp_path / "two")

        def entry(folder):
            card = json.loads(next(folder.rglob("session.json")).read_text())
            return card["display"]["image_sets"]["sets"][0]

        assert [u["size_px"] for u in entry(tmp_path / "one")["image_stimuli"]] == [[67, 67]]
        assert entry(tmp_path / "one")["statistics_apply"] == "resampled"
        # The second session shows nothing of the first's geometry.
        assert [u["size_px"] for u in entry(tmp_path / "two")["image_stimuli"]] == [[128, 128]]
        assert entry(tmp_path / "two")["statistics_apply"] == "as_prepared"

    def test_the_example_refuses_a_size_that_would_resample_its_set(self, module, tmp_path):
        from alhazen.errors import ConfigError

        with pytest.raises(ConfigError, match="are resampled.*size_dva=None"):
            run_session(module, tmp_path, image_size_dva=2.0)

    def test_a_resampled_set_is_recorded_and_logged_as_not_the_manifests(
        self, module, tmp_path, monkeypatch
    ):
        """A task that lets its prepared set be resampled: the session says
        so in session.json and in its log, whatever the gamma."""
        from alhazen.stimuli import make_image

        def resampling(self, setup):
            if self._image is None:
                self._image = make_image(setup.display, setup.screen, self.image_set(), 2.0)
            return self._image

        monkeypatch.setattr(module.ImageSequenceTask, "_image_for", resampling)
        run_session(module, tmp_path)
        card = json.loads(next(tmp_path.rglob("session.json")).read_text())
        (entry,) = card["display"]["image_sets"]["sets"]
        (usage,) = entry["image_stimuli"]
        assert usage["native_px"] == [128, 128] and usage["size_px"] == [67, 67]
        assert usage["resampled"] is True and usage["draw_calls"] > 0
        assert entry["statistics_apply"] == "resampled"
        assert entry["targets"]["canvas_px"] == 128
        log_text = next(tmp_path.rglob("session.log")).read_text()
        assert "prepared at 128 x 128 px and is drawn at 67 x 67 px" in log_text
        assert "are not those of the pixels on the screen" in log_text

    def test_with_a_stored_gamma_the_record_claims_luminance(self, module, tmp_path):
        import yaml

        rig_path = tmp_path / "rig.yaml"
        rig = RigConfig(
            monitor=MONITOR, display=DisplayConfig(backend="simulated"), data_root=tmp_path / "data"
        )
        rig_path.write_text(yaml.safe_dump(rig.model_dump(mode="json", exclude_defaults=True)))
        (tmp_path / "rig_gamma.yaml").write_text("schema_version: 1\ngamma: 2.2\n")
        run_session(module, tmp_path, rig=rig_path)
        card = json.loads(next(tmp_path.rglob("session.json")).read_text())
        record = card["display"]["image_sets"]
        assert record["gamma"]["applied"] is True and record["gamma"]["exponent"] == [2.2] * 3
        assert record["sets"][0]["luminance"] == {
            "claimed": True,
            "basis": "gamma_file",
            "statement": record["sets"][0]["luminance"]["statement"],
        }
        assert (
            "session.log"
            and "stored gamma was applied" in next(tmp_path.rglob("session.log")).read_text()
        )


class TestASessionWithoutImages:
    def test_it_records_nothing_about_image_sets(self, tmp_path):
        """Opt-in: a task that declares no image set gets the record it
        always had."""
        fixation = load_example_task(EXAMPLE.parent / "minimal_fixation")
        from alhazen import Duration

        runner = build_session(
            rig=RigConfig(
                monitor=MONITOR, display=DisplayConfig(backend="simulated"), data_root=tmp_path
            ),
            subject="demo",
            session=1,
            run=1,
            task=fixation.MinimalFixationTask(
                fixation.FixationParams(fixation_duration=Duration(frames=2))
            ),
            seed=1,
            simulated_frame_period_s=0.0,
            date_yyyymmdd="20260826",
        )
        runner.run()
        card = json.loads(next(tmp_path.rglob("session.json")).read_text())
        assert set(card["display"]) >= {"gamma", "bit_depth"}
        assert "image_sets" not in card["display"]
        assert "image set" not in next(tmp_path.rglob("session.log")).read_text()


class TestTheMovie:
    def test_a_movie_frame_contains_the_picture(self, module):
        from alhazen.modes.movie import MovieSetup

        screen = Screen.from_monitor(MONITOR)
        task = module.ImageSequenceTask(
            module.ImageSequenceParams(stimulus_frames=3, blank_frames=2)
        )
        setup = MovieSetup(screen=screen, hz=60.0, params=task.params, rng=np.random.default_rng(0))
        (clip,) = task.movie_clips(setup)
        frames = list(clip.frames())
        assert len(frames) == 3 * (3 + 2)
        assert frames[0].shape == (screen.height_px, screen.width_px, 3)
        committed = load_image_set(EXAMPLE / "imageset")
        size = committed.read(IDS[0]).shape[0]
        top = screen.height_px // 2 - size // 2
        left = screen.width_px // 2 - size // 2
        away_from_fixation = np.ones((size, size), bool)
        away_from_fixation[size // 2 - 8 : size // 2 + 8, size // 2 - 8 : size // 2 + 8] = False
        for position, item in enumerate(IDS):
            shown = frames[position * 5][top : top + size, left : left + size, 0]
            assert np.array_equal(
                shown[away_from_fixation], committed.read(item)[away_from_fixation]
            ), item
            blank = frames[position * 5 + 3][top : top + size, left : left + size, 0]
            assert set(np.unique(blank[away_from_fixation])) == {128}
        # The fixation point is drawn over the picture.
        assert frames[0][screen.height_px // 2, screen.width_px // 2, 0] == 255
        # A second read of the clip starts again from the first picture.
        assert np.array_equal(next(iter(clip.frames())), frames[0])

    def test_the_clip_is_written_by_movie_mode(self, module, tmp_path):
        pytest.importorskip("imageio_ffmpeg")
        from alhazen.config.loader import load_rig
        from alhazen.modes.movie import run_movie

        task = module.ImageSequenceTask(
            module.ImageSequenceParams(stimulus_frames=2, blank_frames=1)
        )
        said: list[str] = []
        code = run_movie(
            task.movie_clips,
            rig=load_rig(EXAMPLE / "rig-sim.yaml"),
            params=task.params,
            out=tmp_path,
            echo=said.append,
        )
        assert code == 0 and (tmp_path / "sequence.mp4").stat().st_size > 0


@pytest.mark.display
class TestTheDemo:
    """The demo's views on a real window. Run with ``-m display``."""

    def test_each_view_draws_its_picture(self, module):
        import types

        from psychopy import visual

        from alhazen.modes.demo import DemoSetup

        screen = Screen(width_px=640, height_px=480, px_per_deg=33.5)
        window = visual.Window(
            (640, 480),
            fullscr=False,
            units="pix",
            color=(0, 0, 0),
            allowGUI=False,
            checkTiming=False,
        )
        try:
            task = module.ImageSequenceTask(module.ImageSequenceParams())
            setup = DemoSetup(
                display=types.SimpleNamespace(kind="psychopy", window=window),
                screen=screen,
                params=task.params,
                rng=np.random.default_rng(0),
            )
            views = task.demo_views(setup)
            assert [view.name for view in views] == IDS
            committed = load_image_set(EXAMPLE / "imageset")
            for view in views:
                view.draw(0.0)
                shown = np.asarray(window._getFrame(buffer="back"))[:, :, 0]
                window.flip()
                picture = committed.read(view.name)
                assert np.array_equal(shown[176:186, 256:384], picture[:10]), view.name
        finally:
            window.close()
