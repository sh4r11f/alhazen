"""EyeLink calibration graphics, drawn with the session's own window.

pylink runs calibration by *calling back* into a display object the host
program supplies: it asks for a target to be drawn at a screen position, hands
over the Host PC's camera image one palette-indexed line at a time, and polls
for key presses, which it maps to its own key codes. SR Research publishes an
example implementation of that callback surface; this module is alhazen's own,
written against the same documented interface so that nothing GPL-licensed has
to live inside an MIT-licensed package.

Two design choices that make this testable on a machine with no SDK at all:

- everything that is real work — assembling the camera image, drawing the
  crosshair overlays into it, translating key names and colour indices — lives
  in plain module-level functions and classes with no pylink and no psychopy
  in sight, and is unit-tested directly;
- the pylink subclass itself is defined *inside* :func:`make_calibration_graphics`,
  because subclassing ``pylink.EyeLinkCustomDisplay`` requires pylink at class
  definition time. It is a thin adapter: each callback forwards to the helpers
  above or to a few psychopy stimuli.

Coordinates: pylink speaks screen px (origin top-left, y down) for calibration
targets; the window draws in centered px (origin centre, y up). ``Screen`` does
that conversion, exactly as it does for gaze.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable
from typing import Any

import numpy as np

from alhazen.config.models import CalibrationTargetConfig
from alhazen.core.commands import chord_name
from alhazen.devices.eyetracker.calibration_targets import CalibrationTargets
from alhazen.devices.eyetracker.protocol import STOPPED_ENDED
from alhazen.display.screen import Screen

log = logging.getLogger(__name__)

# Beep tones, in Hz, for the three things the tracker asks us to sound. A
# generated tone rather than a shipped sound file: alhazen ships no assets, and
# the beeps only need to be distinguishable by ear across the room.
TARGET_TONE_HZ = 1000.0
DONE_TONE_HZ = 1200.0
ERROR_TONE_HZ = 400.0
BEEP_SECONDS = 0.1

# Luminance weights (ITU-R BT.601) for turning the Host PC's palette image into
# the 8-bit grey frame the live monitor's camera channel carries.
_LUMA = np.array([0.299, 0.587, 0.114])

# Overlay colours for the camera image, by pylink colour index (RGB, 0-255).
# The Host PC uses these to mark what it has found in the eye image.
CROSSHAIR_COLORS: dict[str, tuple[int, int, int]] = {
    "CR_HAIR_COLOR": (255, 255, 255),  # corneal reflection crosshair
    "PUPIL_HAIR_COLOR": (255, 255, 255),  # pupil centre crosshair
    "PUPIL_BOX_COLOR": (0, 255, 0),  # box around the detected pupil
    "SEARCH_LIMIT_BOX_COLOR": (255, 0, 0),  # the region the tracker searches
    "MOUSE_CURSOR_COLOR": (255, 0, 0),
}
_DEFAULT_OVERLAY_COLOR = (255, 255, 255)

# psychopy key name -> the name of the pylink constant it maps to. Anything not
# listed is passed through as its own character code (letters, digits, space).
_NAMED_KEYS: dict[str, str] = {
    "f1": "F1_KEY",
    "f2": "F2_KEY",
    "f3": "F3_KEY",
    "f4": "F4_KEY",
    "f5": "F5_KEY",
    "f6": "F6_KEY",
    "f7": "F7_KEY",
    "f8": "F8_KEY",
    "f9": "F9_KEY",
    "f10": "F10_KEY",
    "pageup": "PAGE_UP",
    "pagedown": "PAGE_DOWN",
    "up": "CURS_UP",
    "down": "CURS_DOWN",
    "left": "CURS_LEFT",
    "right": "CURS_RIGHT",
    "return": "ENTER_KEY",
    "num_enter": "ENTER_KEY",
}

# The codes of those names in SR Research's core_expt.h, for a pylink that
# does not expose one of them.
_KEY_CODES: dict[str, int] = {
    "F1_KEY": 0x3B00,
    "F2_KEY": 0x3C00,
    "F3_KEY": 0x3D00,
    "F4_KEY": 0x3E00,
    "F5_KEY": 0x3F00,
    "F6_KEY": 0x4000,
    "F7_KEY": 0x4100,
    "F8_KEY": 0x4200,
    "F9_KEY": 0x4300,
    "F10_KEY": 0x4400,
    "PAGE_UP": 0x4900,
    "PAGE_DOWN": 0x5100,
    "CURS_UP": 0x4800,
    "CURS_DOWN": 0x5000,
    "CURS_LEFT": 0x4B00,
    "CURS_RIGHT": 0x4D00,
    "ENTER_KEY": 0x000D,
}

# Keys that are one character to the tracker but have a multi-character name.
_CHARACTER_KEYS: dict[str, str] = {
    "space": " ",
    "tab": "\t",
    "backspace": "\b",
    "escape": "\x1b",
    "minus": "-",
    "num_subtract": "-",
    "equal": "+",  # the tracker's CR-threshold keys are '+' and '-'
    "plus": "+",
    "num_add": "+",
    "period": ".",
    "comma": ",",
}

# Modifier bits pylink expects alongside a key code.
MOD_SHIFT = 1
MOD_CTRL = 64
MOD_ALT = 256


def resolve_key(key_name: str, modifiers: dict[str, bool], pylink_module: Any) -> tuple[int, int]:
    """Translate one psychopy key press into pylink's ``(code, modifier)``.

    Unknown keys become ``JUNK_KEY`` rather than being dropped: the tracker's
    own camera-setup screen tells the operator which keys it accepts, and
    silently swallowing the rest would make a mistyped key look like a frozen
    calibration.
    """
    if key_name in _NAMED_KEYS:
        name = _NAMED_KEYS[key_name]
        code = int(getattr(pylink_module, name, _KEY_CODES[name]))
    elif key_name in _CHARACTER_KEYS:
        code = ord(_CHARACTER_KEYS[key_name])
    elif len(key_name) == 1:
        code = ord(key_name)
    else:
        code = int(getattr(pylink_module, "JUNK_KEY", 0))

    modifier = 0
    if modifiers.get("alt"):
        modifier = MOD_ALT
    elif modifiers.get("ctrl"):
        modifier = MOD_CTRL
    elif modifiers.get("shift"):
        modifier = MOD_SHIFT
    return code, modifier


def overlay_color(color_index: int, pylink_module: Any) -> tuple[int, int, int]:
    """RGB for one of pylink's camera-image colour indices."""
    for name, rgb in CROSSHAIR_COLORS.items():
        if color_index == getattr(pylink_module, name, object()):
            return rgb
    return _DEFAULT_OVERLAY_COLOR


class CameraImageBuilder:
    """Assembles the Host PC's eye image from the lines pylink hands over.

    The Host sends a palette (three lists of channel values) once, then the
    image one row at a time as indices into that palette. The row numbered
    ``totlines`` is the last one, and only then is a full frame available.

    Row 0 is the top of the image, and stays that way through to the screen —
    an accidentally flipped camera view would have the operator adjusting the
    wrong end of the eye.
    """

    def __init__(self) -> None:
        self._palette: np.ndarray | None = None
        self._rows: list[np.ndarray] = []

    def set_palette(self, red: list[int], green: list[int], blue: list[int]) -> None:
        self._palette = np.array(
            [red, green, blue], dtype=np.uint8
        ).T  # (n_colors, 3), row = one palette entry
        self._rows = []  # a new palette starts a new image

    def add_line(self, width: int, line: int, total_lines: int, buffer: Any) -> np.ndarray | None:
        """Add one row; return the finished ``(h, w, 3)`` uint8 image on the
        last row, else None."""
        if self._palette is None:
            raise RuntimeError("camera image line arrived before its palette")
        # Copy before PyLink reuses the row buffer. Map the palette once per
        # image, not once per scanline. Keep signed indices for short palettes.
        if line == 1 and self._rows:
            self._rows.clear()
        self._rows.append(np.asarray(buffer[:width], dtype=np.intp).copy())
        if line < total_lines:
            return None
        rows, self._rows = self._rows, []
        indices = np.asarray(rows, dtype=np.intp)
        return np.take(self._palette, indices, axis=0, mode="clip")


def grey_camera_image(image: np.ndarray, marked: np.ndarray) -> np.ndarray:
    """The Host PC's camera image as the 8-bit grey frame the live monitor draws.

    ``image`` is the palette image as assembled, ``marked`` the same image
    with the Host PC's overlays (crosshairs, pupil box, search limits) drawn
    into it. The live monitor's camera channel carries one grey byte per pixel
    (live_monitor/runtime.py ``publish_camera``), so the overlays' colours
    cannot travel; every overlay pixel is drawn white instead, the brightest
    grey, so a green pupil box or a red search limit stays visible over the
    eye rather than turning into a mid grey lost in it.
    """
    grey = np.rint(image[..., :3].astype(float) @ _LUMA).astype(np.uint8)
    overlay = np.any(marked != image, axis=-1)
    grey[overlay] = 255
    return grey


def draw_line_into(
    image: np.ndarray, x1: float, y1: float, x2: float, y2: float, color: tuple[int, int, int]
) -> None:
    """Draw a 1 px line into an image array, clipped to its bounds.

    Sampled rather than stepped (Bresenham): one sample per pixel of the
    longer axis is enough for a crosshair, and it keeps this readable.
    """
    height, width = image.shape[:2]
    steps = int(max(abs(x2 - x1), abs(y2 - y1))) + 1
    xs = np.rint(np.linspace(x1, x2, steps)).astype(int)
    ys = np.rint(np.linspace(y1, y2, steps)).astype(int)
    inside = (xs >= 0) & (xs < width) & (ys >= 0) & (ys < height)
    image[ys[inside], xs[inside]] = color


def draw_lozenge_into(
    image: np.ndarray,
    x: float,
    y: float,
    width: float,
    height: float,
    color: tuple[int, int, int],
) -> None:
    """Draw the outline of a lozenge — a rectangle with semicircular ends —
    which is how the tracker marks the region it searches for the pupil."""
    if width <= 0 or height <= 0:
        return
    radius = min(width, height) / 2.0
    if width >= height:  # long axis horizontal: flat top and bottom, round ends
        left, right = x + radius, x + width - radius
        centre_y = y + radius
        draw_line_into(image, left, y, right, y, color)
        draw_line_into(image, left, y + height, right, y + height, color)
        _draw_arc_into(image, left, centre_y, radius, 90, 270, color)
        _draw_arc_into(image, right, centre_y, radius, -90, 90, color)
    else:  # long axis vertical
        top, bottom = y + radius, y + height - radius
        centre_x = x + radius
        draw_line_into(image, x, top, x, bottom, color)
        draw_line_into(image, x + width, top, x + width, bottom, color)
        _draw_arc_into(image, centre_x, top, radius, 180, 360, color)
        _draw_arc_into(image, centre_x, bottom, radius, 0, 180, color)


def _draw_arc_into(
    image: np.ndarray,
    cx: float,
    cy: float,
    radius: float,
    start_deg: float,
    end_deg: float,
    color: tuple[int, int, int],
) -> None:
    # One sample per pixel of arc length, so the outline has no gaps.
    steps = max(int(abs(end_deg - start_deg) / 360.0 * 2 * np.pi * radius), 2)
    angles = np.radians(np.linspace(start_deg, end_deg, steps))
    xs = np.rint(cx + radius * np.cos(angles)).astype(int)
    ys = np.rint(cy + radius * np.sin(angles)).astype(int)
    img_h, img_w = image.shape[:2]
    inside = (xs >= 0) & (xs < img_w) & (ys >= 0) & (ys < img_h)
    image[ys[inside], xs[inside]] = color


def make_calibration_graphics(
    tracker: Any,
    window: Any,
    screen: Screen,
    targets: CalibrationTargets | None = None,
    now: Callable[[], float] = time.monotonic,
    camera_sink: Callable[[np.ndarray, str | None], None] | None = None,
    on_poll: Callable[[], None] | None = None,
    on_target: Callable[[tuple[float, float] | None], None] | None = None,
    drive_keys: Callable[[list[str]], list[str]] | None = None,
    key_bindings: Callable[[], Iterable[str] | None] | None = None,
    on_clear: Callable[[], None] | None = None,
    camera_input: Any | None = None,
) -> Any:
    """Build the object pylink calibrates through, for this window.

    Returns an instance of a ``pylink.EyeLinkCustomDisplay`` subclass defined
    here (the class body needs pylink, so it cannot exist at import time).
    Register it with ``pylink.openGraphicsEx(...)`` before calibrating.

    ``targets`` is what the calibration target looks like and how it moves
    (calibration_targets.py); None draws the standard target, still. ``now``
    is the clock a pulsating target's size is read from — the session's.
    The Host PC decides where and when each target appears, through
    ``draw_cal_target`` and ``erase_cal_target``; between those, pylink polls
    ``get_input_key`` continuously, and a pulsating target is redrawn there,
    as SR Research's own animated-target example does. A still target is
    drawn once per ``draw_cal_target``, exactly as before the choice existed.

    The camera image the experimenter asks for on the setup screen (ENTER) is
    never drawn in this window, which is the subject's: nothing but targets
    goes on the subject's screen during a calibration, the camera image
    included (user decision, 2026-10-15). Each finished frame, with the Host
    PC's overlays drawn into it, goes to ``camera_sink`` as 8-bit grey
    (``grey_camera_image``) with the Host PC's caption for it (None until one
    came) — the EyeLink backend hands it to the live
    monitor's camera view — and the subject's screen stays empty meanwhile.

    ``on_poll`` is called from the callbacks pylink makes while the setup
    screen is up (the key poll, a target drawn, the display cleared): the
    only moments this side runs while ``doTrackerSetup()`` blocks. The
    EyeLink backend watches the Host PC's mode there, to tell its
    calibration from its validation. It must not raise.

    ``on_target`` is told every target as the tracker has it drawn (its
    position in centered px) and every time one is taken down (None): by an
    erase, a cleared display, the setup or the camera image closing.

    ``on_clear`` is called, after ``on_target(None)``, when the whole
    calibration display is set up, cleared or closed rather than one target
    erased.

    ``drive_keys`` decides what the tracker is sent at every
    ``get_input_key()``: it is given the keys pressed at this computer (by
    PsychoPy's names) and returns the keys to send, which are returned to
    pylink as ``KeyInput``. With it no key pressed here reaches the tracker
    as itself: the EyeLink backend's calibration reads them as its own
    accept / back / abandon and sends the tracker's key for each step
    (eyelink_drive.py). Without it every key pressed is passed on.

    ``camera_input`` is the live monitor's camera setup (eyelink_camera.py
    ``EyeLinkCamera``): its ``take_keys()`` are handed to the Host PC with
    the keyboard's at each key poll, its ``mouse(image_size)`` answers the
    mouse poll, and its ``colour_frame(image)`` is given each finished image
    in the Host PC's own colours before ``camera_sink`` gets the grey one.
    None: the keyboard alone, and a mouse that never presses.
    """
    import pylink
    from psychopy import event, visual

    drawn = targets if targets is not None else CalibrationTargets(CalibrationTargetConfig())

    def poll() -> None:
        if on_poll is not None:
            on_poll()

    def target(position: tuple[float, float] | None) -> None:
        if on_target is not None:
            on_target(position)

    def cleared() -> None:
        target(None)
        if on_clear is not None:
            on_clear()

    class AlhazenCalibrationGraphics(pylink.EyeLinkCustomDisplay):
        """Adapter: pylink's callbacks in, this window's drawing out."""

        def __init__(self) -> None:
            super().__init__()
            self._window = window
            self._screen = screen
            self._tracker = tracker
            # The target (standard disc with a hole, or a picture; still or
            # pulsating), every stimulus made now, before any target is up.
            self._target = drawn.presenter(visual, window, screen, now)
            # The Host PC's caption for its camera image ("Left eye, ...")
            # is not drawn, and neither is the image: nothing but targets
            # goes on the subject's screen (user decision, 2026-10-15). The
            # caption is logged when it changes (the Host PC shows it on its
            # own screen); the image goes to camera_sink.
            self._title: str | None = None
            self._builder = CameraImageBuilder()
            self._frame: np.ndarray | None = None
            self._image_size = (0, 0)
            # Made to keep the cursor hidden over the subject's screen while
            # the Host PC drives the procedure; it is never read.
            self._mouse = event.Mouse(win=window, visible=False)
            self._beeps: dict[float, Any] = {}
            self._audio_failed = False

        # -- calibration display -------------------------------------------

        # Every call that clears the screen takes the target down too, so a
        # pulsating one is never redrawn over what comes next (the camera
        # image, the next target, the session).
        def setup_cal_display(self) -> None:
            poll()
            cleared()
            self._target.hide()
            self._window.flip()

        def clear_cal_display(self) -> None:
            poll()
            cleared()
            self._target.hide()
            self._window.flip()

        def exit_cal_display(self) -> None:
            poll()
            cleared()
            self._target.hide()
            self._window.flip()

        def record_abort_hide(self) -> None:
            return  # nothing of ours stays on screen between trials

        def erase_cal_target(self) -> None:
            target(None)
            # The tracker is done with this target: a ring still running
            # (one no accept of ours stopped) stops with it.
            self._target.stop_motion(STOPPED_ENDED)
            self._target.hide()
            self._window.flip()

        # -- the walk's commands on the target up (not pylink callbacks) ----

        def stop_target_motion(self) -> bool:
            """End the ring of the target up: an accept was sent for it."""
            return bool(self._target.stop_motion())

        def new_target_picture(self) -> bool:
            """Another picture on the target up, drawn at once; False when
            none is up or it is not a picture."""
            if not self._target.new_picture():
                return False
            self._target.draw()
            self._window.flip()
            return True

        def draw_cal_target(self, x: float, y: float) -> None:
            # pylink gives the target in screen px; the window draws centered.
            # A new position is a new target (the next picture, a fresh pulse);
            # the same one again while it is up stays the same target.
            poll()
            centered = self._screen.screen_to_centered(x, y)
            target((float(centered[0]), float(centered[1])))
            self._target.show(centered)
            self._target.draw()
            self._window.flip()

        def alert_printf(self, msg: str) -> None:
            # The tracker's own warnings (bad calibration, lost camera setup)
            # go to the session log, where they stay with the run's data.
            log.warning("EyeLink: %s", msg)

        # -- camera image ---------------------------------------------------

        def setup_image_display(self, width: int, height: int) -> int:
            # The camera image replaces any target, and the subject's screen
            # is left empty while the experimenter looks at the image on the
            # live monitor.
            target(None)
            self._target.hide()
            self._window.flip()
            self._image_size = (width, height)
            return 1

        def image_title(self, text: str) -> None:
            if text != self._title:
                log.info("EyeLink camera image: %s", text)
                self._title = text

        def set_image_palette(self, r: list[int], g: list[int], b: list[int]) -> None:
            self._builder.set_palette(r, g, b)

        def draw_image_line(self, width: int, line: int, totlines: int, buff: Any) -> None:
            frame = self._builder.add_line(width, line, totlines, buff)
            if frame is None:
                return
            # The base class's draw_cross_hair() calls back into draw_line()
            # and draw_lozenge() below, which paint into this frame — so it has
            # to run while the frame is the current one, before it is sent.
            plain = frame.copy()
            self._frame = frame
            self.draw_cross_hair()
            self._frame = None
            # Never drawn on the subject's screen: handed to the operator's
            # view (the live monitor), or, with no sink, to nobody.
            if camera_input is not None:
                camera_input.colour_frame(frame)
            if camera_sink is not None:
                camera_sink(grey_camera_image(plain, frame), self._title)

        def exit_image_display(self) -> None:
            self._window.flip()

        def draw_line(self, x1: float, y1: float, x2: float, y2: float, colorindex: int) -> None:
            if self._frame is None:
                return  # the tracker can ask outside a frame; nothing to mark
            draw_line_into(self._frame, x1, y1, x2, y2, overlay_color(colorindex, pylink))

        def draw_lozenge(
            self, x: float, y: float, width: float, height: float, colorindex: int
        ) -> None:
            if self._frame is None:
                return
            draw_lozenge_into(self._frame, x, y, width, height, overlay_color(colorindex, pylink))

        # -- operator input --------------------------------------------------

        def get_input_key(self) -> Any:
            # pylink polls this continuously while a target is up, so this is
            # where a pulsating target gets its next frame; the flip paces the
            # poll to the display. A still target is not redrawn here.
            poll()
            if self._target.animated:
                self._target.draw()
                self._window.flip()
            keys = []
            pressed = event.getKeys(modifiers=True)
            if drive_keys is not None:
                # With a rig's own bindings in force a press is named by
                # the session's rule (core.commands.chord_name); without,
                # by its key alone, as before.
                bindings = key_bindings() if key_bindings is not None else None
                names = (
                    [name for name, _ in pressed]
                    if bindings is None
                    else [chord_name(name, modifiers, bindings) for name, modifiers in pressed]
                )
                pressed = [(name, {}) for name in drive_keys(names)]
            for key_name, modifiers in pressed:
                code, modifier = resolve_key(key_name, modifiers, pylink)
                keys.append(pylink.KeyInput(code, modifier))
            if camera_input is not None:
                keys += [pylink.KeyInput(code, mod) for code, mod in camera_input.take_keys()]
            return keys or None

        def get_mouse_state(self) -> tuple[tuple[float, float], int]:
            # Reported in camera-image px, the frame the Host PC moves its
            # search limits in. The image is not in this window (it is on the
            # live monitor), so the subject window's mouse points at nothing
            # in it: the image's centre, never pressed, so a hand resting on
            # this machine's mouse cannot drag the Host PC's search limits.
            # The Host PC's own mouse and keys still can.
            if camera_input is not None:
                # A click the operator made on the live monitor's image.
                state: tuple[tuple[float, float], int] = camera_input.mouse(self._image_size)
                return state
            width, height = self._image_size
            return ((width / 2.0, height / 2.0), 0)

        # -- sound ------------------------------------------------------------

        def play_beep(self, beepid: int) -> None:
            if beepid in (
                getattr(pylink, "CAL_ERR_BEEP", -101),
                getattr(pylink, "DC_ERR_BEEP", -102),
            ):
                tone = ERROR_TONE_HZ
            elif beepid in (
                getattr(pylink, "CAL_GOOD_BEEP", -103),
                getattr(pylink, "DC_GOOD_BEEP", -104),
            ):
                tone = DONE_TONE_HZ
            else:
                tone = TARGET_TONE_HZ
            self._play_tone(tone)

        def _play_tone(self, tone_hz: float) -> None:
            """Beeps are a convenience, not data: a rig with no working audio
            device still calibrates. Logged once, then silence — a warning per
            target would bury the session log."""
            if self._audio_failed:
                return
            try:
                from psychopy import sound

                if tone_hz not in self._beeps:
                    self._beeps[tone_hz] = sound.Sound(tone_hz, secs=BEEP_SECONDS)
                self._beeps[tone_hz].play()
            except Exception:
                self._audio_failed = True
                log.warning(
                    "calibration beeps unavailable on this machine; calibrating silently",
                    exc_info=True,
                )

    return AlhazenCalibrationGraphics()
