"""``alhazen stimuli prepare`` and ``alhazen stimuli check``."""

from __future__ import annotations

import numpy as np
import pytest
import yaml

from alhazen.cli.main import main
from alhazen.stimuli.imageset import load_image_set

RIG = """
monitor:
  width_px: 1920
  height_px: 1080
  width_cm: 60.0
  distance_cm: 60.0
  refresh_rate_hz: 60.0
display:
  backend: simulated
data_root: data
"""


@pytest.fixture
def sources(tmp_path):
    from PIL import Image

    folder = tmp_path / "sources"
    (folder / "textures").mkdir(parents=True)
    rng = np.random.default_rng(5)
    # Mid-range noise fits a moderate contrast; a black and white edge has
    # room for more.
    Image.fromarray((90 + 60 * rng.random((60, 80, 3))).astype(np.uint8)).save(
        folder / "textures" / "noise.png"
    )
    edge = np.zeros((64, 64), np.uint8)
    edge[:, 32:] = 255
    Image.fromarray(edge).save(folder / "edge.png")
    return folder


def prepare(sources, out, *extra):
    return main(
        [
            "stimuli",
            "prepare",
            str(sources),
            "--out",
            str(out),
            "--source",
            "made for a test",
            "--licence",
            "CC0-1.0",
            "--canvas-px",
            "64",
            *extra,
        ]
    )


class TestPrepare:
    def test_it_writes_a_set_that_loads_and_checks(self, sources, tmp_path, capsys):
        out = tmp_path / "set"
        assert prepare(sources, out, "--name", "textures", "--set-version", "3") == 0
        printed = capsys.readouterr().out
        assert "textures 3: 2 item(s) of 64 px written" in printed
        loaded = load_image_set(out)
        assert loaded.ids == ("edge", "textures/noise")
        assert loaded.item("textures/noise").class_ == "textures"
        assert loaded.manifest_sha256 in printed
        assert main(["stimuli", "check", str(out)]) == 0
        table = capsys.readouterr().out
        assert "textures/noise" in table and "within tolerance" in table
        assert "spread of mean across 2 items" in table

    def test_an_item_that_would_clip_stops_it_with_the_numbers(self, sources, tmp_path, capsys):
        out = tmp_path / "set"
        assert prepare(sources, out, "--rms-contrast", "0.6") == 1
        captured = capsys.readouterr()
        assert "REJECTED textures/noise" in captured.out
        assert "largest contrast that fits without clipping is" in captured.out
        assert "NOTHING WRITTEN: 1 of 2 item(s)" in captured.err
        assert not out.exists()

    def test_lowering_the_contrast_is_an_explicit_option(self, sources, tmp_path, capsys):
        out = tmp_path / "set"
        assert prepare(sources, out, "--rms-contrast", "0.6", "--on-clip", "lower-contrast") == 0
        assert "LOWERED  textures/noise" in capsys.readouterr().out
        lowered = load_image_set(out).item("textures/noise").preparation
        assert lowered.contrast_lowered and lowered.achieved_rms_contrast < 0.6
        # check holds the lowered item to what was recorded, and marks it.
        assert main(["stimuli", "check", str(out)]) == 0
        assert "contrast lowered" in capsys.readouterr().out

    def test_dropping_is_an_explicit_option_too(self, sources, tmp_path, capsys):
        out = tmp_path / "set"
        assert prepare(sources, out, "--rms-contrast", "0.6", "--drop-rejected") == 0
        assert "1 item(s) rejected and recorded in the manifest" in capsys.readouterr().out
        assert load_image_set(out).ids == ("edge",)
        assert load_image_set(out).manifest.rejected[0].id == "textures/noise"

    def test_a_directory_needs_a_source_and_a_licence(self, sources, tmp_path, capsys):
        code = main(["stimuli", "prepare", str(sources), "--out", str(tmp_path / "set")])
        assert code == 1
        assert "CANNOT PREPARE" in capsys.readouterr().err

    def test_the_canvas_can_be_the_size_the_set_is_drawn_at(self, sources, tmp_path):
        rig = tmp_path / "rig.yaml"
        rig.write_text(RIG)
        out = tmp_path / "set"
        code = main(
            [
                "stimuli",
                "prepare",
                str(sources),
                "--out",
                str(out),
                "--source",
                "made for a test",
                "--licence",
                "CC0-1.0",
                "--rig",
                str(rig),
                "--size-dva",
                "2",
            ]
        )
        assert code == 0
        # 32 px/cm at 60 cm: 33.5 px per degree, so 2 degrees is 67 px.
        assert load_image_set(out).manifest.preparation.canvas_px == 67

    def test_colour_and_an_aperture(self, sources, tmp_path):
        out = tmp_path / "set"
        assert prepare(sources, out, "--colour", "--aperture", "circle") == 0
        loaded = load_image_set(out)
        assert loaded.read("edge").shape == (64, 64, 3)
        assert loaded.manifest.preparation.aperture == "circle"


class TestCheck:
    def test_it_fails_when_an_item_deviates_beyond_tolerance(self, sources, tmp_path, capsys):
        out = tmp_path / "set"
        prepare(sources, out)
        capsys.readouterr()
        assert main(["stimuli", "check", str(out), "--contrast-tolerance", "0.000001"]) == 1
        captured = capsys.readouterr()
        assert "FAIL " in captured.err and "beyond tolerance" in captured.err

    def test_it_fails_a_set_whose_targets_were_edited(self, sources, tmp_path, capsys):
        out = tmp_path / "set"
        prepare(sources, out)
        manifest = yaml.safe_load((out / "imageset.yaml").read_text())
        manifest["preparation"]["target_mean"] = 0.4
        (out / "imageset.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False))
        capsys.readouterr()
        assert main(["stimuli", "check", str(out)]) == 1
        assert "from the target 0.4" in capsys.readouterr().err

    def test_a_changed_file_is_refused(self, sources, tmp_path, capsys):
        out = tmp_path / "set"
        prepare(sources, out)
        (out / "images" / "edge.png").write_bytes(b"not the picture")
        capsys.readouterr()
        assert main(["stimuli", "check", str(out)]) == 1
        assert "is not the file the manifest describes" in capsys.readouterr().err

    def test_a_rig_with_no_stored_gamma_is_reported(self, sources, tmp_path, capsys):
        out = tmp_path / "set"
        prepare(sources, out)
        rig = tmp_path / "rig.yaml"
        rig.write_text(RIG)
        capsys.readouterr()
        assert main(["stimuli", "check", str(out), "--rig", str(rig)]) == 0
        printed = capsys.readouterr().out
        assert "rig rig.yaml: no stored gamma" in printed
        assert "NOT LUMINANCE: no stored gamma was applied" in printed

    def test_a_rig_with_a_stored_gamma_is_reported_as_luminance(self, sources, tmp_path, capsys):
        out = tmp_path / "set"
        prepare(sources, out)
        rig = tmp_path / "rig.yaml"
        rig.write_text(RIG)
        (tmp_path / "rig_gamma.yaml").write_text("schema_version: 1\ngamma: 2.2\n")
        capsys.readouterr()
        assert main(["stimuli", "check", str(out), "--rig", str(rig)]) == 0
        printed = capsys.readouterr().out
        assert "stored gamma 2.200 (rig_gamma.yaml), applied by a session" in printed
        assert "LUMINANCE: the rig's stored gamma was applied" in printed
        assert "NOT LUMINANCE" not in printed

    def test_a_set_encoded_for_a_gamma_is_a_double_correction_there(
        self, sources, tmp_path, capsys
    ):
        out = tmp_path / "set"
        prepare(sources, out, "--encoding-gamma", "2.2")
        rig = tmp_path / "rig.yaml"
        rig.write_text(RIG)
        (tmp_path / "rig_gamma.yaml").write_text("schema_version: 1\ngamma: 2.2\n")
        capsys.readouterr()
        assert main(["stimuli", "check", str(out), "--rig", str(rig)]) == 0
        assert "NOT LUMINANCE: the rig's stored gamma was applied AND" in capsys.readouterr().out
