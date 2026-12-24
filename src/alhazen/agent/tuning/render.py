"""The pictures of a trial: a real PsychoPy window on an off-screen X server, read back
after every flip, still on simulated time.

Runs inside the sandbox. ``start_x_server`` starts ``Xvfb`` there (its socket is in the
sandbox's private ``/tmp``, and there is no network to listen on); OpenGL is Mesa's
software renderer. ``RenderDisplay`` is alhazen's own PsychoPy display with two changes: a
flip also moves the session clock on by one frame, as the simulated display's does, and
the frame it shows is handed to ``Pictures`` (what the task drew; PsychoPy's own
``autoDraw`` stimuli, which alhazen does not use, are drawn after it is read).

``Pictures`` keeps one image each time the frame differs from the one before it, by its
pixels, so nothing here knows what a phase is called. A stimulus that moves on every frame
would write an image per frame: past ``max_changes`` in one trial, every second image kept
so far is removed and from then on only every second change is saved, again and again, so
the images kept stay evenly spaced and the trial is marked as thinned. Every change is
still in the record, with or without its image.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import select
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from alhazen.agent.tuning.recording import Stream
from alhazen.display.background import WINDOW_BACKGROUND
from alhazen.display.psychopy_backend import PsychoPyDisplay

X_SERVER_SECONDS = 20


class NoXServer(Exception):
    """The off-screen X server could not be started; the message says why."""


def start_x_server(width: int, height: int) -> subprocess.Popen[bytes]:
    """Start ``Xvfb`` with one ``width`` x ``height`` screen and point this process at it
    (``DISPLAY``, software OpenGL). The caller terminates it."""
    program = shutil.which("Xvfb")
    if program is None:
        raise NoXServer("Xvfb is not installed (the xvfb package), so no window could be opened")
    read, write = os.pipe()
    try:
        server = subprocess.Popen(
            [
                program,
                "-displayfd",
                str(write),
                "-screen",
                "0",
                f"{width}x{height}x24",
                "-nolisten",
                "tcp",
                "-noreset",
            ],
            pass_fds=[write],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
    except OSError as error:
        os.close(read)
        raise NoXServer(f"Xvfb could not be started: {error}") from error
    finally:
        os.close(write)
    try:
        # The number and the newline after it may come in two writes, and the server
        # gives up when the second finds the pipe closed: read to the end of the line.
        line = b""
        while not line.endswith(b"\n") and select.select([read], [], [], X_SERVER_SECONDS)[0]:
            chunk = os.read(read, 32)
            if not chunk:
                break
            line += chunk
        number = line.decode("ascii", "replace").strip()
    finally:
        os.close(read)
    if not number.isdigit():
        server.kill()
        said = (server.stderr.read() if server.stderr else b"")[-400:].decode("utf-8", "replace")
        raise NoXServer(f"Xvfb did not start: {said.strip() or 'no display within the time limit'}")
    os.environ["DISPLAY"] = f":{number}"
    os.environ["LIBGL_ALWAYS_SOFTWARE"] = "1"
    return server


def use_system_fonts(folder: Path) -> None:
    """Point fontconfig at the system's font folder. The sandbox has ``/usr`` and not
    ``/etc``, so without this a text stimulus finds no configuration and no font."""
    config = folder / "fonts.conf"
    config.write_text(
        '<?xml version="1.0"?>\n<fontconfig><dir>/usr/share/fonts</dir>'
        f"<cachedir>{folder / 'font-cache'}</cachedir></fontconfig>\n",
        encoding="utf-8",
    )
    os.environ["FONTCONFIG_FILE"] = str(config)


def _save(pixels: bytes, size: tuple[int, int], path: Path) -> None:
    from PIL import Image

    image = Image.frombuffer("RGBA", size, pixels, "raw", "RGBA", 0, -1)
    image.convert("RGB").save(path)


class Pictures:
    """The frames of the trials being rendered, as pictures: see the module's text.
    ``wanted`` are the trials (counted as they are built) to keep pictures of."""

    def __init__(self, stream: Stream, folder: Path, wanted: frozenset[int], max_changes: int):
        self._stream = stream
        self._folder = folder
        self._wanted = wanted
        self._max = max(2, max_changes)
        self.trial: int | None = None
        self._frames = 0
        self._changes = 0
        self._stride = 1
        self._last: bytes | None = None
        self._kept: list[str] = []

    @property
    def capturing(self) -> bool:
        return self.trial is not None

    def begin(self, n: int, now: float) -> None:
        """The ``n``-th trial is about to be built: the one before it is closed."""
        self.end(now)
        if n in self._wanted:
            self.trial = n
            self._frames = self._changes = 0
            self._stride = 1
            self._last = None
            self._kept = []

    def frame(self, pixels: bytes, save: Callable[[Path], None], now: float) -> None:
        """One frame was shown, at ``now``: ``pixels`` are its bytes, ``save`` writes it."""
        if self.trial is None:
            return
        # Most frames repeat the one before: comparing the bytes costs far less than
        # hashing them, and the hash is only needed for a picture that is new.
        if pixels != self._last:
            self._last = pixels
            digest = hashlib.blake2b(pixels, digest_size=12).digest()
            name = ""
            if self._changes % self._stride == 0:
                name = f"trial-{self.trial:04d}-picture-{self._changes:05d}.png"
                save(self._folder / name)
                self._kept.append(name)
                if len(self._kept) > self._max:
                    self._thin()
            self._stream.write(
                "picture",
                n=self.trial,
                index=self._changes,
                frame=self._frames,
                t=now,
                hash=digest.hex(),
                image=name,
            )
            self._changes += 1
        self._frames += 1

    def _thin(self) -> None:
        for name in self._kept[1::2]:
            with contextlib.suppress(OSError):
                (self._folder / name).unlink()
        self._kept = self._kept[0::2]
        self._stride *= 2

    def end(self, now: float) -> None:
        if self.trial is None:
            return
        self._stream.write(
            "shown",
            n=self.trial,
            frames=self._frames,
            t=now,
            kept=self._kept,
            thinned=self._stride > 1,
        )
        self.trial = None

    def done(self, n: int) -> bool:
        """Whether no trial from the ``n``-th on is wanted."""
        return not any(w >= n for w in self._wanted)


class RenderDisplay(PsychoPyDisplay):
    """alhazen's PsychoPy display on simulated time: each flip moves the session clock on
    by one frame and shows ``pictures`` the frame. Outside the trials being rendered a
    flip only moves the clock; nothing is drawn to the screen or read back."""

    # No measurement: time is simulated, so the rate is the rig's own.
    measure_frame_period = None  # type: ignore[assignment]

    def __init__(
        self,
        monitor: Any,
        pictures: Pictures,
        *,
        advance: Callable[[float], None],
        now: Callable[[], float],
        background_color: tuple[float, float, float] = WINDOW_BACKGROUND,
    ) -> None:
        super().__init__(monitor, windowed=True, background_color=background_color)
        self._pictures = pictures
        self._advance = advance
        self._now = now
        self._nominal_hz = float(monitor.refresh_rate_hz)
        self.frame_period_s = 1.0 / self._nominal_hz

    def flip(self, clear: bool = True) -> None:
        if not self._pictures.capturing:
            self._advance(self.frame_period_s)
            return
        self._require_open()
        # The frame about to be shown, read from the back buffer: after the swap the
        # software renderer's front buffer cannot be read back.
        pixels, size = self._back_buffer()
        self.window.flip(clearBuffer=clear)
        self._advance(self.frame_period_s)
        self._pictures.frame(pixels, lambda path: _save(pixels, size, path), self._now())

    def _back_buffer(self) -> tuple[bytes, tuple[int, int]]:
        """The back buffer's pixels as they are, bottom row first. An image is made of
        them only for a picture that is kept (``_save``): making one for every frame was
        most of the time a rendered trial took."""
        import ctypes

        from pyglet import gl

        width, height = (int(n) for n in self.window.frameBufferSize)
        buffer = (ctypes.c_ubyte * (width * height * 4))()
        gl.glReadBuffer(gl.GL_BACK)
        gl.glPixelStorei(gl.GL_PACK_ALIGNMENT, 1)
        gl.glReadPixels(0, 0, width, height, gl.GL_RGBA, gl.GL_UNSIGNED_BYTE, buffer)
        return bytes(buffer), (width, height)

    def clear(self) -> None:
        """Before a rendered trial is built: what was drawn while nothing was shown is
        not that trial's picture."""
        if self.window is not None:
            self.window.clearBuffer()

    def measure_refresh_rate(self, n_flips: int) -> float:
        self._require_open()
        self._adopt_frame_rate(self._nominal_hz)
        return self._nominal_hz


def display_factory(
    monitor: Any, pictures: Pictures, now: Callable[[], float], made: list[RenderDisplay]
) -> Callable[..., RenderDisplay]:
    """What stands where the session builder constructs its simulated display: called with
    that display's arguments, it gives the rendering one, and appends it to ``made``."""

    def make(
        nominal_refresh_hz: float,
        frame_period_s: float | None = None,
        *,
        advance: Callable[[float], None],
        background_color: tuple[float, float, float] = WINDOW_BACKGROUND,
        **_: Any,
    ) -> RenderDisplay:
        display = RenderDisplay(
            monitor, pictures, advance=advance, now=now, background_color=background_color
        )
        made.append(display)
        return display

    return make


__all__ = [
    "NoXServer",
    "Pictures",
    "RenderDisplay",
    "display_factory",
    "start_x_server",
    "use_system_fonts",
]
