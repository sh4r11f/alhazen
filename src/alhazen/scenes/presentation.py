"""How a scene's frames get to the screen, and what that costs and records.

``SceneStimulus`` by default renders the scene on the CPU on every frame,
at the scene time the measured flips add up to. That is unchanged. This
module holds what a task may opt into instead (scientific review 3.5):

- **Frames made before they are shown.** A scene that does not change is
  rendered once for the trial (``frames="static"``); one that does is
  rendered for a fixed schedule of frame times before the trial's timed
  phases start (``frames="prepared"``), and on a real window each frame's
  texture is made then too, so showing one is a draw of a texture that
  already exists.
- **A seed per trial.** :func:`trial_scene_seed` derives one from the
  session seed, the trial index, the attempt and a name, and from nothing
  else, so it can be recomputed from the run's records.
- **A frame-budget check at build time.** :func:`check_frame_budget` times
  the scene's CPU render and compares it with the frame period. What it can
  and cannot say is in :data:`BUDGET_LIMITS`, and travels with every result.

The decision this module hides: the names of the modes, the arithmetic of
the seed and of the budget, and the wording of what the budget does not
establish. Drawing is still scenes/render.py.
"""

from __future__ import annotations

import logging
import statistics
import time as _time
import zlib
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

import numpy as np

from alhazen.errors import ConfigError

log = logging.getLogger(__name__)

LIVE, STATIC, PREPARED = "live", "static", "prepared"
FRAME_MODES = (LIVE, STATIC, PREPARED)

# How a prepared scene picks the frame to show. "time": the frame nearest
# the scene time the measured flips add up to, so a dropped frame skips
# ahead as the live path does. "frame": the next frame at every draw, so the
# sequence of pictures is the same on every run and a dropped frame delays
# it.
BY_TIME, BY_FRAME = "time", "frame"
ADVANCE_MODES = (BY_TIME, BY_FRAME)

# What alhazen itself keeps for each prepared frame, per pixel: the uint8
# RGB frame (kept for the record and shown by a simulated display), and on
# a real window the float32 RGB array handed to PsychoPy's ImageStim, which
# keeps that one array (as ``image`` and ``_imName``, the same object).
PREPARED_FRAME_DTYPE = np.dtype(np.uint8)
PREPARED_WINDOW_DTYPE = np.dtype(np.float32)
CHANNELS = 3
PREPARED_FRAME_BYTES_PER_PIXEL = CHANNELS * PREPARED_FRAME_DTYPE.itemsize
PREPARED_WINDOW_BYTES_PER_PIXEL = CHANNELS * PREPARED_WINDOW_DTYPE.itemsize

# The limit on that host payload before the build is refused. It is a count
# of the arrays above and nothing else.
PREPARED_LIMITS = (
    "This is an estimate of the host arrays alhazen keeps for the prepared frames (the "
    "uint8 frames, plus on a real window the float32 arrays handed to PsychoPy). It is "
    "not a limit on GPU memory or on the process: textures, the graphics driver's own "
    "copies, PsychoPy's internal copies and temporaries made while preparing are not "
    "counted."
)
MAX_PREPARED_BYTES = 512 * 1024 * 1024

# The share of a frame period the scene's CPU render may take before the
# budget check says it does not fit. The rest is left for everything the
# check does not time.
BUDGET_FRACTION = 0.5
BUDGET_SAMPLES = 3

BUDGET_LIMITS = (
    "Timed here: the CPU render of the scene (headless_render) on this machine, at build "
    "time, by wall clock, over a few sample frames. Not timed: the texture upload, the GPU "
    "draw, the other stimuli, the eye tracker read and the flip. A scene that fits may "
    "still drop frames, and a build on another machine or under another load says nothing "
    "about the rig. frames.csv is the record of what each frame actually took."
)


def trial_scene_seed(session_seed: int, trial_index: int, attempt: int, name: str = "scene") -> int:
    """The seed for one trial's scene randomness: an unsigned 32-bit integer
    that is a pure function of the session seed (session.json and the
    snapshot hold it), the trial index, the attempt and ``name``.

    ``name`` tells two scenes in one trial apart. Nothing else goes in: not
    a shared generator's state (which depends on how many draws came before)
    and not a clock. A trial served again after an abort has another
    attempt number and so another seed.

    The scene format's generators take a 32-bit seed (scenes/rng.py), which
    is why this is one.
    """
    for label, number in (
        ("session_seed", session_seed),
        ("trial_index", trial_index),
        ("attempt", attempt),
    ):
        if isinstance(number, bool) or not isinstance(number, (int, np.integer)) or number < 0:
            raise ConfigError(
                f"trial_scene_seed needs a non-negative integer {label}, got {number!r}"
            )
    entropy = [int(session_seed), int(trial_index), int(attempt), zlib.crc32(name.encode("utf-8"))]
    return int(np.random.SeedSequence(entropy).generate_state(1, dtype=np.uint32)[0])


@dataclass(frozen=True)
class FrameBudget:
    """What :func:`check_frame_budget` measured, and what it means."""

    mode: str
    refresh_rate_hz: float
    period_s: float
    # The share of the period allowed, and that share in seconds.
    fraction: float
    budget_s: float
    # The CPU render of one frame: every sample, their median and maximum.
    samples_s: tuple[float, ...]
    render_median_s: float
    render_max_s: float
    # Whether the slowest sample is inside the budget. For frames made ahead
    # of time the render is not paid while frames are shown, so this is
    # about a cost the trial does not pay: ``paid_per_frame`` says which.
    fits: bool
    paid_per_frame: bool
    limits: str = BUDGET_LIMITS

    def as_record(self) -> dict[str, Any]:
        return asdict(self)

    def sentence(self) -> str:
        paid = (
            "paid on every frame"
            if self.paid_per_frame
            else "paid once before the frames are shown, not while they are"
        )
        return (
            f"the scene's CPU render took {1000 * self.render_max_s:.2f} ms at most "
            f"(median {1000 * self.render_median_s:.2f} ms over {len(self.samples_s)} frames), "
            f"{paid}; the budget is {100 * self.fraction:g}% of the "
            f"{1000 * self.period_s:.2f} ms frame at {self.refresh_rate_hz:g} Hz, "
            f"{1000 * self.budget_s:.2f} ms"
        )


def check_frame_budget(
    render: Callable[[float], Any],
    refresh_rate_hz: float,
    *,
    mode: str = LIVE,
    sample_times: tuple[float, ...] | None = None,
    fraction: float = BUDGET_FRACTION,
    timer: Callable[[], float] = _time.perf_counter,
) -> FrameBudget:
    """Time ``render(scene_time)`` at a few scene times and compare the
    slowest with ``fraction`` of the frame period. Read :data:`BUDGET_LIMITS`
    before relying on the answer.
    """
    if not refresh_rate_hz > 0:
        raise ConfigError(f"a frame budget needs a refresh rate above 0, got {refresh_rate_hz!r}")
    if not 0.0 < fraction <= 1.0:
        raise ConfigError(f"a frame budget's fraction is in (0, 1], got {fraction!r}")
    period = 1.0 / refresh_rate_hz
    times = sample_times or tuple(index * period for index in range(BUDGET_SAMPLES))
    samples = []
    for scene_time in times:
        started = timer()
        render(scene_time)
        samples.append(max(0.0, timer() - started))
    return budget_from_samples(samples, refresh_rate_hz, mode=mode, fraction=fraction)


def budget_from_samples(
    samples: list[float], refresh_rate_hz: float, *, mode: str, fraction: float = BUDGET_FRACTION
) -> FrameBudget:
    """The budget result for render times already measured (the frames a
    prepared scene rendered anyway)."""
    if not refresh_rate_hz > 0:
        raise ConfigError(f"a frame budget needs a refresh rate above 0, got {refresh_rate_hz!r}")
    if not 0.0 < fraction <= 1.0:
        raise ConfigError(f"a frame budget's fraction is in (0, 1], got {fraction!r}")
    if not samples:
        raise ConfigError("a frame budget needs at least one timed render")
    period = 1.0 / refresh_rate_hz
    slowest = max(samples)
    return FrameBudget(
        mode=mode,
        refresh_rate_hz=float(refresh_rate_hz),
        period_s=period,
        fraction=fraction,
        budget_s=fraction * period,
        samples_s=tuple(samples),
        render_median_s=statistics.median(samples),
        render_max_s=slowest,
        fits=slowest <= fraction * period,
        paid_per_frame=mode == LIVE,
    )


def prepared_frame_count(duration_s: float, refresh_rate_hz: float) -> int:
    """How many frames cover ``duration_s`` at ``refresh_rate_hz``, plus the
    one at time 0: frame ``i`` is the scene at ``i / refresh_rate_hz``."""
    if not duration_s > 0 or not refresh_rate_hz > 0:
        raise ConfigError(
            'frames="prepared" needs duration_s and refresh_rate_hz above 0, got '
            f"{duration_s!r} s at {refresh_rate_hz!r} Hz"
        )
    return int(round(duration_s * refresh_rate_hz)) + 1


def prepared_bytes_per_pixel(window: bool) -> int:
    """Host bytes alhazen keeps per pixel of one prepared frame: on a real
    ``window`` the uint8 frame and the float32 array handed to PsychoPy,
    otherwise the uint8 frame alone."""
    return PREPARED_FRAME_BYTES_PER_PIXEL + (PREPARED_WINDOW_BYTES_PER_PIXEL if window else 0)


def prepared_payload_bytes(n_frames: int, width: int, height: int, *, window: bool) -> int:
    """The host payload of ``n_frames`` prepared frames, in bytes. See
    PREPARED_LIMITS for what it leaves out."""
    return n_frames * width * height * prepared_bytes_per_pixel(window)


def refuse_oversized(n_frames: int, width: int, height: int, limit: int, *, window: bool) -> int:
    """The host payload ``n_frames`` prepared frames take, or a ConfigError
    when that is over ``limit``. Nothing is allocated to find out."""
    needed = prepared_payload_bytes(n_frames, width, height, window=window)
    if needed > limit:
        raise ConfigError(
            f"preparing {n_frames} frames of {width} x {height} px would keep about "
            f"{needed / 2**20:.0f} MiB of host arrays ({prepared_bytes_per_pixel(window)} "
            f"bytes per pixel per frame), over the limit of {limit / 2**20:.0f} MiB. Give "
            "the scene a smaller canvas (width and height in the scene file; it is scaled "
            "up on screen), show it for less time, raise max_prepared_bytes, or keep "
            f'frames="live". {PREPARED_LIMITS}'
        )
    return needed
