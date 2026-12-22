"""Eye-tracker backends and the one place a backend name is resolved.

``make_tracker`` is shared by session build and ``check-rig`` on purpose: a
clean check-rig is only predictive of a real session if it constructs the
exact same objects that session would.
"""

from __future__ import annotations

from pathlib import Path

from alhazen.config.models import EyeTrackerConfig
from alhazen.core.clock import Clock
from alhazen.devices.eyetracker.eyelink import EyeLinkTracker
from alhazen.devices.eyetracker.eyelink import is_missing_gaze as is_missing_gaze
from alhazen.devices.eyetracker.messages import TrackerMessageSubscriber
from alhazen.devices.eyetracker.mouse_sim import MouseSimTracker
from alhazen.devices.eyetracker.protocol import (
    CalibrationResult,
    CameraFrame,
    EyeTracker,
    GazeSample,
    HostShape,
)
from alhazen.devices.eyetracker.protocol import ProgressHook as ProgressHook
from alhazen.devices.eyetracker.scripted import ScriptedTracker as ScriptedTracker
from alhazen.devices.eyetracker.viewpixx import ViewPixxTracker
from alhazen.display.backend import DisplayBackend
from alhazen.display.screen import Screen
from alhazen.display.simulated import SimulatedDisplay
from alhazen.errors import ConfigError


def host_file_marker(data_root: Path, cfg: EyeTrackerConfig) -> Path:
    """Where review 2.3 kept a rig's marker for an EDF left on the EyeLink
    Host PC. Its directory is where the records are kept now, one per Host
    file under ``host-files/`` (host_files.py); a marker already there is
    still read."""
    return Path(data_root) / "eyelink" / f"{cfg.edf_host_filename}.on-host.json"


def make_tracker(
    cfg: EyeTrackerConfig,
    display: DisplayBackend | None,
    screen: Screen,
    clock: Clock,
    *,
    data_root: Path | None = None,
    for_check: bool = False,
    subject_kind: str | None = None,
) -> EyeTracker:
    """Construct the tracker a rig config names.

    ``data_root`` (the rig's) is where an EyeLink keeps a record of each EDF
    left on the Host PC (``host_files.py``), so that every later connect on
    this rig warns of it by name and opens a different one. Without it no
    record is kept.

    ``for_check`` (check-rig): an EyeLink opens the Host name kept for
    checks, which no session is given, and writes no record.

    ``subject_kind`` is the session's subject as its task declares ("human",
    "monkey"; None when undeclared, and for a caller with no session). A
    TRACKPixx3 gives an IR level above the human range only to a declared
    monkey on a rig that says ``species: nhp``.

    ``scripted`` is rejected here rather than quietly falling back: it is a
    test double whose trajectory can only be supplied in code, so a rig YAML
    naming it is a broken config, and a session that "ran" on replayed gaze
    would be worse than one that refused to start.
    """
    if cfg.backend == "eyelink":
        guard = host_file_marker(data_root, cfg) if data_root is not None else None
        return EyeLinkTracker(
            cfg, display, screen, clock, host_file_guard=guard, for_check=for_check
        )
    if cfg.backend == "viewpixx":
        return ViewPixxTracker(cfg, display, screen, clock, subject_kind=subject_kind)
    if cfg.backend == "mouse_sim":
        if display is None:
            raise ConfigError(
                "eyetracker backend 'mouse_sim' needs an open display to read the mouse from"
            )
        if isinstance(display, SimulatedDisplay):
            # PsychoPy's Mouse reads a real window; handed the simulated
            # display's stand-in it fails inside PsychoPy with an
            # AttributeError. The modes settle this before a session is built
            # (modes/session.py rig_for_mode); this is for every other caller.
            raise ConfigError(
                "eyetracker backend 'mouse_sim' reads the mouse cursor over a window, and a "
                "simulated display has none. Use a rig with a screen, or simulate the tracker "
                "with the task's autopilot (--simulate tracker --gaze autopilot, or --mode "
                "simulate)."
            )
        return MouseSimTracker(display, screen, clock, cfg)
    raise ConfigError(
        f"eyetracker backend {cfg.backend!r} is test-only: it replays a gaze trajectory that "
        f"only test code can supply. Use 'eyelink' or 'viewpixx' on the rig, or 'mouse_sim' "
        f"for development."
    )


# `__all__` holds only the names docs/reference.md lists as public (a test in
# tests/unit/test_docs_snippets.py holds it to that). The backends, and
# `make_tracker` that picks one, are internal (the rig config chooses the
# backend), as are the `X as X` imports above: all stay importable from here,
# for code that already imports them this way, but are not exported.
__all__ = [
    "CalibrationResult",
    "CameraFrame",
    "EyeTracker",
    "GazeSample",
    "HostShape",
    "TrackerMessageSubscriber",
]
