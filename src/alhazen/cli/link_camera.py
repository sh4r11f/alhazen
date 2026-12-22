"""The eye camera's frames as the terminal link publishes them (its ``camera`` topic).

The live monitor serves a frame as raw 8-bit pixels. A paired page gets it as a PNG: smaller,
exact, and written with the standard library alone (which has no JPEG encoder). A frame over
``CAMERA_MAX`` bytes is reduced to every ``step``-th pixel; the page draws it at its own size.
"""

from __future__ import annotations

import base64
import struct
import zlib
from typing import Any

CAMERA_FPS = 10.0
CAMERA_MAX = 400_000


def png(width: int, height: int, pixels: bytes, channels: int) -> bytes:
    """8-bit grey (1 channel) or RGB (3 channels) pixels as a PNG."""

    def part(name: bytes, data: bytes) -> bytes:
        checked = name + data
        return struct.pack(">I", len(data)) + checked + struct.pack(">I", zlib.crc32(checked))

    row = width * channels
    lines = b"".join(b"\0" + pixels[at : at + row] for at in range(0, row * height, row))
    header = struct.pack(">IIBBBBB", width, height, 8, 2 if channels == 3 else 0, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + part(b"IHDR", header)
        + part(b"IDAT", zlib.compress(lines, 1))
        + part(b"IEND", b"")
    )


def every_nth(
    width: int, height: int, pixels: bytes, channels: int, step: int
) -> tuple[int, int, bytes]:
    """(width, height, pixels) of a picture with every ``step``-th pixel of every
    ``step``-th row."""
    row = width * channels
    wide = len(range(0, width, step))
    kept = []
    for top in range(0, row * height, row * step):
        line = pixels[top : top + row]
        small = bytearray(wide * channels)
        for channel in range(channels):
            small[channel::channels] = line[channel :: channels * step]
        kept.append(bytes(small))
    return wide, len(kept), b"".join(kept)


def camera_picture(body: bytes, headers: Any) -> dict[str, Any] | None:
    """One answer of the monitor's camera channel as the topic's body, or None when it is not
    a whole frame. ``width`` and ``height`` are the frame's own whatever ``step`` the picture
    was reduced by; ``headers`` are its ``X-Frame-*`` as they came (its number and time, and
    where the tracker found the eyes in it)."""
    try:
        width, height = int(headers.get("X-Frame-Width")), int(headers.get("X-Frame-Height"))
    except (TypeError, ValueError):
        return None
    channels = 3 if headers.get("X-Frame-Format") == "rgb8" else 1
    if width <= 0 or height <= 0 or len(body) != width * height * channels:
        return None
    step, wide, high, pixels = 1, width, height, body
    while len(pixels) > CAMERA_MAX:
        step += 1
        wide, high, pixels = every_nth(width, height, body, channels, step)
    return {
        "width": width,
        "height": height,
        "step": step,
        "content_type": "image/png",
        "data": base64.b64encode(png(wide, high, pixels, channels)).decode("ascii"),
        "headers": {
            name: value for name, value in headers.items() if name.lower().startswith("x-frame-")
        },
    }
