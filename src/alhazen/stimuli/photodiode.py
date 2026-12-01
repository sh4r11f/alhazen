"""PhotodiodePatch: a corner patch that flashes on exactly the marked frames.

Why it exists: every software timestamp in a session is taken right after
``flip()`` returns, which is a claim about when photons changed, not a
measurement of it. A photodiode taped over this patch measures the real
thing. Because the patch turns white on the very frame whose flip carries the
event — the same flip that stamps the event's time and fires its sync pulse —
the diode trace, the TTL line and the recorded timestamp all refer to one
instant, and any discrepancy between them is measurable rather than assumed.

The patch is drawn on *every* frame (white or black), never conditionally
skipped, so the corner's mean luminance is constant and the diode sees a
clean two-level signal instead of a patch appearing out of nowhere.

The task never touches it: the session builder installs it as one of the
engine's flip markers, so no phase has to remember to draw it. That covers
the blank flip that ends a trial, so the corner is black between trials
rather than the background's grey.

An armed event that phases queue on a flip flashes that flip. A mid-trial
REWARD is stamped with a flip and flashes it too. An armed event with no
flip of its own (TRIAL_START, emitted before the first frame) flashes the
first flip after it in the same trial, and a PHOTODIODE_FLASH event records
which events that flash stands for: the flash is that flip's time, not the
event's. An event after the trial's last flip (TRIAL_END, a reward paid at
the end) has no later flip in the trial and is not flashed.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Literal, Protocol

from alhazen.config.models import PhotodiodeConfig
from alhazen.display.backend import DisplayBackend
from alhazen.display.screen import Screen

Corner = Literal["tl", "tr", "bl", "br"]


class UpcomingFlip(Protocol):
    """What this patch reads of the engine's ``core.engine.UpcomingFlip``.
    Declared here because stimuli sits below core and may not import it."""

    @property
    def events(self) -> tuple[str, ...]: ...

    @property
    def earlier(self) -> tuple[str, ...]: ...

    @property
    def blank(self) -> bool: ...


# The event recording a flash for events that have no flip of their own.
FLASH_EVENT = "PHOTODIODE_FLASH"


class PhotodiodePatch:
    """A square in one screen corner, white on armed frames and black on the
    rest.

    Unlike other stimuli (which get a NullStimulus stand-in from a factory on
    the simulated backend), this one branches internally: on a simulated
    display it records the exact white/black sequence into ``states``, which
    is what makes "the patch was white on precisely the frame that carried
    STIM_ON" a testable claim with no renderer installed.
    """

    def __init__(
        self,
        display: DisplayBackend,
        screen: Screen,
        corner: Corner = "br",
        size_px: int = 60,
        events: Iterable[str] = (),
    ) -> None:
        self._armed = frozenset(events)
        self._late: tuple[str, ...] = ()
        self._simulated = display.kind == "simulated"
        # Trace of every frame's state, newest last. Populated only on the
        # simulated backend, where there is nothing to look at otherwise.
        self.states: list[bool] = []
        self._stim: Any = None
        if not self._simulated:
            from psychopy import visual

            self._stim = visual.Rect(
                display.window,
                width=size_px,
                height=size_px,
                pos=_corner_pos(screen, corner, size_px),
                units="pix",
                fillColor=(1.0, 1.0, 1.0),
                lineColor=(1.0, 1.0, 1.0),
            )

    @property
    def armed_events(self) -> frozenset[str]:
        return self._armed

    # The engine's flip marker (core.engine.FlipMarker). The patch is drawn
    # on every flip the engine makes, the blank that ends a trial included:
    # a flip it is not drawn on shows the background there, which is not
    # black, and stays up through the whole interval between trials.

    def before_flip(self, flip: UpcomingFlip) -> None:
        self._late = ()
        if flip.blank:
            self.draw(())
            return
        # An armed event with no flip of its own (TRIAL_START) flashes the
        # first flip after it, and a PHOTODIODE_FLASH row says so.
        self._late = tuple(name for name in flip.earlier if name in self._armed)
        self.draw((*flip.events, *self._late))

    def after_flip(self, t: float) -> Iterable[tuple[str, dict]]:
        if not self._late:
            return ()
        late, self._late = self._late, ()
        return (
            (
                FLASH_EVENT,
                {
                    "events": list(late),
                    "marks": "the first flip after these events, which have no flip of their own",
                },
            ),
        )

    def flip_done(self) -> None:
        pass

    def draw(self, pending_event_names: Iterable[str], *, force: bool = False) -> None:
        """Draw this frame's patch. ``pending_event_names`` are the events
        the upcoming flip carries, so "white" means "this flip is the one
        carrying that event". ``force``: white whatever the names are (the
        rig's photon check, on a rig that arms no event)."""
        white = force or any(name in self._armed for name in pending_event_names)
        if self._simulated:
            self.states.append(white)
            return
        # Colour rather than skip-drawing: an undrawn frame would let whatever
        # is behind the patch through and break the two-level signal.
        color = (1.0, 1.0, 1.0) if white else (-1.0, -1.0, -1.0)
        self._stim.fillColor = color
        self._stim.lineColor = color
        self._stim.draw()


def _corner_pos(screen: Screen, corner: Corner, size_px: int) -> tuple[float, float]:
    """Centre of the patch in centered px, flush against its corner."""
    half = size_px / 2.0
    x = screen.width_px / 2.0 - half
    y = screen.height_px / 2.0 - half
    return (
        -x if corner in ("tl", "bl") else x,
        y if corner in ("tl", "tr") else -y,
    )


def make_photodiode(
    display: DisplayBackend, screen: Screen, cfg: PhotodiodeConfig
) -> PhotodiodePatch:
    """Build the patch a rig config describes."""
    return PhotodiodePatch(
        display, screen, corner=cfg.corner, size_px=cfg.size_px, events=cfg.events
    )
