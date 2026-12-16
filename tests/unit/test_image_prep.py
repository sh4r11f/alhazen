"""Preparing images: the targets, the aperture, and the no-clipping rule."""

from __future__ import annotations

import numpy as np
import pytest
import yaml

from alhazen.errors import ConfigError
from alhazen.stimuli.generators import gabor, walsh_pattern
from alhazen.stimuli.imageprep import (
    ClippedItem,
    SourceImage,
    check_image_set,
    collect_sources,
    footprint_of,
    measure,
    prepare_image,
    prepare_image_set,
    read_source,
    srgb_to_linear,
    window_of,
)
from alhazen.stimuli.imageset import PreparationSettings, load_image_set


def noise(shape=(96, 96), seed=3):
    # Mid-range values, so a moderate contrast fits without clipping.
    return 0.3 + 0.4 * np.random.default_rng(seed).random(shape)


def source(item_id, image, **extra):
    return SourceImage(item_id, image, source="generated in a test", licence="CC0-1.0", **extra)


class TestTargets:
    @pytest.mark.parametrize("aperture", ["none", "circle"])
    @pytest.mark.parametrize("contrast", [0.05, 0.2])
    def test_mean_and_contrast_are_met_after_quantization(self, aperture, contrast):
        settings = PreparationSettings(
            canvas_px=96, aperture=aperture, target_mean=0.5, target_rms_contrast=contrast
        )
        prepared = prepare_image(noise(), settings)
        assert prepared.pixels.dtype == np.uint8 and prepared.pixels.shape == (96, 96)
        assert prepared.statistics.mean == pytest.approx(0.5, abs=settings.mean_tolerance)
        assert prepared.statistics.rms_contrast == pytest.approx(
            contrast, abs=settings.contrast_tolerance
        )
        assert not prepared.preparation.contrast_lowered

    def test_another_mean(self):
        settings = PreparationSettings(canvas_px=64, target_mean=0.3, target_rms_contrast=0.1)
        statistics = prepare_image(noise((64, 64)), settings).statistics
        assert statistics.mean == pytest.approx(0.3, abs=0.004)
        assert statistics.rms_contrast == pytest.approx(0.1, abs=0.01)

    def test_statistics_are_of_the_quantized_values(self):
        settings = PreparationSettings(canvas_px=64, aperture="circle")
        prepared = prepare_image(noise((64, 64)), settings)
        again = measure(prepared.pixels, settings, prepared.preparation.footprint_px)
        assert again == prepared.statistics
        inside = window_of(settings, prepared.preparation.footprint_px) > 0
        values = prepared.pixels[inside] / 255.0
        assert prepared.statistics.mean == pytest.approx(values.mean())
        assert prepared.statistics.rms_contrast == pytest.approx(values.std() / values.mean())
        assert prepared.statistics.michelson_contrast == pytest.approx(
            (values.max() - values.min()) / (values.max() + values.min())
        )
        assert prepared.statistics.n_aperture_px == int(inside.sum())

    def test_in_aperture_and_full_canvas_differ_under_an_aperture(self):
        settings = PreparationSettings(canvas_px=96, aperture="circle", aperture_diameter=0.8)
        prepared = prepare_image(noise(), settings)
        statistics = prepared.statistics
        # The background is the target mean and has no contrast, so the
        # canvas has less than the aperture.
        assert statistics.rms_contrast_canvas < statistics.rms_contrast - 0.02
        everything = prepared.pixels / 255.0
        assert statistics.rms_contrast_canvas == pytest.approx(everything.std() / everything.mean())
        assert statistics.min == everything.min() and statistics.max == everything.max()

    def test_without_an_aperture_the_two_are_the_same(self):
        settings = PreparationSettings(canvas_px=96)
        statistics = prepare_image(noise(), settings).statistics
        assert statistics.rms_contrast_canvas == pytest.approx(statistics.rms_contrast)
        assert statistics.n_aperture_px == 96 * 96

    def test_outside_the_aperture_is_the_target_mean(self):
        settings = PreparationSettings(
            canvas_px=96, aperture="circle", aperture_diameter=0.8, target_mean=0.4
        )
        prepared = prepare_image(noise(), settings)
        outside = window_of(settings, prepared.preparation.footprint_px) == 0
        assert outside.any()
        assert set(np.unique(prepared.pixels[outside])) == {round(0.4 * 255)}

    def test_the_edge_is_a_raised_cosine(self):
        settings = PreparationSettings(
            canvas_px=200, aperture="circle", aperture_diameter=1.0, edge_width=0.1
        )
        window = window_of(settings, (0, 0, 200, 200))
        row = window[100]
        assert row[100] == 1.0 and row[0] < 0.01
        # Halfway through the 20 px edge the window is one half.
        assert row[10] == pytest.approx(0.5, abs=0.05)
        assert np.all(np.diff(row[:100]) >= 0)

    def test_an_encoding_gamma_keeps_the_linear_statistics(self):
        settings = PreparationSettings(canvas_px=96, encoding_gamma=2.2)
        prepared = prepare_image(noise(), settings)
        linear = (prepared.pixels / 255.0) ** 2.2
        assert linear.mean() == pytest.approx(0.5, abs=0.004)
        assert prepared.statistics.mean == pytest.approx(linear.mean())
        # The file values themselves are brighter than half: they are encoded.
        assert (prepared.pixels / 255.0).mean() > 0.6


class TestFitting:
    def test_a_wide_picture_is_fitted_without_distortion(self):
        assert footprint_of(200, 100, 64) == (0, 16, 64, 32)
        settings = PreparationSettings(canvas_px=64)
        prepared = prepare_image(noise((100, 200)), settings)
        assert prepared.preparation.source_px == (200, 100)
        assert prepared.preparation.footprint_px == (0, 16, 64, 32)
        # The bands above and below are background, and are not "inside".
        assert set(np.unique(prepared.pixels[:16])) == {128}
        assert prepared.statistics.n_aperture_px == 64 * 32
        assert prepared.statistics.mean == pytest.approx(0.5, abs=0.004)

    def test_grayscale_is_the_default_and_colour_keeps_three_channels(self):
        picture = np.random.default_rng(1).random((48, 48, 3)) * 0.4 + 0.3
        grey = prepare_image(picture, PreparationSettings(canvas_px=48))
        assert grey.pixels.shape == (48, 48)
        settings = PreparationSettings(canvas_px=48, mode="colour")
        colour = prepare_image(picture, settings)
        assert colour.pixels.shape == (48, 48, 3)
        luminance = (colour.pixels / 255.0) @ np.asarray(settings.luminance_weights)
        assert luminance.mean() == pytest.approx(0.5, abs=0.004)
        assert colour.statistics.rms_contrast == pytest.approx(0.2, abs=0.01)

    def test_a_picture_outside_the_linear_range_is_refused(self):
        with pytest.raises(ConfigError, match="display-linear units, 0 to 1"):
            prepare_image(np.full((8, 8), 2.0), PreparationSettings(canvas_px=8))


class TestNoClipping:
    def settings(self, **extra):
        return PreparationSettings(canvas_px=64, target_rms_contrast=0.9, **extra)

    def test_an_item_that_cannot_reach_the_targets_is_rejected_with_its_numbers(self):
        with pytest.raises(ClippedItem) as refused:
            prepare_image(walsh_pattern(8, 1, 2, 64), self.settings(aperture="circle"))
        assert refused.value.requested == 0.9
        assert 0.0 < refused.value.largest < 0.9
        assert "largest contrast that fits without clipping" in str(refused.value)
        assert "outside 0..1" in str(refused.value)

    def test_the_explicit_option_lowers_the_contrast_to_the_largest_that_fits(self):
        settings = self.settings(aperture="circle", on_clip="lower_contrast")
        prepared = prepare_image(walsh_pattern(8, 1, 2, 64), settings)
        made = prepared.preparation
        assert made.contrast_lowered
        assert made.achieved_rms_contrast == pytest.approx(made.largest_rms_contrast)
        assert made.achieved_rms_contrast < made.requested_rms_contrast == 0.9
        # The largest that fits uses the whole range and not a code more.
        assert prepared.pixels.min() == 0 and prepared.pixels.max() == 255
        assert prepared.statistics.rms_contrast == pytest.approx(
            made.achieved_rms_contrast, abs=0.01
        )

    def test_a_lower_request_is_never_changed(self):
        settings = PreparationSettings(canvas_px=64, on_clip="lower_contrast")
        prepared = prepare_image(noise((64, 64)), settings)
        assert not prepared.preparation.contrast_lowered
        assert prepared.preparation.achieved_rms_contrast == pytest.approx(0.2)

    def test_nothing_is_clipped_at_exactly_the_largest_contrast(self):
        # A two-level pattern about mid-grey reaches an RMS contrast of 1.
        settings = PreparationSettings(canvas_px=64, target_rms_contrast=1.0)
        prepared = prepare_image(walsh_pattern(8, 1, 2, 64), settings)
        assert set(np.unique(prepared.pixels)) == {0, 255}
        assert not prepared.preparation.contrast_lowered

    def test_a_uniform_picture_has_no_contrast_to_scale(self):
        with pytest.raises(ClippedItem, match="uniform inside the aperture"):
            prepare_image(np.full((16, 16), 0.5), PreparationSettings(canvas_px=16))

    def test_a_set_with_a_rejected_item_writes_nothing_and_lists_it(self, tmp_path):
        out = tmp_path / "set"
        result = prepare_image_set(
            [source("fits", walsh_pattern(8, 1, 2, 64)), source("clips", noise((64, 64)))],
            out,
            name="t",
            version="1",
            settings=PreparationSettings(canvas_px=64, target_rms_contrast=0.7, aperture="circle"),
        )
        assert result.image_set is None and not out.exists()
        assert [entry.id for entry in result.rejected] == ["clips"]
        assert result.rejected[0].requested_rms_contrast == 0.7
        assert result.rejected[0].largest_rms_contrast < 0.7
        assert any(line.startswith("REJECTED clips") for line in result.lines)

    def test_dropping_rejected_items_records_them_in_the_manifest(self, tmp_path):
        out = tmp_path / "set"
        result = prepare_image_set(
            [source("fits", walsh_pattern(8, 1, 2, 64)), source("clips", noise((64, 64)))],
            out,
            name="t",
            version="1",
            settings=PreparationSettings(canvas_px=64, target_rms_contrast=0.7, aperture="circle"),
            drop_rejected=True,
        )
        assert result.image_set is not None and result.image_set.ids == ("fits",)
        manifest = yaml.safe_load((out / "imageset.yaml").read_text())
        assert [entry["id"] for entry in manifest["rejected"]] == ["clips"]
        assert "without clipping" in manifest["rejected"][0]["reason"]

    def test_lowered_items_are_recorded_per_item(self, tmp_path):
        result = prepare_image_set(
            [source("fits", walsh_pattern(8, 1, 2, 64)), source("clips", noise((64, 64)))],
            tmp_path / "set",
            name="t",
            version="1",
            settings=PreparationSettings(
                canvas_px=64,
                target_rms_contrast=0.7,
                aperture="circle",
                on_clip="lower_contrast",
            ),
        )
        assert result.lowered == ("clips",) and not result.rejected
        item = result.image_set.item("clips")
        assert item.preparation.contrast_lowered
        assert item.preparation.achieved_rms_contrast < 0.7
        assert any(line.startswith("LOWERED  clips") for line in result.lines)


class TestSets:
    def prepared(self, tmp_path, **settings):
        return prepare_image_set(
            [
                source("gabor", gabor(64, 4.0), class_="gabor", notes="a note"),
                source("walsh:1/2", walsh_pattern(8, 1, 2, 64), class_="walsh"),
            ],
            tmp_path / "set",
            name="pair",
            version="2",
            settings=PreparationSettings(canvas_px=64, aperture="circle", **settings),
        ).image_set

    def test_the_manifest_holds_the_settings_and_the_measurements(self, tmp_path):
        image_set = self.prepared(tmp_path)
        manifest = yaml.safe_load((tmp_path / "set" / "imageset.yaml").read_text())
        assert manifest["name"] == "pair" and manifest["version"] == "2"
        assert manifest["preparation"]["target_rms_contrast"] == 0.2
        assert manifest["statistics"]["n_items"] == 2
        first = manifest["items"][0]
        assert first["class"] == "gabor" and first["notes"] == "a note"
        assert set(first["statistics"]) == {
            "mean",
            "rms_contrast",
            "michelson_contrast",
            "n_aperture_px",
            "mean_canvas",
            "rms_contrast_canvas",
            "min",
            "max",
        }
        # An id with ':' and '/' gets a file name every system takes.
        assert image_set.item("walsh:1/2").file == "images/walsh_1_2.png"
        assert load_image_set(tmp_path / "set").manifest == image_set.manifest

    def test_preparing_twice_gives_the_same_files(self, tmp_path):
        first = self.prepared(tmp_path / "a")
        second = self.prepared(tmp_path / "b")
        assert first.manifest_sha256 == second.manifest_sha256

    def test_an_existing_folder_is_never_written_over(self, tmp_path):
        self.prepared(tmp_path)
        with pytest.raises(ConfigError, match="never written over"):
            self.prepared(tmp_path)

    def test_check_passes_a_set_it_prepared(self, tmp_path):
        checked = check_image_set(self.prepared(tmp_path))
        assert checked.ok and len(checked.rows) == 2
        table = checked.table()
        assert "gabor" in table and "spread of RMS contrast across 2 items" in table

    def test_check_fails_an_item_outside_tolerance(self, tmp_path):
        image_set = self.prepared(tmp_path)
        checked = check_image_set(image_set, contrast_tolerance=1e-6)
        assert not checked.ok
        assert any("RMS contrast" in failure for failure in checked.failures)

    def test_a_lowered_item_is_held_to_its_recorded_contrast_and_marked(self, tmp_path):
        image_set = self.prepared(tmp_path, target_rms_contrast=0.5, on_clip="lower_contrast")
        checked = check_image_set(image_set)
        assert checked.ok
        assert "contrast lowered" in checked.table()
        assert checked.spread["rms_contrast"]["max"] - checked.spread["rms_contrast"]["min"] > 0

    def test_sources_need_a_source_and_a_licence(self, tmp_path):
        with pytest.raises(ConfigError, match="needs a source and a licence"):
            prepare_image_set(
                [SourceImage("a", noise((16, 16)))],
                tmp_path / "set",
                name="t",
                version="1",
                settings=PreparationSettings(canvas_px=16),
            )


class TestSources:
    def write(self, path, values):
        from PIL import Image

        path.parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(values).save(path)

    def test_a_file_is_linearised_through_the_srgb_curve(self, tmp_path):
        self.write(tmp_path / "grey.png", np.full((4, 4), 128, np.uint8))
        assert read_source(tmp_path / "grey.png")[0, 0] == pytest.approx(0.2158, abs=1e-3)
        assert read_source(tmp_path / "grey.png", "linear")[0, 0] == pytest.approx(128 / 255)
        assert srgb_to_linear(np.asarray([0.0, 1.0])).tolist() == [0.0, 1.0]

    def test_transparency_is_refused(self, tmp_path):
        self.write(tmp_path / "clear.png", np.zeros((4, 4, 4), np.uint8))
        with pytest.raises(ConfigError, match="transparency"):
            read_source(tmp_path / "clear.png")

    def test_a_directory_gives_ids_and_classes_from_its_layout(self, tmp_path):
        self.write(tmp_path / "faces" / "a.png", np.zeros((4, 4), np.uint8))
        self.write(tmp_path / "b.jpg", np.zeros((4, 4, 3), np.uint8))
        (tmp_path / "notes.txt").write_text("not an image")
        found = collect_sources(tmp_path, source="a local folder", licence="CC0-1.0")
        assert [(entry.id, entry.class_) for entry in found] == [("b", ""), ("faces/a", "faces")]
        assert {entry.licence for entry in found} == {"CC0-1.0"}

    def test_a_directory_needs_its_source_and_licence_said(self, tmp_path):
        self.write(tmp_path / "a.png", np.zeros((4, 4), np.uint8))
        with pytest.raises(ConfigError, match="--source and --licence"):
            collect_sources(tmp_path)

    def test_a_list_file_names_each_item(self, tmp_path):
        self.write(tmp_path / "pics" / "a.png", np.zeros((4, 4), np.uint8))
        (tmp_path / "list.yaml").write_text(
            "licence: CC-BY-4.0\n"
            "items:\n"
            "  - {id: first, file: pics/a.png, class: object, source: 'https://example.org/a',"
            " notes: n}\n"
        )
        (entry,) = collect_sources(tmp_path / "list.yaml")
        assert (entry.id, entry.class_, entry.source, entry.licence, entry.notes) == (
            "first",
            "object",
            "https://example.org/a",
            "CC-BY-4.0",
            "n",
        )
        assert entry.image == tmp_path / "pics" / "a.png"

    def test_a_list_item_without_a_licence_is_refused(self, tmp_path):
        (tmp_path / "list.yaml").write_text("items:\n  - {file: a.png, source: s}\n")
        with pytest.raises(ConfigError, match="no source or no licence"):
            collect_sources(tmp_path / "list.yaml")
