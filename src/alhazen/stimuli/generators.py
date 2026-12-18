"""Synthetic images for the image-set pipeline: a Gabor and Walsh patterns.

Plain functions that return a picture as a float array in display-linear
units, 0 (the bottom of the luminance range) to 1 (the top), row 0 at the
top: what :func:`alhazen.stimuli.imageprep.prepare_image` takes. Nothing
here reads a file, a clock or a random generator, so the same arguments give
the same array on every machine.

Geometry is given the way a stimulus is specified, in degrees, together
with the number of pixels the image has across: ``size_dva`` is the angle
the image's full width is shown at, so ``size_px / size_dva`` is the
image's own pixels per degree. Shown at another size (``ImageStimulus``'s
``size_dva``) the spatial frequency scales with it.
"""

from __future__ import annotations

import math

import numpy as np

from alhazen.errors import ConfigError


def _positive_int(value: object, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)) or value < 1:
        raise ConfigError(f"{what} must be a whole number of at least 1, got {value!r}")
    return int(value)


def gabor(
    size_px: int,
    size_dva: float,
    *,
    orientation_deg: float = 0.0,
    spatial_frequency_cpd: float = 1.0,
    sigma_dva: float | None = None,
    phase_deg: float = 0.0,
    contrast: float = 1.0,
    mean: float = 0.5,
) -> np.ndarray:
    """A Gabor patch: ``(size_px, size_px)`` floats, ``mean * (1 + contrast
    * envelope * carrier)``.

    - ``size_dva``: the angle the image's full width stands for, so one
      pixel is ``size_dva / size_px`` degrees.
    - ``orientation_deg``: the orientation of the bars, counter-clockwise
      from vertical as seen on the screen (0: vertical bars, 90:
      horizontal).
    - ``spatial_frequency_cpd``: cycles per degree along the direction the
      luminance changes in.
    - ``sigma_dva``: the standard deviation of the circular Gaussian
      envelope, default ``size_dva / 6`` (the edge of the image is three
      sigma out).
    - ``phase_deg``: the carrier is ``cos(2 pi f u + phase)`` with ``u``
      measured from the centre of the image, so 0 puts a bright bar on the
      centre and 90 an edge.
    - ``contrast``: the Michelson contrast of the carrier at the envelope's
      peak, 0 to 1; ``mean``: the level it modulates about.

    The centre of the image is the point between its middle pixels (pixel
    centres sit at half-integers), so an even-sized Gabor is symmetric.
    """
    n = _positive_int(size_px, "a Gabor's size_px")
    if not size_dva > 0:
        raise ConfigError(f"a Gabor's size_dva must be above 0, got {size_dva!r}")
    if not spatial_frequency_cpd > 0:
        raise ConfigError(
            f"a Gabor's spatial_frequency_cpd must be above 0, got {spatial_frequency_cpd!r}"
        )
    sigma = size_dva / 6.0 if sigma_dva is None else sigma_dva
    if not sigma > 0:
        raise ConfigError(f"a Gabor's sigma_dva must be above 0, got {sigma!r}")
    if not 0.0 <= contrast <= 1.0:
        raise ConfigError(f"a Gabor's contrast is 0 to 1, got {contrast!r}")
    if not 0.0 < mean <= 1.0 or mean * (1.0 + contrast) > 1.0 + 1e-12:
        raise ConfigError(
            f"a Gabor of contrast {contrast!r} about mean {mean!r} leaves 0..1: "
            "mean * (1 + contrast) must be at most 1"
        )
    nyquist = n / size_dva / 2.0
    if spatial_frequency_cpd > nyquist:
        raise ConfigError(
            f"{spatial_frequency_cpd!r} cycles per degree cannot be drawn on {n} px across "
            f"{size_dva!r} degrees: the most this grid holds is {nyquist:g} (two pixels per cycle)"
        )
    deg_per_px = size_dva / n
    offsets = (np.arange(n) + 0.5 - n / 2.0) * deg_per_px
    x = offsets[np.newaxis, :]
    # Row 0 is the top of the image and y grows up on the screen.
    y = -offsets[:, np.newaxis]
    theta = math.radians(orientation_deg)
    along = x * math.cos(theta) + y * math.sin(theta)
    carrier = np.cos(2.0 * math.pi * spatial_frequency_cpd * along + math.radians(phase_deg))
    envelope = np.exp(-(x * x + y * y) / (2.0 * sigma * sigma))
    return np.asarray(mean * (1.0 + contrast * envelope * carrier), dtype=np.float64)


def hadamard_matrix(n: int) -> np.ndarray:
    """The ``n`` by ``n`` Hadamard matrix in natural (Sylvester) order, +1
    and -1 as int8. ``n`` is a power of two."""
    size = _positive_int(n, "a Hadamard matrix's n")
    if size & (size - 1):
        raise ConfigError(f"a Hadamard matrix's n is a power of two, got {size}")
    # Annotated: numpy 2.2's stubs (the last for Python 3.10) type np.block's result
    # less precisely than np.ones', and mypy would refuse the reassignment.
    matrix: np.ndarray = np.ones((1, 1), dtype=np.int8)
    while matrix.shape[0] < size:
        matrix = np.block([[matrix, matrix], [matrix, -matrix]])
    return matrix


def walsh_matrix(n: int) -> np.ndarray:
    """The Hadamard matrix's rows in sequency order: row ``k`` changes sign
    ``k`` times along its length (row 0 is constant, row ``n - 1``
    alternates at every element). +1 and -1 as int8."""
    hadamard = hadamard_matrix(n)
    changes = np.count_nonzero(np.diff(hadamard, axis=1), axis=1)
    # Each number of sign changes from 0 to n - 1 occurs exactly once among
    # the rows, so sorting by it is the sequency order and has no ties.
    return np.asarray(hadamard[np.argsort(changes, kind="stable")], dtype=np.int8)


def walsh_pattern(
    n: int,
    sequency_x: int,
    sequency_y: int,
    size_px: int | None = None,
    *,
    low: float = 0.0,
    high: float = 1.0,
) -> np.ndarray:
    """A two-dimensional Walsh (sequency-ordered Hadamard) pattern on an
    ``n`` by ``n`` grid: cell ``(row, column)`` is ``high`` where
    ``walsh[sequency_y][row] * walsh[sequency_x][column]`` is +1 and ``low``
    where it is -1.

    ``sequency_x`` is the number of sign changes from left to right and
    ``sequency_y`` from top to bottom, each 0 to ``n - 1``; ``(0, 0)`` is
    the uniform field. ``size_px`` is the image's side, a whole multiple of
    ``n`` so that every cell is the same whole number of pixels (default
    ``n``: one pixel per cell).
    """
    walsh = walsh_matrix(n)
    grid = walsh.shape[0]
    for name, value in (("sequency_x", sequency_x), ("sequency_y", sequency_y)):
        if isinstance(value, bool) or not isinstance(value, (int, np.integer)):
            raise ConfigError(f"a Walsh pattern's {name} is a whole number, got {value!r}")
        if not 0 <= value < grid:
            raise ConfigError(
                f"a Walsh pattern's {name} is 0 to {grid - 1} on a {grid} by {grid} grid, "
                f"got {value!r}"
            )
    side = grid if size_px is None else _positive_int(size_px, "a Walsh pattern's size_px")
    if side % grid:
        raise ConfigError(
            f"a Walsh pattern of {grid} cells needs a size_px that is a whole multiple of "
            f"{grid}, got {side}: cells of unequal width are another pattern"
        )
    if not 0.0 <= low <= 1.0 or not 0.0 <= high <= 1.0:
        raise ConfigError(f"a Walsh pattern's low and high are 0 to 1, got {low!r} and {high!r}")
    signs = np.outer(walsh[int(sequency_y)], walsh[int(sequency_x)])
    cells = np.where(signs > 0, float(high), float(low))
    block = side // grid
    return np.asarray(np.kron(cells, np.ones((block, block))), dtype=np.float64)
