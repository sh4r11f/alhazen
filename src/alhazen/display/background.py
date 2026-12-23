"""The window's background colour: the default, and the check a task's own
colour (``Task.background_color``) must pass before a window opens with it.
"""

from __future__ import annotations

from collections.abc import Sequence
from numbers import Real

from alhazen.errors import ConfigError

WINDOW_BACKGROUND = (0.0, 0.0, 0.0)


def validate_background_color(value: object) -> tuple[float, float, float]:
    if (
        isinstance(value, Sequence)
        and not isinstance(value, (str, bytes, bytearray))
        and len(value) == 3
        and all(isinstance(channel, Real) and not isinstance(channel, bool) for channel in value)
    ):
        try:
            r, g, b = (float(channel) for channel in value)
        except OverflowError:
            pass
        else:
            if all(-1.0 <= channel <= 1.0 for channel in (r, g, b)):
                return r, g, b
    raise ConfigError(
        f"background_color must be three finite RGB numbers between -1 and 1, got {value!r}"
    )
