"""How finely this run's luminance values are encoded, and what is known
about it.

An ordinary window sends each gun 8 bits: 256 codes. A VIEWPixx can be sent
more through two of its video modes, as VPixx's video-mode reference
(pypixxlib's VideoFeatures.setVideoMode) describes them:

- **M16**: the DVI red and green bytes of a pixel are concatenated into one
  16-bit value sent to all three guns (greyscale only).
- **C48**: the red, green and blue bytes of an even/odd pixel pair are
  concatenated into 16-bit values per gun, at half the horizontal resolution.

Both need the frame written in that byte layout, which VPixx's PsychoPy
shader does (``pypixxlib.shaders.setUpShaderAndWindow(device, window)`` on a
window opened with ``useFBO=True, depthBits=16``, in VPixx's M16 and C48
examples), and both need the graphics card's gamma ramp left at identity: a
ramp that bends the bytes scrambles the value they spell.

A rig asks for one with ``display.high_bit_depth`` (config.models); without
it nothing here runs and the window is the one every session had. What a run
records (``display.bit_depth`` in session.json) keeps these apart:

- ``requested``: the mode the rig asked for, or None.
- ``video_mode``: what the device's mode register read back as.
- ``shader``: which set-up function was called and that it returned. Not
  that it draws correctly: nothing reads that back.
- ``encoded_bits``: the size of the value the device forms from the frame
  in the mode it read back, by VPixx's definition of the mode. None when no
  mode was requested.
- ``effective_bits``: the precision of the light. Always None with the
  reason: it is established with a photometer on the rig (docs/rigs.md) and
  by nothing in this code. The GL framebuffer's depth
  (``display.gl.bits_per_channel``) is not used for it or for anything
  here: it says what the window draws into, not what the cable or the panel
  carries.

The decision this module hides: the arithmetic of which codes a requested
contrast lands on, and the shape of the record. Setting the device's mode is
devices/vpixx.py; the order of the steps is session/high_bit_depth.py.
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

from alhazen.errors import DisplayError

log = logging.getLogger(__name__)

M16 = "M16"
C48 = "C48"
# Bits per gun of the value the device forms in each mode (VPixx's video-mode
# reference, VideoFeatures.setVideoMode).
MODE_BITS = {M16: 16, C48: 16}
# What a mode costs, for the record and the docs.
MODE_NOTES = {
    M16: "greyscale only: one 16-bit value drives all three guns",
    C48: "half the horizontal resolution: two framebuffer pixels make one panel pixel",
}
# The route VPixx's M16 and C48 PsychoPy examples document, called as
# setUpShaderAndWindow(device, window) with pypixxlib's device object.
VENDOR_SHADER = "pypixxlib.shaders:setUpShaderAndWindow"

# What a contrast is checked against when the run did not confirm a mode:
# the 8 bits per gun of an ordinary video signal. An assumption, and every
# result made with it says so.
ASSUMED_BITS = 8

CONFIRMED, NOT_REQUESTED = "confirmed", "not_requested"

EFFECTIVE_UNKNOWN = (
    "unknown: the precision of the light is established with a photometer on the rig "
    "(docs/rigs.md), not by the video mode, the shader or the framebuffer"
)

# What check_contrast computes, in the words every result carries.
CONTRAST_MODEL = (
    "a symmetric modulation about a fixed mean: the two endpoints, mean * (1 - contrast) and "
    "mean * (1 + contrast) as fractions of the drive's range, are each rounded to the nearest "
    "of the 2**bits codes, and the encoded contrast is (high - low) / (high + low) of those "
    "codes. It takes luminance as proportional to the code and says nothing about gamma, "
    "dithering, the shader's own arithmetic or what the panel emits"
)


def contrast_step(bits: int, mean: float = 0.5) -> float:
    """The Michelson contrast of the smallest symmetric modulation ``bits``
    can encode about ``mean`` (a fraction of the drive's range): one code
    above the mean's code and one below it.

    With ``n = 2**bits - 1`` code steps over the range, the mean's code is
    ``mean * n`` and the modulation is one code either side, so::

        step = 1 / (n * mean)

    0.78% for 8 bits at mid-grey, 0.0031% for 16. It is the spacing of the
    contrasts this model can encode when the mean sits on a code, and a
    statement about codes: not a bound on the error of any one request
    (:meth:`OutputPrecision.check_contrast` rounds the request's own
    endpoints), and not a claim that the panel renders the step.
    """
    if bits < 1:
        raise ValueError(f"bits must be at least 1, got {bits}")
    if not 0.0 < mean <= 1.0:
        raise ValueError(f"mean must be in (0, 1], got {mean}")
    return float(1.0 / ((2**bits - 1) * mean))


@dataclass(frozen=True)
class ContrastCheck:
    """One declared contrast and the codes its endpoints round to
    (CONTRAST_MODEL)."""

    requested: float
    mean: float
    bits: int
    # True when ``bits`` is ASSUMED_BITS rather than a mode this run
    # confirmed.
    assumed: bool
    # The codes, of 2**bits - 1, the low and high endpoints round to.
    low_code: int
    high_code: int
    # (high - low) / (high + low) and (high + low) / 2 of those codes, the
    # second as a fraction of the range.
    encoded_contrast: float
    encoded_mean: float
    # |encoded_contrast - requested|.
    error: float
    # False when both endpoints round to the same code although a contrast
    # was asked for, or when the encoded contrast is further than the
    # tolerance, as a fraction of the request, from it.
    representable: bool
    tolerance: float
    model: str = CONTRAST_MODEL

    def as_record(self) -> dict[str, Any]:
        return asdict(self)


# How far, as a fraction of the requested contrast, the encoded one may be
# from it before the request counts as not representable.
CONTRAST_TOLERANCE = 0.05


class OutputPrecision:
    """What a display can say about its encoded values (``display.precision``).

    ``encoded_bits`` is None unless the run confirmed a high-bit-depth mode
    on the device. A task that shows low contrasts declares them
    (``Task.shown_contrasts``) and the session checks each at launch with
    :meth:`check_contrast`; a task may also call it itself.
    """

    def __init__(self, encoded_bits: int | None = None, basis: str | None = None) -> None:
        self.encoded_bits = encoded_bits
        self.basis = basis or (
            "not established: no high-bit-depth mode was requested, and the framebuffer's depth "
            "is not evidence of what the panel is sent"
        )
        self._warned: set[tuple[float, float]] = set()

    def check_contrast(
        self,
        contrast: float,
        mean: float = 0.5,
        *,
        tolerance: float = CONTRAST_TOLERANCE,
    ) -> ContrastCheck:
        """Round the endpoints of a Michelson ``contrast`` about ``mean`` (a
        fraction of the drive's range) to this output's codes and compare
        the contrast they encode with the one asked for (CONTRAST_MODEL).
        Warns, once per contrast and mean, when the request is not
        representable. Nothing is changed: the caller decides what to do.
        """
        if not 0.0 <= contrast <= 1.0:
            raise ValueError(f"a Michelson contrast is between 0 and 1, got {contrast}")
        if not 0.0 < mean <= 1.0:
            raise ValueError(f"mean must be in (0, 1], got {mean}")
        if mean * (1.0 + contrast) > 1.0 + 1e-12:
            raise ValueError(
                f"a contrast of {contrast} about a mean of {mean} needs a high endpoint of "
                f"{mean * (1 + contrast):.6g}, beyond the drive's range"
            )
        assumed = self.encoded_bits is None
        bits = ASSUMED_BITS if self.encoded_bits is None else self.encoded_bits
        levels = 2**bits - 1
        low = round(mean * (1.0 - contrast) * levels)
        high = min(levels, round(mean * (1.0 + contrast) * levels))
        encoded = (high - low) / (high + low) if high + low else 0.0
        error = abs(encoded - contrast)
        representable = contrast == 0.0 or (high > low and error <= tolerance * contrast)
        check = ContrastCheck(
            requested=contrast,
            mean=mean,
            bits=bits,
            assumed=assumed,
            low_code=low,
            high_code=high,
            encoded_contrast=encoded,
            encoded_mean=(high + low) / (2 * levels),
            error=error,
            representable=representable,
            tolerance=tolerance,
        )
        key = (contrast, mean)
        if not representable and key not in self._warned:
            self._warned.add(key)
            log.warning(
                "a contrast of %.6g%% about a mean of %.3g cannot be encoded as asked in %d "
                "bits%s: its endpoints round to codes %d and %d of %d, which encode %.6g%% "
                "(more than %.3g%% of the request away). The smallest symmetric step there is "
                "1 / ((2**%d - 1) * mean) = %.6g%%. This is arithmetic on codes for a symmetric "
                "modulation about a fixed mean, not a measurement (display/bit_depth.py)",
                100 * contrast,
                mean,
                bits,
                " (assumed: no high-bit-depth mode was confirmed for this run)" if assumed else "",
                low,
                high,
                levels,
                100 * encoded,
                100 * tolerance,
                bits,
                100 * contrast_step(bits, mean),
            )
        return check


def resolve_entry(entry: str, what: str) -> Callable[..., Any]:
    """The callable a ``module:function`` entry names, or a DisplayError
    saying what could not be found."""
    module_name, _, attribute = entry.partition(":")
    try:
        module = importlib.import_module(module_name)
    except Exception as error:
        raise DisplayError(
            f"{what} {entry!r} cannot be used: importing {module_name} failed "
            f"({type(error).__name__}: {error})"
        ) from error
    target = getattr(module, attribute, None)
    if not callable(target):
        raise DisplayError(
            f"{what} {entry!r} cannot be used: {module_name} has no callable {attribute!r}"
        )
    return target


def not_requested_record() -> dict[str, Any]:
    """``display.bit_depth`` for a run that asked for no special mode."""
    why = "no high-bit-depth mode was requested (display.high_bit_depth)"
    return {
        "requested": None,
        "video_mode": {"state": NOT_REQUESTED, "how": why},
        "shader": {"state": NOT_REQUESTED, "how": why},
        "encoded_bits": None,
        "encoded_bits_how": (
            "not established: the window is an ordinary one, and the framebuffer's depth is "
            "not evidence of what the panel is sent"
        ),
        "effective_bits": None,
        "effective_bits_how": EFFECTIVE_UNKNOWN,
    }


def requested_record(
    mode: str,
    *,
    device: str,
    video_mode: dict[str, Any],
    shader: dict[str, Any],
    window: dict[str, Any] | None,
    gamma_ramp: str,
) -> dict[str, Any]:
    """``display.bit_depth`` for a run whose mode was set up. ``video_mode``
    is what devices/vpixx.py read back, ``shader`` what was called and what
    is not known about it, ``window`` what PsychoPy reported."""
    bits = MODE_BITS[mode]
    return {
        "requested": mode,
        "device": device,
        "video_mode": video_mode,
        "shader": shader,
        "window": window,
        "encoded_bits": bits,
        "encoded_bits_how": (
            f"{mode} read back from the {device}: VPixx defines the value the device forms "
            f"in that mode as {bits} bits per gun. That the frame carries such values depends "
            "on the shader, which is not read back"
        ),
        "effective_bits": None,
        "effective_bits_how": EFFECTIVE_UNKNOWN,
        "note": MODE_NOTES[mode],
        "gamma_ramp": gamma_ramp,
    }


def declared_contrast_records(precision: OutputPrecision, declared: Any) -> list[dict[str, Any]]:
    """Check each (contrast, mean) a task declared (``Task.shown_contrasts``)
    and return the results for session.json. A malformed declaration is a
    DisplayError naming it: a task that declares contrasts wants them
    checked."""
    records = []
    for item in declared:
        try:
            contrast, mean = item
            check = precision.check_contrast(float(contrast), float(mean))
        except (TypeError, ValueError) as error:
            raise DisplayError(
                f"the task's shown_contrasts() entry {item!r} cannot be checked: {error}. "
                "Each entry is (Michelson contrast, mean as a fraction of the display's range)"
            ) from error
        records.append(check.as_record())
    return records
