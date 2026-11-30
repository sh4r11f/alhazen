"""Synthetic eye traces with saccades planted at known times.

Nothing here is a recording: the positions are a minimum-jerk step on
Gaussian noise, written the way each device writes its own file, so a test
can ask a reader and a detector for an onset it already knows.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

PX_PER_DEG = 40.0
CENTRE_PX = (960.0, 540.0)


@dataclass(frozen=True)
class Planted:
    """One saccade: when it starts (s from the trace's start), how far it
    goes (deg, along x) and how long it lasts."""

    onset_s: float
    amplitude_deg: float

    @property
    def duration_s(self) -> float:
        # The main sequence, roughly: 2.2 ms per degree on 21 ms.
        return 0.021 + 0.0022 * abs(self.amplitude_deg)


def trace(
    rate_hz: float,
    duration_s: float,
    saccades: Sequence[Planted],
    *,
    noise_deg: float = 0.01,
    seed: int = 0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """``(t_s, x_deg, y_deg)``: the eye rests, jumps at each planted onset
    and rests where it landed."""
    n = int(round(duration_s * rate_hz))
    t = np.arange(n) / rate_hz
    x = np.zeros(n)
    for saccade in saccades:
        tau = np.clip((t - saccade.onset_s) / saccade.duration_s, 0.0, 1.0)
        x += saccade.amplitude_deg * (10 * tau**3 - 15 * tau**4 + 6 * tau**5)
    rng = np.random.default_rng(seed)
    return t, x + rng.normal(0, noise_deg, n), rng.normal(0, noise_deg, n)


def _field(value: float) -> str:
    return "." if np.isnan(value) else f"{value:.1f}"


def write_eyelink_asc(
    path: Path,
    t_s: np.ndarray,
    x_deg: np.ndarray,
    y_deg: np.ndarray,
    *,
    rate_hz: float,
    eyes: tuple[str, ...] = ("left", "right"),
    start_ms: float = 1_000_000.0,
    messages: Sequence[tuple[float, str]] = (),
    parser_saccades: Sequence[tuple[float, float]] = (),
    parser_blinks: Sequence[tuple[float, float]] = (),
    float_time: bool = True,
    right_offset_deg: float = 0.25,
    pupil: str = "AREA",
) -> Path:
    """An ASC as ``edf2asc -ftime`` writes one: the header, a recording block
    with its ``SAMPLES`` line, samples for the eyes recorded, the tracker's
    own ``SSACC``/``ESACC`` and ``SBLINK``/``EBLINK`` events, and messages.

    ``messages``, ``parser_saccades`` and ``parser_blinks`` are in seconds on
    the trace's own time, like ``t_s``.
    """
    names = "\t".join(eye.upper() for eye in eyes)

    def stamp(seconds: float) -> str:
        ms = start_ms + seconds * 1000.0
        return f"{ms:.1f}" if float_time else f"{int(ms)}"

    lines: list[tuple[float, int, str]] = []
    for n, (t, x, y) in enumerate(zip(t_s, x_deg, y_deg, strict=True)):
        fields = [stamp(t)]
        for eye in eyes:
            shift = right_offset_deg if eye == "right" else 0.0
            fields += [
                _field(CENTRE_PX[0] + (x + shift) * PX_PER_DEG),
                _field(CENTRE_PX[1] + y * PX_PER_DEG),
                "0.0" if np.isnan(x) else f"{1200.0 + n % 3:.1f}",
            ]
        lines.append((t, 2, "\t".join([*fields, "....."])))
    for t, text in messages:
        lines.append((t, 1, f"MSG\t{stamp(t)} {text}"))
    for eye in eyes:
        letter = eye[0].upper()
        for start, end in parser_saccades:
            lines.append((start, 0, f"SSACC {letter}  {stamp(start)}"))
            lines.append(
                (
                    end,
                    3,
                    f"ESACC {letter}  {stamp(start)}\t{stamp(end)}\t{(end - start) * 1000:.0f}\t"
                    f"  960.0\t  540.0\t 1280.0\t  540.0\t   8.00\t    400",
                )
            )
        for start, end in parser_blinks:
            lines.append((start, 0, f"SBLINK {letter} {stamp(start)}"))
            lines.append(
                (
                    end,
                    3,
                    f"EBLINK {letter} {stamp(start)}\t{stamp(end)}\t{(end - start) * 1000:.0f}",
                )
            )
    lines.sort(key=lambda line: (line[0], line[1]))
    header = [
        "** CONVERTED FROM synthetic.edf using edfapi 4.2.1 (synthetic fixture)",
        "** TYPE: EDF_FILE BINARY EVENT SAMPLE TAGGED",
        "**",
        "",
        f"START\t{stamp(0.0)} \t{names}\tSAMPLES\tEVENTS",
        "PRESCALER\t1",
        "VPRESCALER\t1",
        f"PUPIL\t{pupil}",
        f"EVENTS\tGAZE\t{names}\tRATE\t{rate_hz:.2f}\tTRACKING\tCR\tFILTER\t2",
        f"SAMPLES\tGAZE\t{names}\tRATE\t{rate_hz:.2f}\tTRACKING\tCR\tFILTER\t2\tINPUT",
    ]
    path.write_text("\n".join([*header, *(line for _, _, line in lines), ""]), encoding="utf-8")
    return path
