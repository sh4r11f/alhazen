"""The figure theme: a journal's sizes, editable text, and no global state."""

from __future__ import annotations

from pathlib import Path

import matplotlib
import pytest

from alhazen.plotting import theme


def _draw(stem: Path) -> list[Path]:
    with theme.context():
        fig, ax = theme.figure("single", height_mm=55)
        ax.plot([0, 1, 2], [0.1, 0.4, 0.2], marker="o", label="up")
        theme.zero_line(ax)
        ax.set_xlabel("Contrast")
        ax.set_ylabel("Signed bias (°)")
        ax.legend()
        return theme.save(fig, stem)


def test_a_figure_is_a_column_wide():
    with theme.context():
        single, _ = theme.figure("single", height_mm=60)
        double, axes = theme.figure("double", height_mm=80, ncols=3)
    assert single.get_size_inches() * theme.MM_PER_INCH == pytest.approx((89.0, 60.0))
    assert double.get_size_inches() * theme.MM_PER_INCH == pytest.approx((183.0, 80.0))
    assert len(axes) == 3


@pytest.mark.parametrize(("width", "height"), [(200.0, 50.0), ("single", 300.0), (0.0, 50.0)])
def test_a_figure_larger_than_a_page_is_refused(width, height):
    with pytest.raises(ValueError, match="at most"):
        theme.figure_size_in(width, height)


def test_the_text_is_within_a_journals_sizes():
    style = theme.rc()
    sizes = [style[key] for key in ("font.size", "axes.titlesize", "xtick.labelsize")]
    assert all(5.0 <= size <= 7.0 for size in sizes)
    assert theme.SMALL_PT >= 5.0
    assert style["axes.spines.top"] is False and style["axes.spines.right"] is False


def test_the_style_does_not_outlive_its_context():
    before = dict(matplotlib.rcParams)
    with theme.context():
        assert matplotlib.rcParams["font.size"] == theme.FONT_PT
        theme.figure()
    assert dict(matplotlib.rcParams) == before


def test_a_figure_is_saved_as_vector_with_its_text_and_as_a_600_dpi_png(tmp_path: Path):
    from PIL import Image

    written = _draw(tmp_path / "figures" / "bias")
    assert [p.name for p in written] == ["bias.pdf", "bias.svg", "bias.png"]
    svg = written[1].read_text(encoding="utf-8")
    # Text is text, not outlines: a label can still be edited or searched.
    assert "<text" in svg and "Signed bias" in svg
    # The font itself is embedded (type 42), never type 3 drawings of glyphs.
    pdf = written[0].read_bytes()
    assert b"/Type3" not in pdf and b"/FontFile2" in pdf
    with Image.open(written[2]) as image:
        assert image.size[0] == pytest.approx(89.0 / theme.MM_PER_INCH * theme.PNG_DPI, abs=2)


def test_the_same_figure_is_the_same_file(tmp_path: Path):
    first = [p.read_bytes() for p in _draw(tmp_path / "a")]
    second = [p.read_bytes() for p in _draw(tmp_path / "b")]
    assert first == second


def test_only_known_formats_are_written(tmp_path: Path):
    with theme.context():
        fig, _ = theme.figure()
        with pytest.raises(ValueError, match="pdf, svg, png"):
            theme.save(fig, tmp_path / "x", formats=("tiff",))
        assert [p.suffix for p in theme.save(fig, tmp_path / "x", formats=("svg",))] == [".svg"]


def test_the_palette_is_okabe_and_itos():
    assert theme.PALETTE["blue"] == "#0072B2" and theme.PALETTE["vermillion"] == "#D55E00"
    assert len(set(theme.CYCLE)) == len(theme.CYCLE) == 8


def test_the_live_monitors_page_draws_with_the_same_colours():
    import re
    from importlib import resources

    css = resources.files("alhazen.live_monitor").joinpath("assets/live_monitor.css").read_text()
    light = css[: css.index("prefers-color-scheme: dark")]
    page = {
        name: value.upper() for name, value in re.findall(r"--([\w-]+):\s*(#[0-9a-fA-F]{6})", light)
    }
    assert [page[f"series-{i}"] for i in (1, 2, 3)] == list(theme.CYCLE[:3])
    assert [page[f"ramp-{i}"] for i in range(1, 6)] == list(theme.RAMP)
    assert page["surface"] == "#FFFFFF"


def test_the_bundled_font_is_found_and_set_before_the_last_resort():
    from matplotlib import font_manager

    theme.register_fonts()
    theme.register_fonts()  # safe to call again
    found = Path(font_manager.findfont(theme.BUNDLED_FONT, fallback_to_default=False))
    assert found.name.startswith("LiberationSans")
    families = list(theme.FONT_FAMILIES)
    assert families.index(theme.BUNDLED_FONT) < families.index("DejaVu Sans")
    assert (theme.FONTS_DIR / "LICENSE-LiberationSans.txt").is_file()
    assert {path.name for path in theme.FONTS_DIR.glob("*.ttf")} == {
        "LiberationSans-Regular.ttf",
        "LiberationSans-Bold.ttf",
        "LiberationSans-Italic.ttf",
        "LiberationSans-BoldItalic.ttf",
    }


def test_a_figure_is_not_set_in_the_last_resort_font():
    from matplotlib import font_manager

    with theme.context():
        chosen = Path(
            font_manager.findfont(font_manager.FontProperties(family=["sans-serif"]))
        ).name
    assert not chosen.startswith("DejaVu")
