"""One look for every figure alhazen draws, to a journal's figure rules.

The numbers are Nature's (its "Final submission" figure guide), which most
journals' rules fit inside: a figure is 89 mm wide (one column) or 183 mm
(two), at most 247 mm tall; text is a sans-serif between 5 and 7 pt at the
printed size; lines are 0.25 to 1 pt; colour must survive colour-blind
readers; and the file is vector with its text still text.

Nothing here touches matplotlib's global state. A figure is built on
matplotlib's object interface (``Figure`` on an Agg canvas), never through
``pyplot``, so drawing one cannot open a window, change another library's
figures, or disturb the session's display; the style is applied inside
``rc_context`` and gone when the figure is made.

    from alhazen.plotting import theme

    with theme.context():
        fig, ax = theme.figure("single", height_mm=60)
        ax.plot(x, y, color=theme.PALETTE["blue"])
        theme.save(fig, run_dir / "figures" / "reaction_time")   # .pdf .svg .png
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal

MM_PER_INCH = 25.4

# Nature's column widths and tallest figure, in mm.
SINGLE_COLUMN_MM = 89.0
DOUBLE_COLUMN_MM = 183.0
MAX_HEIGHT_MM = 247.0
WIDTHS_MM: dict[str, float] = {"single": SINGLE_COLUMN_MM, "double": DOUBLE_COLUMN_MM}

# Type sizes at the printed size, in pt: within Nature's 5 to 7.
FONT_PT = 6.0
TITLE_PT = 7.0
SMALL_PT = 5.0
# Helvetica or Arial where the machine has one. Where it has neither, which
# is most Linux rigs, Liberation Sans: it ships with alhazen (``fonts/``, SIL
# OFL), and its letters are the widths of Arial's and Helvetica's, so a
# journal that resets the figure in Helvetica moves nothing. DejaVu Sans
# ships with matplotlib and is the last resort.
BUNDLED_FONT = "Liberation Sans"
FONT_FAMILIES: tuple[str, ...] = ("Helvetica", "Arial", BUNDLED_FONT, "DejaVu Sans")
FONTS_DIR = Path(__file__).parent / "fonts"
_fonts_registered = False


def register_fonts() -> None:
    """Make the bundled font known to matplotlib; safe to call again."""
    global _fonts_registered
    if _fonts_registered:
        return
    from matplotlib import font_manager

    known = {font.fname for font in font_manager.fontManager.ttflist}
    for path in sorted(FONTS_DIR.glob("*.ttf")):
        if str(path) not in known:
            font_manager.fontManager.addfont(str(path))
    _fonts_registered = True


AXIS_LINE_PT = 0.5
DATA_LINE_PT = 1.0
MARKER_PT = 3.0
PNG_DPI = 600

# Okabe and Ito's eight colours, distinguishable under the common forms of
# colour blindness. The live monitor's page draws with the same ones.
PALETTE: dict[str, str] = {
    "black": "#000000",
    "blue": "#0072B2",
    "vermillion": "#D55E00",
    "green": "#009E73",
    "orange": "#E69F00",
    "sky": "#56B4E9",
    "purple": "#CC79A7",
    "yellow": "#F0E442",
}
# The order series take colours in: the two most separable first, yellow
# (weak on white) last.
CYCLE: tuple[str, ...] = (
    PALETTE["blue"],
    PALETTE["vermillion"],
    PALETTE["green"],
    PALETTE["orange"],
    PALETTE["purple"],
    PALETTE["sky"],
    PALETTE["black"],
    PALETTE["yellow"],
)
# Ordered levels of one variable (contrast, coherence): one hue, light to
# dark, so more reads as more. The live monitor's page uses the same five.
RAMP: tuple[str, ...] = ("#7FB3DA", "#4A91C9", "#1F6FB2", "#125386", "#0A3A5C")
# Ink that is not data: axes and text, reference lines, and the fill behind
# a mark that carries no value of its own.
INK = "#1A1A1A"
SECONDARY = "#3F4750"
REFERENCE = "#8C8C8C"
MUTED = "#D9D9D9"
# Which outcomes read as good, bad or neither, for a figure that colours by
# outcome.
GOOD = PALETTE["blue"]
BAD = PALETTE["vermillion"]

FORMATS: tuple[str, ...] = ("pdf", "svg", "png")
Width = Literal["single", "double"]


def rc() -> dict[str, Any]:
    """The style as matplotlib rcParams."""
    from cycler import cycler

    return {
        "font.family": "sans-serif",
        "font.sans-serif": list(FONT_FAMILIES),
        "font.size": FONT_PT,
        "axes.titlesize": TITLE_PT,
        "axes.titleweight": "bold",
        "axes.titlelocation": "left",
        "axes.titlepad": 4.0,
        "axes.labelsize": FONT_PT,
        "axes.labelpad": 2.0,
        "xtick.labelsize": FONT_PT,
        "ytick.labelsize": FONT_PT,
        "legend.fontsize": FONT_PT,
        "legend.title_fontsize": FONT_PT,
        "legend.frameon": False,
        "legend.handlelength": 1.2,
        "legend.borderaxespad": 0.2,
        "text.color": INK,
        "axes.labelcolor": INK,
        "axes.edgecolor": INK,
        "xtick.color": INK,
        "ytick.color": INK,
        "axes.linewidth": AXIS_LINE_PT,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.prop_cycle": cycler(color=list(CYCLE)),
        "axes.axisbelow": True,
        "axes.grid": False,
        "xtick.direction": "out",
        "ytick.direction": "out",
        "xtick.major.width": AXIS_LINE_PT,
        "ytick.major.width": AXIS_LINE_PT,
        "xtick.major.size": 2.5,
        "ytick.major.size": 2.5,
        "xtick.major.pad": 2.0,
        "ytick.major.pad": 2.0,
        "lines.linewidth": DATA_LINE_PT,
        "lines.markersize": MARKER_PT,
        "lines.solid_capstyle": "round",
        "patch.linewidth": AXIS_LINE_PT,
        "errorbar.capsize": 0.0,
        "figure.facecolor": "white",
        "axes.facecolor": "white",
        "savefig.facecolor": "white",
        "figure.dpi": 150,
        "savefig.dpi": PNG_DPI,
        # Text stays text: TrueType in the PDF (type 42, editable in
        # Illustrator) and real <text> elements in the SVG.
        "pdf.fonttype": 42,
        "ps.fonttype": 42,
        "svg.fonttype": "none",
        # Fixed ids in the SVG, so the same data gives the same file.
        "svg.hashsalt": "alhazen",
        "mathtext.default": "regular",
    }


@contextmanager
def context() -> Iterator[None]:
    """Apply the style for the figures made inside, and nothing after."""
    import matplotlib

    register_fonts()
    # RcParams, not the plain dict: matplotlib 3.11 types rc_context's keys as
    # the literal rcParams names and 3.10 as str, and RcParams is the one
    # mapping whose key type is right under both.
    with matplotlib.rc_context(matplotlib.RcParams(rc())):
        yield


def figure_size_in(width: Width | float = "single", height_mm: float | None = None) -> tuple:
    """(width, height) in inches for a column width (or a width in mm) and a
    height in mm; the height defaults to three quarters of the width."""
    width_mm = WIDTHS_MM[width] if isinstance(width, str) else float(width)
    if not 0 < width_mm <= DOUBLE_COLUMN_MM:
        raise ValueError(f"a figure is at most {DOUBLE_COLUMN_MM:g} mm wide, got {width_mm:g}")
    tall = width_mm * 0.75 if height_mm is None else float(height_mm)
    if not 0 < tall <= MAX_HEIGHT_MM:
        raise ValueError(f"a figure is at most {MAX_HEIGHT_MM:g} mm tall, got {tall:g}")
    return (width_mm / MM_PER_INCH, tall / MM_PER_INCH)


def figure(
    width: Width | float = "single",
    height_mm: float | None = None,
    *,
    nrows: int = 1,
    ncols: int = 1,
    **subplots: Any,
) -> tuple[Any, Any]:
    """A figure at a journal's size with its axes, on an Agg canvas.

    Call inside :func:`context`. Returns ``(fig, axes)`` as
    ``Figure.subplots`` gives them: one ``Axes`` for a single panel, an array
    otherwise. The layout is constrained, so labels are never cut off at the
    size the figure is printed at.
    """
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    register_fonts()
    fig = Figure(figsize=figure_size_in(width, height_mm), layout="constrained")
    FigureCanvasAgg(fig)
    axes = fig.subplots(nrows, ncols, **subplots)
    return fig, axes


def panel_label(ax: Any, letter: str, lift_pt: float = 12.0) -> None:
    """The bold lower-case letter a multi-panel figure names each panel by."""
    from matplotlib.transforms import ScaledTranslation

    # Level with the title (``lift_pt`` above the axis) and left of the axis,
    # by fixed amounts of paper, not fractions of the panel, so it sits the
    # same on a wide panel and a narrow.
    shift = ScaledTranslation(-18 / 72, lift_pt / 72, ax.figure.dpi_scale_trans)
    ax.text(
        0.0,
        1.0,
        letter,
        transform=ax.transAxes + shift,
        fontsize=TITLE_PT + 1,
        fontweight="bold",
        va="bottom",
        ha="left",
    )


def zero_line(ax: Any, *, axis: Literal["x", "y"] = "y", value: float = 0.0) -> None:
    """A thin reference line, drawn under the data."""
    draw = ax.axhline if axis == "y" else ax.axvline
    draw(value, color=MUTED, linewidth=AXIS_LINE_PT, zorder=0.5)


def save(fig: Any, stem: str | Path, formats: Sequence[str] = FORMATS) -> list[Path]:
    """Write the figure as ``<stem>.pdf``, ``.svg`` and ``.png`` (600 dpi).

    The vector files keep their text as text. Returns the paths written, in
    the order of ``formats``.
    """
    stem = Path(stem)
    stem.parent.mkdir(parents=True, exist_ok=True)
    unknown = sorted(set(formats) - set(FORMATS))
    if unknown:
        raise ValueError(f"a figure is saved as {', '.join(FORMATS)}; got {unknown}")
    written: list[Path] = []
    for extension in formats:
        path = stem.with_name(f"{stem.name}.{extension}")
        options: dict[str, Any] = {"dpi": PNG_DPI} if extension == "png" else {}
        # A fixed creation date and no software stamp, so the same data gives
        # the same file and a rerun does not show up as a change.
        if extension == "pdf":
            options["metadata"] = {"CreationDate": None, "Creator": None, "Producer": None}
        elif extension == "svg":
            options["metadata"] = {"Date": None, "Creator": None}
        elif extension == "png":
            options["metadata"] = {"Software": None}
        fig.savefig(path, format=extension, **options)
        written.append(path)
    return written
