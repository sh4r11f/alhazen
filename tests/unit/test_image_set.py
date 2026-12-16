"""Image sets: the manifest, the loader, checksums, codes and the record."""

from __future__ import annotations

import hashlib
import logging

import numpy as np
import pytest
import yaml

from alhazen.errors import ConfigError
from alhazen.stimuli.generators import gabor, walsh_pattern
from alhazen.stimuli.imageprep import SourceImage, prepare_image_set
from alhazen.stimuli.imageset import (
    ImageSet,
    PreparationSettings,
    image_sets_record,
    item_codes,
    load_image_set,
    log_image_sets,
    luminance_basis,
    session_item_codes,
    with_image_stimuli,
)

APPLIED = {"applied": True, "exponent": [2.2, 2.2, 2.2], "file": "rig_gamma.yaml"}
NOT_APPLIED = {"applied": False, "exponent": None, "file": None}


def make_set(root, name="pair", ids=("b-walsh", "a-gabor"), **settings) -> ImageSet:
    pictures = {"a-gabor": gabor(32, 2.0), "b-walsh": walsh_pattern(4, 1, 2, 32)}
    extra = {item_id: walsh_pattern(4, 2, 1, 32) for item_id in ids if item_id not in pictures}
    result = prepare_image_set(
        [
            SourceImage(
                item_id,
                {**pictures, **extra}[item_id],
                class_=item_id.split("-")[-1],
                source="generated in a test",
                licence="CC0-1.0",
            )
            for item_id in ids
        ],
        root,
        name=name,
        version="1",
        settings=PreparationSettings(canvas_px=32, **settings),
    )
    assert result.image_set is not None
    return result.image_set


def rewrite(root, change):
    path = root / "imageset.yaml"
    data = yaml.safe_load(path.read_text())
    change(data)
    path.write_text(yaml.safe_dump(data, sort_keys=False))


class TestLoader:
    def test_a_set_loads_with_its_items_and_its_checksum(self, tmp_path):
        make_set(tmp_path / "set")
        loaded = load_image_set(tmp_path / "set")
        assert (loaded.name, loaded.version) == ("pair", "1")
        assert loaded.ids == ("b-walsh", "a-gabor")
        raw = (tmp_path / "set" / "imageset.yaml").read_bytes()
        assert loaded.manifest_sha256 == hashlib.sha256(raw).hexdigest()
        item = loaded.item("a-gabor")
        assert (item.class_, item.source, item.licence) == (
            "gabor",
            "generated in a test",
            "CC0-1.0",
        )
        assert item.sha256 == hashlib.sha256(loaded.path("a-gabor").read_bytes()).hexdigest()
        pixels = loaded.read("a-gabor")
        assert pixels.dtype == np.uint8 and pixels.shape == (32, 32)

    def test_loading_checks_every_file_and_decodes_none(self, tmp_path, monkeypatch):
        import alhazen.stimuli.imageset as module

        make_set(tmp_path / "set")
        decoded = []
        real_decode = module.decode_png
        monkeypatch.setattr(
            module, "decode_png", lambda raw, what: decoded.append(what) or real_decode(raw, what)
        )
        loaded = load_image_set(tmp_path / "set")
        assert decoded == [], "loading a set decoded a picture"
        assert loaded.header("a-gabor")[:3] == (32, 32, 1)
        assert decoded == []
        loaded.read("a-gabor")
        assert len(decoded) == 1

    def test_the_checksum_is_computed_in_pieces(self, tmp_path, monkeypatch):
        """No picture file is read whole to be checked."""
        import alhazen.stimuli.imageset as module

        make_set(tmp_path / "set")
        real_read_bytes = module.Path.read_bytes

        def manifest_only(self):
            assert self.name == "imageset.yaml", f"{self.name} was read whole"
            return real_read_bytes(self)

        monkeypatch.setattr(module.Path, "read_bytes", manifest_only)
        monkeypatch.setattr(module, "_HASH_CHUNK_BYTES", 7)
        assert load_image_set(tmp_path / "set").ids == ("b-walsh", "a-gabor")

    def test_a_changed_file_is_refused_at_load_without_being_decoded(self, tmp_path, monkeypatch):
        import alhazen.stimuli.imageset as module

        loaded = make_set(tmp_path / "set")
        loaded.path("a-gabor").write_bytes(loaded.path("a-gabor").read_bytes() + b"x")

        def forbidden(raw, what):
            raise AssertionError(f"{what} was decoded")

        monkeypatch.setattr(module, "decode_png", forbidden)
        with pytest.raises(ConfigError, match="not the file the manifest describes"):
            load_image_set(tmp_path / "set")

    def test_a_file_changed_after_loading_is_refused_when_it_is_decoded(self, tmp_path):
        """Loading checked the file; decoding checks the bytes it decodes."""
        from PIL import Image

        loaded = load_image_set(make_set(tmp_path / "set").root)
        Image.fromarray(np.full((32, 32), 9, np.uint8)).save(loaded.path("a-gabor"))
        with pytest.raises(ConfigError, match="not the file the manifest describes"):
            loaded.read("a-gabor")

    def test_the_manifest_itself_can_be_named(self, tmp_path):
        make_set(tmp_path / "set")
        assert load_image_set(tmp_path / "set" / "imageset.yaml").name == "pair"

    def test_a_changed_file_is_refused_naming_it(self, tmp_path):
        loaded = make_set(tmp_path / "set")
        path = loaded.path("a-gabor")
        from PIL import Image

        Image.fromarray(np.zeros((32, 32), np.uint8)).save(path)
        with pytest.raises(ConfigError) as refused:
            load_image_set(tmp_path / "set")
        message = str(refused.value)
        assert (
            "images/a-gabor.png" in message and "is not the file the manifest describes" in message
        )
        assert loaded.item("a-gabor").sha256 in message
        assert hashlib.sha256(path.read_bytes()).hexdigest() in message

    def test_reading_one_item_verifies_it_even_when_loading_did_not(self, tmp_path):
        loaded = make_set(tmp_path / "set")
        loaded.path("b-walsh").write_bytes(loaded.path("a-gabor").read_bytes())
        unverified = load_image_set(tmp_path / "set", verify=False)
        assert unverified.read("a-gabor").shape == (32, 32)
        with pytest.raises(ConfigError, match="not the file the manifest describes"):
            unverified.read("b-walsh")

    def test_a_missing_file_is_refused(self, tmp_path):
        loaded = make_set(tmp_path / "set")
        loaded.path("a-gabor").unlink()
        with pytest.raises(ConfigError, match="cannot be read"):
            load_image_set(tmp_path / "set")

    def test_a_folder_without_a_manifest_says_what_a_set_is(self, tmp_path):
        with pytest.raises(ConfigError, match="A set is a folder holding imageset.yaml"):
            load_image_set(tmp_path)

    @pytest.mark.parametrize(
        "change, said",
        [
            (lambda d: d["items"][0].update(id="bad id"), "letters, digits"),
            (lambda d: d["items"][1].update(id=d["items"][0]["id"]), "used twice"),
            (lambda d: d["items"][0].update(file="../elsewhere.png"), "inside the set's folder"),
            (lambda d: d["items"][0].pop("licence"), "licence"),
            (lambda d: d["items"][0].pop("source"), "source"),
            (lambda d: d["items"][0].update(sha256="abc"), "64 lower-case hex"),
            (lambda d: d.update(colour="red"), "colour"),
            (lambda d: d.update(schema_version=9), "schema_version 9"),
            (lambda d: d.update(items=[]), "at least one item"),
        ],
    )
    def test_a_bad_manifest_is_refused_naming_the_file(self, tmp_path, change, said):
        make_set(tmp_path / "set")
        rewrite(tmp_path / "set", change)
        with pytest.raises(ConfigError) as refused:
            load_image_set(tmp_path / "set")
        assert "imageset.yaml" in str(refused.value) and said in str(refused.value)

    def test_a_file_that_is_not_an_8_bit_image_is_refused(self, tmp_path):
        from PIL import Image

        loaded = make_set(tmp_path / "set")
        path = loaded.path("a-gabor")
        Image.fromarray(np.zeros((32, 32, 4), np.uint8)).save(path)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        rewrite(tmp_path / "set", lambda d: d["items"][1].update(sha256=digest))
        with pytest.raises(ConfigError, match="8-bit greyscale"):
            load_image_set(tmp_path / "set")

    def test_a_hand_written_manifest_needs_no_preparation_record(self, tmp_path):
        make_set(tmp_path / "set")

        def strip(data):
            data.pop("preparation")
            data.pop("statistics")
            for item in data["items"]:
                item.pop("statistics")
                item.pop("preparation")

        rewrite(tmp_path / "set", strip)
        loaded = load_image_set(tmp_path / "set")
        assert loaded.manifest.preparation is None and loaded.encoding_gamma == 1.0


class TestCodes:
    def test_codes_are_the_positions_of_the_sorted_ids_from_one(self):
        assert item_codes(["b", "a", "c:1", "B"]) == {"B": 1, "a": 2, "b": 3, "c:1": 4}

    def test_zero_is_never_assigned(self):
        assert 0 not in item_codes(["only"]).values()

    def test_a_set_codes_its_ids_whatever_the_manifest_order(self, tmp_path):
        assert make_set(tmp_path / "set").codes() == {"a-gabor": 1, "b-walsh": 2}

    def test_an_id_given_twice_is_one_item(self):
        assert item_codes(["b", "a", "b"]) == {"a": 1, "b": 2}

    @pytest.mark.parametrize("ids", [["a b"], [""], [3]])
    def test_what_is_not_an_id_is_refused(self, ids):
        with pytest.raises(ConfigError, match="letters, digits"):
            item_codes(ids)

    def test_a_sessions_codes_run_over_its_sets_together(self, tmp_path):
        first = make_set(tmp_path / "one", name="one", ids=("m-walsh", "a-gabor"))
        second = make_set(tmp_path / "two", name="two", ids=("c-walsh",))
        codes = session_item_codes([first, second])
        assert codes == {"a-gabor": 1, "c-walsh": 2, "m-walsh": 3}
        # The mapping the record holds is this one, whatever order the sets
        # were declared in.
        assert image_sets_record([second, first], NOT_APPLIED)["codes"] == codes
        assert first.codes() == {"a-gabor": 1, "m-walsh": 2}


class TestLuminance:
    def test_only_a_stored_gamma_with_linear_files_claims_luminance(self):
        assert luminance_basis(APPLIED, 1.0)["claimed"] is True
        assert luminance_basis(APPLIED, 1.0)["basis"] == "gamma_file"
        for record, gamma, basis in (
            (NOT_APPLIED, 1.0, "none"),
            (None, 1.0, "none"),
            (NOT_APPLIED, 2.2, "set_encoding_assumed"),
            (APPLIED, 2.2, "double_correction"),
        ):
            result = luminance_basis(record, gamma)
            assert result["claimed"] is False and result["basis"] == basis

    def test_no_gamma_says_the_values_are_not_luminance(self):
        statement = luminance_basis(NOT_APPLIED, 1.0)["statement"]
        assert "no stored gamma" in statement and "not claimed as luminance" in statement


class TestSessionRecord:
    def test_the_record_names_the_set_its_items_their_codes_and_the_gamma(self, tmp_path):
        image_set = make_set(tmp_path / "set")
        record = image_sets_record([image_set], APPLIED)
        assert record["gamma"] == APPLIED
        assert record["codes"] == {"a-gabor": 1, "b-walsh": 2}
        (entry,) = record["sets"]
        assert entry["name"] == "pair" and entry["version"] == "1"
        assert entry["manifest_sha256"] == image_set.manifest_sha256
        assert entry["targets"] == {"mean": 0.5, "rms_contrast": 0.2, "canvas_px": 32}
        assert entry["luminance"]["claimed"] is True
        assert entry["items"] == [
            {
                "item": "b-walsh",
                "code": 2,
                "class": "walsh",
                "sha256": image_set.item("b-walsh").sha256,
            },
            {
                "item": "a-gabor",
                "code": 1,
                "class": "gabor",
                "sha256": image_set.item("a-gabor").sha256,
            },
        ]

    SCREEN_ARGS = dict(width_px=400, height_px=300, px_per_deg=10.0)

    def stimulus(self, image_set, size_dva):
        from alhazen.display.screen import Screen
        from alhazen.stimuli.image import SimulatedImageStimulus

        return SimulatedImageStimulus(
            Screen(**self.SCREEN_ARGS), image_set, size_dva, item="a-gabor", resample="allow"
        )

    def test_how_stimuli_used_a_set_is_a_separate_answer_from_luminance(self, tmp_path):
        image_set = make_set(tmp_path / "set")
        record = image_sets_record([image_set], APPLIED)
        (entry,) = record["sets"]
        # Built before any stimulus: luminance is known, the usage is not.
        assert entry["luminance"]["claimed"] is True
        assert entry["image_stimuli"] == [] and entry["statistics_apply"] == "no_draw_calls"
        assert "one file pixel per screen pixel" in entry["statistics_scope"]
        assert "not evidence of a flip" in entry["usage_scope"]

        native = self.stimulus(image_set, None)
        self.stimulus(image_set, 3.2)  # the same geometry again
        (entry,) = with_image_stimuli(record, [image_set])["sets"]
        assert entry["image_stimuli"] == [
            {
                "native_px": [32, 32],
                "size_px": [32, 32],
                "size_dva": 3.2,
                "scale": 1.0,
                "resampled": False,
                "constructed": 2,
                "draw_calls": 0,
            }
        ]
        # Constructed is not drawn: nothing is said of the statistics yet.
        assert entry["statistics_apply"] == "no_draw_calls"

        for _ in range(3):
            native.draw()
        (entry,) = with_image_stimuli(record, [image_set])["sets"]
        assert entry["image_stimuli"][0]["draw_calls"] == 3
        assert entry["statistics_apply"] == "as_prepared"

        small = self.stimulus(image_set, 1.6)
        (entry,) = with_image_stimuli(record, [image_set])["sets"]
        assert [u["resampled"] for u in entry["image_stimuli"]] == [False, True]
        assert entry["image_stimuli"][1]["size_px"] == [16, 16]
        assert entry["image_stimuli"][1]["scale"] == 0.5
        # A resampled stimulus that made no draw call changes nothing.
        assert entry["statistics_apply"] == "as_prepared"
        small.draw()
        (entry,) = with_image_stimuli(record, [image_set])["sets"]
        # Luminance through the gamma is still claimed; the statistics do
        # not apply to everything that was drawn.
        assert entry["luminance"]["claimed"] is True
        assert entry["statistics_apply"] == "resampled"
        # The record handed in is not changed.
        assert record["sets"][0]["image_stimuli"] == []

    def test_a_set_reused_by_a_second_session_starts_clean(self, tmp_path):
        image_set = make_set(tmp_path / "set")
        first = image_sets_record([image_set], APPLIED)
        resampled = self.stimulus(image_set, 1.6)
        resampled.draw()
        assert with_image_stimuli(first, [image_set])["sets"][0]["statistics_apply"] == "resampled"

        second = image_sets_record([image_set], APPLIED)
        assert image_set.image_stimuli() == []
        (entry,) = with_image_stimuli(second, [image_set])["sets"]
        assert entry["image_stimuli"] == [] and entry["statistics_apply"] == "no_draw_calls"
        native = self.stimulus(image_set, None)
        native.draw()
        (entry,) = with_image_stimuli(second, [image_set])["sets"]
        assert [u["size_px"] for u in entry["image_stimuli"]] == [[32, 32]]
        assert entry["statistics_apply"] == "as_prepared"

    def test_a_stimulus_kept_from_an_earlier_session_is_counted_in_the_new_one(self, tmp_path):
        image_set = make_set(tmp_path / "set")
        image_sets_record([image_set], APPLIED)
        kept = self.stimulus(image_set, 1.6)
        kept.draw()
        second = image_sets_record([image_set], APPLIED)
        kept.draw()
        kept.draw()
        (entry,) = with_image_stimuli(second, [image_set])["sets"]
        (usage,) = entry["image_stimuli"]
        # Not constructed in this session, and only this session's draws.
        assert usage["constructed"] == 0 and usage["draw_calls"] == 2
        assert usage["resampled"] is True and entry["statistics_apply"] == "resampled"
        assert kept.draw_count == 3

    def test_codes_run_over_every_declared_set_together(self, tmp_path):
        first = make_set(tmp_path / "one", name="one", ids=("m-walsh", "a-gabor"))
        second = make_set(tmp_path / "two", name="two", ids=("c-walsh",))
        record = image_sets_record([first, second], NOT_APPLIED)
        assert record["codes"] == {"a-gabor": 1, "c-walsh": 2, "m-walsh": 3}
        assert [entry["name"] for entry in record["sets"]] == ["one", "two"]

    def test_an_id_two_sets_share_is_refused(self, tmp_path):
        first = make_set(tmp_path / "one", name="one")
        second = make_set(tmp_path / "two", name="two")
        with pytest.raises(ConfigError, match="is in image sets 'one' and 'two'"):
            image_sets_record([first, second], NOT_APPLIED)

    def test_something_that_is_not_a_set_is_refused(self):
        with pytest.raises(ConfigError, match="ImageSet objects"):
            image_sets_record(["a-folder"], NOT_APPLIED)

    def test_no_gamma_is_a_warning_in_the_log_and_a_gamma_is_not(self, tmp_path, caplog):
        image_set = make_set(tmp_path / "set")
        with caplog.at_level(logging.INFO, logger="alhazen.stimuli.imageset"):
            log_image_sets(image_sets_record([image_set], NOT_APPLIED))
            log_image_sets(image_sets_record([image_set], APPLIED))
            log_image_sets(None)
        warned, informed = caplog.records
        assert warned.levelno == logging.WARNING and "no stored gamma" in warned.getMessage()
        assert image_set.manifest_sha256 in warned.getMessage()
        assert (
            informed.levelno == logging.INFO and "stored gamma was applied" in informed.getMessage()
        )

    def test_a_set_encoded_for_a_gamma_on_a_corrected_rig_is_a_double_correction(self, tmp_path):
        image_set = make_set(tmp_path / "set", encoding_gamma=2.2)
        (entry,) = image_sets_record([image_set], APPLIED)["sets"]
        assert entry["encoding_gamma"] == 2.2
        assert entry["luminance"]["basis"] == "double_correction"
