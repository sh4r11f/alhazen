"""ImageStimulus and its simulated stand-in: prepared before the trial,
switched without loading, sized and placed in degrees, drawn into frames."""

from __future__ import annotations

import logging
import sys
import types

import numpy as np
import pytest

from alhazen.display.frames import FrameTimeline
from alhazen.display.screen import Screen
from alhazen.errors import ConfigError
from alhazen.stimuli import base
from alhazen.stimuli.generators import gabor, walsh_pattern
from alhazen.stimuli.image import (
    MEMORY_LIMITS,
    ImageStimulus,
    PaintedDisc,
    SimulatedImageStimulus,
    blank_frame,
    image_bytes,
    make_image,
    timeline_frames,
    transient_bytes,
)
from alhazen.stimuli.imageprep import SourceImage, prepare_image_set
from alhazen.stimuli.imageset import PreparationSettings, load_image_set

# 10 px per degree: sizes below read off directly.
SCREEN = Screen(width_px=400, height_px=300, px_per_deg=10.0)


class SimDisplay:
    kind = "simulated"
    window = None


class RealDisplay:
    kind = "psychopy"
    window = object()


def arrays(n=40):
    return {
        "a": np.full((n, n), 10, np.uint8),
        "b": np.full((n, n, 3), 200, np.uint8),
        "c": (np.arange(n * n, dtype=np.uint32).reshape(n, n) % 251).astype(np.uint8),
    }


@pytest.fixture
def image_set(tmp_path):
    result = prepare_image_set(
        [
            SourceImage("gabor", gabor(40, 4.0), source="generated in a test", licence="CC0-1.0"),
            SourceImage(
                "walsh", walsh_pattern(4, 1, 2, 40), source="generated in a test", licence="CC0-1.0"
            ),
        ],
        tmp_path / "set",
        name="pair",
        version="1",
        settings=PreparationSettings(canvas_px=40),
    )
    return result.image_set


@pytest.fixture
def fake_psychopy(monkeypatch):
    """A psychopy whose ImageStim records what it was built with and how
    often it was drawn: what the real class does on a window, without one."""
    made = []

    class ImageStim:
        def __init__(self, window, **options):
            self.window, self.options, self.draws = window, options, 0
            made.append(self)

        def draw(self):
            self.draws += 1

    visual = types.ModuleType("psychopy.visual")
    visual.ImageStim = ImageStim
    package = types.ModuleType("psychopy")
    package.visual = visual
    monkeypatch.setitem(sys.modules, "psychopy", package)
    monkeypatch.setitem(sys.modules, "psychopy.visual", visual)
    return made


class TestFactory:
    def test_the_simulated_backend_gets_the_stand_in(self):
        stimulus = make_image(SimDisplay(), SCREEN, arrays(), 4.0)
        assert isinstance(stimulus, SimulatedImageStimulus)
        assert isinstance(stimulus, base.Stimulus)

    def test_a_rendering_backend_gets_one_texture_per_item(self, fake_psychopy):
        stimulus = make_image(RealDisplay(), SCREEN, arrays(), 4.0, pos_dva=(2.0, 1.0))
        assert isinstance(stimulus, ImageStimulus)
        assert len(fake_psychopy) == 3
        for made in fake_psychopy:
            assert made.window is RealDisplay.window
            assert made.options["units"] == "pix" and made.options["interpolate"] is False
            assert made.options["size"] == (40, 40) and made.options["pos"] == (20.0, 10.0)
            assert made.options["image"].size == (40, 40) and made.options["image"].mode == "RGB"

    def test_importing_the_stimuli_needs_no_renderer(self):
        import subprocess

        code = (
            "import sys, alhazen.stimuli, alhazen.stimuli.image, alhazen.stimuli.imageprep; "
            "assert 'psychopy' not in sys.modules, 'psychopy was imported'"
        )
        subprocess.run([sys.executable, "-c", code], check=True)


class TestItemSwitching:
    def test_every_item_is_loaded_at_construction_and_never_after(self, image_set, monkeypatch):
        reads = []
        real_read = type(image_set).read

        def counting(self, item_id):
            reads.append(item_id)
            return real_read(self, item_id)

        monkeypatch.setattr(type(image_set), "read", counting)
        stimulus = make_image(SimDisplay(), SCREEN, image_set, 4.0)
        assert reads == ["gabor", "walsh"] and stimulus.load_count == 2

        # From here on a read would be a file read inside the frame loop.
        def forbidden(self, item_id):
            raise AssertionError(f"{item_id} was read after construction")

        monkeypatch.setattr(type(image_set), "read", forbidden)
        for item in ("walsh", "gabor", "walsh"):
            stimulus.item = item
            stimulus.draw()
        assert stimulus.load_count == 2
        assert stimulus.draws == ["walsh", "gabor", "walsh"]
        assert stimulus.item_changes == ["walsh", "gabor", "walsh"]

    def test_on_a_window_switching_makes_no_texture(self, fake_psychopy, monkeypatch):
        stimulus = make_image(RealDisplay(), SCREEN, arrays(), 4.0)
        assert len(fake_psychopy) == 3
        import PIL.Image

        def forbidden(*args, **kwargs):
            raise AssertionError("an image was made after construction")

        monkeypatch.setattr(PIL.Image, "fromarray", forbidden)
        for item in ("c", "a", "c", "b"):
            stimulus.item = item
            stimulus.draw()
        assert len(fake_psychopy) == 3, "a texture was made inside the frame loop"
        assert [made.draws for made in fake_psychopy] == [1, 1, 2]
        assert stimulus.draw_count == 4

    def test_a_timeline_keyframe_selects_the_item(self):
        stimulus = make_image(SimDisplay(), SCREEN, arrays(), 4.0)
        timeline = FrameTimeline(4).at(0, "image", "item", "a").at(2, "image", "item", "c")
        for frame in range(4):
            for _key, attr, value in timeline.settings_at(frame):
                setattr(stimulus, attr, value)
            stimulus.draw()
        assert stimulus.draws == ["a", "a", "c", "c"]

    def test_the_drawn_pixels_are_the_items_own(self):
        pictures = arrays()
        stimulus = make_image(SimDisplay(), SCREEN, pictures, 4.0, item="c")
        stimulus.draw()
        assert np.array_equal(stimulus.last_frame[:, :, 0], pictures["c"])
        # The record holds the array made at construction, not a copy.
        assert stimulus.frames[0] is stimulus.pixels("c")

    def test_an_unknown_item_is_refused(self):
        stimulus = make_image(SimDisplay(), SCREEN, arrays(), 4.0)
        with pytest.raises(ConfigError, match="has no item 'z'.*built with"):
            stimulus.item = "z"

    def test_drawing_with_no_item_selected_is_an_error(self):
        stimulus = make_image(SimDisplay(), SCREEN, arrays(), 4.0)
        with pytest.raises(RuntimeError, match="no item selected"):
            stimulus.draw()


class TestSizeAndPosition:
    def test_size_is_the_longer_side_and_the_aspect_is_kept(self):
        wide = {"w": np.zeros((20, 40), np.uint8)}
        stimulus = make_image(SimDisplay(), SCREEN, wide, 8.0)
        assert stimulus.size_px == (80, 40)
        assert stimulus.scale == 2.0 and stimulus.resampled
        tall = {"t": np.zeros((40, 20), np.uint8)}
        assert make_image(SimDisplay(), SCREEN, tall, 8.0).size_px == (40, 80)

    def test_size_goes_through_size2px(self):
        screen = Screen(width_px=2000, height_px=2000, px_per_deg=10.0, model="tangent")
        stimulus = make_image(SimDisplay(), screen, arrays(), 40.0)
        assert stimulus.size_px[0] == round(screen.size2px(40.0))
        assert stimulus.size_px[0] != round(screen.deg2px(40.0))

    def test_at_its_own_size_the_pixels_are_untouched(self):
        pictures = arrays()
        stimulus = make_image(SimDisplay(), SCREEN, pictures, 4.0)
        assert stimulus.scale == 1.0 and not stimulus.resampled
        assert np.array_equal(stimulus.pixels("c")[:, :, 1], pictures["c"])

    def test_position_is_in_centered_degrees(self):
        stimulus = make_image(SimDisplay(), SCREEN, arrays(), 4.0, pos_dva=(-5.0, 3.0))
        assert stimulus.pos_px == (-50.0, 30.0)
        assert stimulus.report()["pos_dva"] == [-5.0, 3.0]

    def test_an_upscale_past_the_stated_factor_is_warned_about(self, caplog):
        with caplog.at_level(logging.WARNING, logger="alhazen.stimuli.image"):
            make_image(SimDisplay(), SCREEN, arrays(), 8.0)
            assert not caplog.records, "2.0 is the default limit, and is not past it"
            make_image(SimDisplay(), SCREEN, arrays(), 10.0)
        (record,) = caplog.records
        assert "enlarged 2.50 times" in record.getMessage()
        assert "max_upscale 2.00" in record.getMessage()

    def test_the_factor_is_configurable(self, caplog):
        with caplog.at_level(logging.WARNING, logger="alhazen.stimuli.image"):
            make_image(SimDisplay(), SCREEN, arrays(), 10.0, max_upscale=3.0)
            assert not caplog.records
            make_image(SimDisplay(), SCREEN, arrays(), 6.0, max_upscale=1.0)
        assert len(caplog.records) == 1

    @pytest.mark.parametrize(
        "size, pos",
        [(4.0, (19.0, 0.0)), (4.0, (0.0, -14.0)), (31.0, (0.0, 0.0)), (4.0, (-18.5, 0.0))],
    )
    def test_an_image_that_would_leave_the_screen_is_refused(self, size, pos):
        with pytest.raises(ConfigError, match="would leave the 400 x 300 px screen"):
            make_image(SimDisplay(), SCREEN, arrays(), size, pos_dva=pos)

    def test_an_image_that_touches_the_edge_is_allowed(self):
        stimulus = make_image(SimDisplay(), SCREEN, arrays(), 4.0, pos_dva=(18.0, -13.0))
        assert stimulus.pos_px == (180.0, -130.0)

    def test_items_of_different_sizes_are_refused(self):
        mixed = {"a": np.zeros((10, 10), np.uint8), "b": np.zeros((10, 12), np.uint8)}
        with pytest.raises(ConfigError, match="all the same size"):
            make_image(SimDisplay(), SCREEN, mixed, 4.0)

    def test_the_schematic_is_the_pictures_rectangle_in_degrees(self):
        stimulus = make_image(SimDisplay(), SCREEN, arrays(), 4.0, pos_dva=(2.0, 1.0), item="b")
        shape = stimulus.schematic()
        assert shape.kind == "rect" and shape.name == "b"
        assert shape.center == (2.0, 1.0) and shape.size == (4.0, 4.0)
        assert not shape.approximate


class TestMemoryBudget:
    def test_construction_time_and_memory_are_reported(self, caplog):
        ticks = iter([10.0, 10.25])
        with caplog.at_level(logging.INFO, logger="alhazen.stimuli.image"):
            stimulus = make_image(SimDisplay(), SCREEN, arrays(), 4.0, timer=lambda: next(ticks))
        report = stimulus.report()
        assert report["construction_s"] == pytest.approx(0.25)
        assert report["texture_bytes"] == image_bytes(3, 40, 40) == 3 * 40 * 40 * 14
        assert report["n_items"] == 3 and report["memory_note"] == MEMORY_LIMITS
        message = caplog.records[-1].getMessage()
        assert "3 item(s) of 40 x 40 px" in message and "250.0 ms" in message

    def test_a_set_over_the_budget_is_refused_with_the_numbers(self):
        needed = image_bytes(3, 40, 40)
        with pytest.raises(ConfigError) as refused:
            make_image(SimDisplay(), SCREEN, arrays(), 4.0, max_bytes=needed - 1)
        message = str(refused.value)
        assert "3 images of 40 x 40 px" in message
        assert f"{needed / 2**20:.1f} MiB" in message and "max_bytes" in message
        assert "not read back from the graphics driver" in message

    def test_the_budget_counts_the_drawn_size(self):
        make_image(SimDisplay(), SCREEN, arrays(), 4.0, max_bytes=image_bytes(3, 40, 40))
        with pytest.raises(ConfigError, match="3 images of 80 x 80 px"):
            make_image(SimDisplay(), SCREEN, arrays(), 8.0, max_bytes=image_bytes(3, 40, 40))

    def test_a_window_stimulus_counts_its_draw_calls_too(self, fake_psychopy, image_set):
        stimulus = make_image(RealDisplay(), SCREEN, image_set, 4.0, item="walsh")
        stimulus.draw()
        (usage,) = image_set.image_stimuli()
        assert usage["constructed"] == 1 and usage["draw_calls"] == 1

    def test_the_same_budget_refuses_on_a_window_before_any_texture(self, fake_psychopy):
        with pytest.raises(ConfigError, match="over the budget"):
            make_image(RealDisplay(), SCREEN, arrays(), 4.0, max_bytes=1000)
        assert fake_psychopy == []


class TestPlanningBeforeLoading:
    """Geometry and budget are decided from sizes alone; then one item at a
    time is loaded and only its drawn-size array kept."""

    def big_set(self, tmp_path, n=7, size=256):
        rng = np.random.default_rng(2)
        result = prepare_image_set(
            [
                SourceImage(
                    f"p{index}",
                    0.3 + 0.4 * rng.random((size, size)),
                    source="generated in a test",
                    licence="CC0-1.0",
                )
                for index in range(n)
            ],
            tmp_path / "big",
            name="big",
            version="1",
            settings=PreparationSettings(canvas_px=size),
        )
        return result.image_set

    def test_a_refused_budget_has_decoded_nothing(self, tmp_path, monkeypatch):
        image_set = self.big_set(tmp_path)

        def forbidden(self, item_id):
            raise AssertionError(f"{item_id} was read before the budget was decided")

        monkeypatch.setattr(type(image_set), "read", forbidden)
        with pytest.raises(ConfigError, match="Nothing was loaded"):
            make_image(SimDisplay(), SCREEN, image_set, 4.0, max_bytes=1, resample="allow")

    def test_a_refused_budget_has_converted_no_array(self, monkeypatch):
        import alhazen.stimuli.image as module

        def forbidden(*args, **kwargs):
            raise AssertionError("an item was converted before the budget was decided")

        monkeypatch.setattr(module, "_drawn_rgb", forbidden)
        pictures = {f"p{i}": np.zeros((256, 256), np.uint8) for i in range(7)}
        with pytest.raises(ConfigError, match="over the budget"):
            make_image(SimDisplay(), SCREEN, pictures, 4.0, max_bytes=1)

    @pytest.mark.parametrize(
        "kwargs, said",
        [
            ({"pos_dva": (19.0, 0.0)}, "would leave the 400 x 300 px screen"),
            ({"max_source_px": 256 * 256 - 1}, "max_source_px"),
            ({"resample": "refuse"}, "are resampled"),
        ],
    )
    def test_every_other_refusal_comes_before_loading_too(
        self, tmp_path, monkeypatch, kwargs, said
    ):
        image_set = self.big_set(tmp_path, n=2)

        def forbidden(self, item_id):
            raise AssertionError(f"{item_id} was read before the refusal")

        monkeypatch.setattr(type(image_set), "read", forbidden)
        with pytest.raises(ConfigError, match=said):
            make_image(SimDisplay(), SCREEN, image_set, 4.0, **{"resample": "allow", **kwargs})

    def test_the_budget_counts_the_loading_of_one_native_item(self, tmp_path):
        """Seven 256 px pictures drawn at 40 px: the textures are 156800
        bytes, and loading one 256 px file needs more than that again."""
        image_set = self.big_set(tmp_path)
        kept = image_bytes(7, 40, 40)
        assert kept == 156800
        file_bytes = max(image_set.header(item_id)[3] for item_id in image_set.ids)
        loading = transient_bytes(256 * 256, 1, file_bytes, 40 * 40, decoded=True)
        assert loading == file_bytes + 2 * 256 * 256 + 40 * 40
        with pytest.raises(ConfigError) as refused:
            make_image(SimDisplay(), SCREEN, image_set, 4.0, max_bytes=160000, resample="allow")
        message = str(refused.value)
        assert f"{kept} kept" in message and f"up to {loading} more" in message
        assert "256 x 256 px picture is loaded" in message
        stimulus = make_image(
            SimDisplay(), SCREEN, image_set, 4.0, max_bytes=kept + loading, resample="allow"
        )
        report = stimulus.report()
        assert report["texture_bytes"] == kept and report["transient_bytes"] == loading
        assert report["peak_bytes"] == kept + loading == report["max_bytes"]

    def test_downsampling_never_holds_two_native_pictures(self, tmp_path, monkeypatch):
        import gc
        import weakref

        image_set = self.big_set(tmp_path)
        real_read = type(image_set).read
        alive: list[weakref.ref] = []
        most_alive = []

        def tracking(self, item_id):
            gc.collect()
            # Every native picture handed out before this one is gone.
            most_alive.append(sum(ref() is not None for ref in alive))
            native = real_read(self, item_id)
            alive.append(weakref.ref(native))
            return native

        monkeypatch.setattr(type(image_set), "read", tracking)
        stimulus = make_image(SimDisplay(), SCREEN, image_set, 4.0, resample="allow")
        gc.collect()
        assert len(alive) == 7 and most_alive == [0] * 7
        assert all(ref() is None for ref in alive), "a native picture was retained"
        # What is kept is the drawn size, and nothing else.
        held = sum(stimulus.pixels(item_id).nbytes for item_id in stimulus.ids)
        assert held == 7 * 40 * 40 * 3
        assert all(stimulus.pixels(item_id).base is None for item_id in stimulus.ids)

    def test_the_decoded_picture_is_the_verified_one(self, tmp_path):
        """The header is only a plan: the bytes that are decoded are the
        bytes that were hashed, and a changed file is refused at the read."""
        from PIL import Image

        image_set = self.big_set(tmp_path, n=2)
        Image.fromarray(np.zeros((256, 256), np.uint8)).save(image_set.path("p1"))
        with pytest.raises(ConfigError, match="not the file the manifest describes"):
            make_image(SimDisplay(), SCREEN, image_set, 4.0, resample="allow")

    def test_a_single_oversized_input_is_refused_from_its_shape(self):
        pictures = {"a": np.zeros((100, 100), np.uint8)}
        with pytest.raises(ConfigError, match=r"10000 pixels each, over the most .* \(9999"):
            make_image(SimDisplay(), SCREEN, pictures, 4.0, max_source_px=9999)

    def test_an_array_that_is_not_a_picture_is_refused_without_copying(self):
        with pytest.raises(ConfigError, match="uint8 array"):
            make_image(SimDisplay(), SCREEN, {"a": np.zeros((4, 4))}, 4.0)
        with pytest.raises(ConfigError, match="has shape"):
            make_image(SimDisplay(), SCREEN, {"a": np.zeros((4, 4, 4), np.uint8)}, 4.0)


class TestStatisticsOfAResampledSet:
    def test_at_its_own_size_the_manifest_describes_the_screen(self, image_set, caplog):
        with caplog.at_level(logging.WARNING, logger="alhazen.stimuli.image"):
            stimulus = make_image(SimDisplay(), SCREEN, image_set, 4.0)
        assert not caplog.records
        assert stimulus.statistics_as_manifest is True
        assert stimulus.report()["statistics_as_manifest"] is True
        assert image_set.image_stimuli() == [
            {
                "native_px": [40, 40],
                "size_px": [40, 40],
                "size_dva": 4.0,
                "scale": 1.0,
                "resampled": False,
                "constructed": 1,
                "draw_calls": 0,
            }
        ]
        stimulus.item = "gabor"
        stimulus.draw()
        stimulus.draw()
        assert image_set.image_stimuli()[0]["draw_calls"] == 2

    def test_no_size_draws_the_files_as_they_are(self, image_set):
        stimulus = make_image(SimDisplay(), SCREEN, image_set)
        assert stimulus.size_px == (40, 40) and stimulus.size_dva == 4.0
        assert not stimulus.resampled and stimulus.statistics_as_manifest is True

    @pytest.mark.parametrize("size, direction", [(2.0, "20 x 20"), (6.0, "60 x 60")])
    def test_any_resampling_of_a_prepared_set_is_warned_about(
        self, image_set, caplog, size, direction
    ):
        """Ordinary downsampling too, not only an upscale past the factor."""
        with caplog.at_level(logging.WARNING, logger="alhazen.stimuli.image"):
            stimulus = make_image(SimDisplay(), SCREEN, image_set, size)
        (record,) = caplog.records
        message = record.getMessage()
        assert "prepared at 40 x 40 px and is drawn at " + direction in message
        assert "are not those of the pixels on the screen" in message
        assert "size_dva=None, which is 4 dva" in message
        assert stimulus.statistics_as_manifest is False
        assert image_set.image_stimuli()[-1]["resampled"] is True

    def test_the_statistics_really_do_change(self, image_set):
        """Why it is said: the resampled pixels are other pixels."""
        native = make_image(SimDisplay(), SCREEN, image_set, None)
        small = make_image(SimDisplay(), SCREEN, image_set, 1.0, resample="allow")
        full = native.pixels("walsh")[:, :, 0] / 255.0
        shrunk = small.pixels("walsh")[:, :, 0] / 255.0
        assert abs(full.std() / full.mean() - shrunk.std() / shrunk.mean()) > 0.005

    def test_refuse_refuses_and_names_the_size_that_would_do(self, image_set):
        with pytest.raises(ConfigError, match="size_dva=None, which is 4 dva"):
            make_image(SimDisplay(), SCREEN, image_set, 2.0, resample="refuse")
        assert image_set.image_stimuli() == []
        make_image(SimDisplay(), SCREEN, image_set, 4.0, resample="refuse")

    def test_allow_records_it_without_a_warning(self, image_set, caplog):
        with caplog.at_level(logging.WARNING, logger="alhazen.stimuli.image"):
            stimulus = make_image(SimDisplay(), SCREEN, image_set, 2.0, resample="allow")
        assert not caplog.records
        assert stimulus.statistics_as_manifest is False
        assert image_set.image_stimuli()[-1]["resampled"] is True

    def test_arrays_have_no_recorded_statistics_to_protect(self, caplog):
        with caplog.at_level(logging.WARNING, logger="alhazen.stimuli.image"):
            stimulus = make_image(SimDisplay(), SCREEN, arrays(), 2.0, resample="refuse")
        assert not caplog.records and stimulus.statistics_as_manifest is None

    def test_an_unknown_policy_is_refused(self, image_set):
        with pytest.raises(ConfigError, match="resample is one of"):
            make_image(SimDisplay(), SCREEN, image_set, 4.0, resample="quietly")


class TestSimulatedDrawing:
    def test_paint_puts_the_picture_where_the_window_would(self):
        pictures = arrays()
        stimulus = make_image(SimDisplay(), SCREEN, pictures, 4.0, pos_dva=(5.0, 3.0), item="c")
        canvas = blank_frame(SCREEN)
        stimulus.paint(canvas)
        # Centre (50, 30) centered px, y up: columns 230..270, rows 100..140.
        assert np.array_equal(canvas[100:140, 230:270, 0], pictures["c"])
        untouched = np.ones((300, 400), bool)
        untouched[100:140, 230:270] = False
        assert set(np.unique(canvas[untouched])) == {128}

    def test_a_timeline_becomes_frames_that_contain_the_pictures(self, image_set):
        stimuli = {
            "image": SimulatedImageStimulus(SCREEN, image_set, 4.0),
            "fixation": PaintedDisc(SCREEN, 0.4),
        }
        timeline = (
            FrameTimeline(6)
            .at(0, "image", "item", "gabor")
            .show("image", 0, 2)
            .at(3, "image", "item", "walsh")
            .show("image", 3, 5)
            .show("fixation", 0)
        )
        frames = list(timeline_frames(timeline, stimuli, SCREEN))
        assert len(frames) == 6
        assert all(frame.shape == (300, 400, 3) and frame.dtype == np.uint8 for frame in frames)
        region = (slice(130, 170), slice(180, 220))
        centre = np.zeros((40, 40), bool)
        centre[18:22, 18:22] = True
        for index, item in ((0, "gabor"), (1, "gabor"), (3, "walsh"), (4, "walsh")):
            shown = frames[index][region][:, :, 0]
            assert np.array_equal(shown[~centre], image_set.read(item)[~centre]), index
        for index in (2, 5):
            blank = frames[index][region][:, :, 0]
            assert set(np.unique(blank[~centre])) == {128}, "a blank frame shows no picture"
        # The fixation point is on top, on every frame.
        assert all(frame[150, 200, 0] == 255 for frame in frames)

    def test_a_stimulus_that_cannot_paint_is_refused(self):
        timeline = FrameTimeline(1).show("fixation", 0)
        with pytest.raises(ConfigError, match="'fixation'.*cannot be painted"):
            next(timeline_frames(timeline, {"fixation": base.NullStimulus()}, SCREEN))

    def test_a_frame_of_the_wrong_size_is_refused(self):
        stimulus = make_image(SimDisplay(), SCREEN, arrays(), 4.0, item="a")
        with pytest.raises(ConfigError, match="frame of the screen's size"):
            stimulus.paint(np.zeros((10, 10, 3), np.uint8))


@pytest.mark.display
class TestOnARealWindow:
    """The framebuffer holds the file's values, where the stand-in paints
    them. Needs a window: run with ``-m display`` (Xvfb will do)."""

    def test_the_framebuffer_is_the_file(self, image_set):
        from psychopy import visual

        screen = Screen(width_px=320, height_px=240, px_per_deg=10.0)
        window = visual.Window(
            (320, 240),
            fullscr=False,
            units="pix",
            color=(0, 0, 0),
            allowGUI=False,
            checkTiming=False,
        )
        try:
            display = types.SimpleNamespace(kind="psychopy", window=window)
            stimulus = make_image(display, screen, image_set, 4.0, pos_dva=(3.0, -2.0))
            assert isinstance(stimulus, ImageStimulus)
            for item in stimulus.ids:
                stimulus.item = item
                stimulus.draw()
                shown = np.asarray(window._getFrame(buffer="back"))[:, :, :3]
                window.flip()
                expected = blank_frame(screen)
                stimulus.paint(expected)
                assert np.array_equal(shown, expected), item
        finally:
            window.close()


def test_a_loaded_set_is_what_the_stimulus_shows(image_set):
    again = load_image_set(image_set.root)
    stimulus = make_image(SimDisplay(), SCREEN, again, 4.0, item="walsh")
    assert stimulus.image_set is again and stimulus.ids == ("gabor", "walsh")
    assert np.array_equal(stimulus.pixels("walsh")[:, :, 2], again.read("walsh"))
