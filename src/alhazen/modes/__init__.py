"""The six ways to start an experiment.

Every experiment needs the same six, and before this package each one wrote
them again: a viewer for the stimulus, an autopilot for the session, a ruler
check for the display, a hand-edited copy of the config for a short run, a
movie writer for the lab meeting, and the session itself. The six below are
the same six, written once.

    measure   is this rig telling the truth? (display, keys, tracker)
    demo      look at the stimulus, with nothing else running
    movie     write the stimulus to files, for a demo you can send
    simulate  the whole session, with nobody in the chair
    test      the whole session, with a person in it and fewer trials
    run       the experiment
    training  one stage of the experiment's monkey training ladder

The seventh, training, came later (2.13): it runs the stage of a training
ladder the operator chose (``--stage``; alhazen.training.ladder) on the rig
as run mode drives it, pays only that stage's success, and files the session
under its own root, ``<data_root>-training/<ladder>/<stage>/``, never the
experiment's.

Three of them — simulate, test, run — are one code path with different
arguments, because that is the property that makes a rehearsal worth
anything: a test run that went through different wiring from the real session
would rehearse the wrong thing. What differs between them is the trial
counts, who supplies the gaze and the keypresses, and which directory the
data lands in. Nothing else.

The other three are their own programs, because none of them runs trials at
all — and one of them, movie, never even opens a window.

Every mode runs on every rig. A rig file describes a machine — its panel,
its devices, where its data goes — and says nothing about what you are about
to do on it; that is the mode's business. So a mode that cannot use what the
rig has (simulate, on a rig with a real tracker) substitutes for it and says
so, rather than asking for a second rig file with the device left out. Two
flags override the machine itself: ``--headless`` (simulate with no window,
for CI and ssh) and ``--mouse`` (test with the mouse cursor as gaze, on a rig
whose tracker is off). Each is honoured by exactly one mode and refused by
name everywhere else — see :func:`flag_refusal`.

The one thing a rig says about modes is whether real data may be collected
on it at all. Run mode refuses a development rig (``real_data: false``: the
shared laptop, the mac, the lab rehearsal) before anything is written — see
:func:`real_data_refusal`.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from enum import Enum
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # annotations only: this module stays importable without pydantic models
    from alhazen.config.models import RigConfig
    from alhazen.config.rigs import RigRef
    from alhazen.modes.simulation import SimulateChoice


class Mode(str, Enum):
    """How a session was started. Recorded in the run's snapshot, so data can
    never be read back without knowing which of these produced it."""

    MEASURE = "measure"
    DEMO = "demo"
    MOVIE = "movie"
    SIMULATE = "simulate"
    TEST = "test"
    RUN = "run"
    TRAINING = "training"

    @property
    def writes_real_data(self) -> bool:
        """Whether this mode's output belongs in the rig's own data root.

        Only ``run`` does. Test and simulate write real files in real formats
        — that is what makes them useful to rehearse an analysis with — and
        that is exactly why they must not land where the analysis looks for
        subjects.
        """
        return self is Mode.RUN

    @property
    def runs_trials(self) -> bool:
        return self in (Mode.SIMULATE, Mode.TEST, Mode.RUN, Mode.TRAINING)

    @property
    def drives_subject(self) -> bool:
        """Whether a real subject sits in the chair, on the rig as written.

        Run and training both do: the rig's tracker, reward line and sync are
        driven exactly as the rig file says, and a development rig is refused
        (`real_data_refusal`). They differ in where the data goes — the
        experiment's data root, or the training root (``writes_real_data``
        stays run's alone).
        """
        return self in (Mode.RUN, Mode.TRAINING)

    @property
    def summary(self) -> str:
        return MODE_SUMMARIES[self]


MODE_SUMMARIES = {
    Mode.MEASURE: "measure what this rig actually does: display, response keys, eye tracker",
    Mode.DEMO: "look at the stimulus, with no trials and no data",
    Mode.MOVIE: "write the stimulus to movie files, for a demo you can send",
    Mode.SIMULATE: "the whole session, driven by a simulated subject",
    Mode.TEST: "the whole session with fewer trials, for a person to sit through once",
    Mode.RUN: "the experiment",
    Mode.TRAINING: "one stage of the monkey training ladder, paid on that stage's success",
}

# Test mode on a rig whose display is simulated, with nobody simulated to
# supply gaze. Refused for every task and every tracker: a person cannot sit
# through a session with no window, and a task that waits for fixation would
# time out and be served the same trial again without end. One sentence, said
# by rig_for_mode, which the command line, the workspace's launch and the
# duration estimate all go through.
TEST_NEEDS_A_WINDOW = (
    "test mode is for a person to sit through, and this rig's display is simulated, so "
    "there is no window to sit at: use Simulate (--mode simulate --headless), or point "
    "--rig at a machine with a screen."
)


def window_refusal(mode: Mode, *, simulated_display: bool, autopilot: bool) -> str | None:
    """Why ``mode`` cannot run on a rig with no window — or None when it can.

    ``simulated_display`` is the rig's display as the launch will drive it;
    ``autopilot`` is whether the task's autopilot plays the subject
    (``--simulate tracker --gaze autopilot``, ``--simulate all --gaze
    autopilot``). Called by ``rig_for_mode`` and by the workspace before it
    files a run, so both say the same sentence.
    """
    if mode is Mode.TEST and simulated_display and not autopilot:
        return TEST_NEEDS_A_WINDOW
    return None


# Why each of the other five modes cannot take --headless. Spelled out per
# mode rather than as one generic refusal: "demo cannot run headless" is
# obvious, but "test cannot" is a question, and the answer is the point.
_NOT_HEADLESS = {
    Mode.MEASURE: "measure mode measures the real panel, so there has to be one",
    Mode.DEMO: "demo mode exists to look at the stimulus on a real panel",
    Mode.MOVIE: "movie mode never opens a window, so there is nothing to make headless",
    Mode.TEST: "test mode is for a person to sit through, and a person needs a window",
    Mode.RUN: "run mode records real data, and a subject needs a window",
    Mode.TRAINING: "training mode trains a real subject, who needs a window",
}

# Why each of the other modes cannot take --mouse.
_NOT_MOUSE = {
    Mode.MEASURE: "measure mode measures the rig's own tracker, and the mouse is not one",
    Mode.DEMO: "demo mode reads no gaze",
    Mode.MOVIE: "movie mode reads no gaze",
    Mode.SIMULATE: "simulate mode's gaze comes from the task's own autopilot",
    Mode.RUN: "run mode records real data, so its gaze must come from the rig's tracker",
    Mode.TRAINING: "training mode pays for real gaze, so it must come from the rig's tracker",
}


# Why each of the other four modes cannot take a calibration-target choice.
_NOT_CALIBRATING = {
    Mode.MEASURE: "measure mode never calibrates",
    Mode.DEMO: "demo mode never calibrates",
    Mode.MOVIE: "movie mode never calibrates",
    Mode.SIMULATE: "simulate mode stands the tracker down, so nothing is calibrated",
}
CALIBRATION_FLAGS = (
    "--calibration-preset/--calibration-target/--calibration-images/--calibration-motion"
)


# Why each mode that runs no trials cannot take --simulate.
_NOT_SIMULATING = {
    Mode.MEASURE: "measure mode measures the rig's own devices",
    Mode.DEMO: "demo mode drives no device but the display",
    Mode.MOVIE: "movie mode drives no device at all",
}


def flag_refusal(
    mode: Mode,
    *,
    headless: bool = False,
    mouse: bool = False,
    calibration: bool = False,
    simulate: SimulateChoice | None = None,
) -> str | None:
    """Why ``mode`` cannot honour the flags asked for — or None when it can.

    ``simulate`` is the launch's choice of devices to stand in for
    (``--simulate``, ``--gaze``; alhazen.modes.simulation.SimulateChoice):
    any mode that runs trials takes it. ``--headless`` needs the task's
    autopilot as the subject — ``--gaze autopilot``, or simulate mode, the
    older way to say the same — because a person needs a window. ``--mouse``
    is test mode's older way to say ``--simulate tracker --gaze mouse``.
    ``calibration`` is any of the calibration-target flags, which choose what
    the rig's own tracker draws when it calibrates: run and test only, and
    not when that tracker is simulated.
    The check is one function, called by the command line before anything
    loads and by ``build_mode_session`` before anything is wired, so a flag
    a mode cannot honour is refused with the reason and never silently
    ignored: an experimenter who typed ``--headless`` and got a window would
    not know which of the two the data came from.
    """
    if simulate:
        if mode in _NOT_SIMULATING:
            return (
                f"--simulate: only a mode that runs trials (run, test, training) stands in for "
                f"a device — {_NOT_SIMULATING[mode]}"
            )
        if mode is Mode.SIMULATE:
            return (
                "--simulate: simulate mode already stands in for every device, with the task's "
                "autopilot as the subject. Say it one way: --mode test --simulate all "
                "--gaze autopilot"
            )
        if mouse:
            return (
                "--simulate: --mouse already stands the mouse in for the eye tracker. Say it "
                "one way: --simulate tracker --gaze mouse"
            )
        if headless and not simulate.autopilot:
            return (
                "--headless: a session with no window needs the task's autopilot as its "
                "subject (--simulate tracker --gaze autopilot, or --simulate all --gaze "
                "autopilot) — a person, or a mouse cursor, needs a window"
            )
        if calibration and "tracker" in simulate.devices:
            return (
                f"{CALIBRATION_FLAGS}: --simulate stands in for the rig's eye tracker, and a "
                f"stand-in has no calibration to draw a target in"
            )
    elif headless and mode is not Mode.SIMULATE:
        return (
            f"--headless: a session runs without a window only with the task's autopilot as "
            f"its subject (--simulate all --gaze autopilot, or simulate mode) — "
            f"{_NOT_HEADLESS[mode]}"
        )
    if mouse and mode is not Mode.TEST:
        return f"--mouse: only test mode takes the mouse cursor as gaze — {_NOT_MOUSE[mode]}"
    if calibration and mode in _NOT_CALIBRATING:
        return (
            f"{CALIBRATION_FLAGS}: only run and test calibrate the rig's eye tracker (and "
            f"training, which drives it as run does) — "
            f"{_NOT_CALIBRATING[mode]}"
        )
    if calibration and mouse:
        return (
            f"{CALIBRATION_FLAGS}: --mouse replaces the rig's eye tracker with the mouse, which "
            f"has no calibration to draw a target in"
        )
    return None


# Where the rule below and its one exception are written up. Every refusal
# points there, because the exception is a file to write, and a person who has
# just been refused needs to know which file and why it is not a flag.
REAL_DATA_DOCS = "docs/rigs.md §5"


def real_data_refusal(
    mode: Mode,
    rig: RigConfig,
    ref: RigRef | None = None,
    *,
    instead: Callable[[], Sequence[str]] = tuple,
) -> str | None:
    """Why ``mode`` may not run on ``rig`` — or None when it may.

    A mode that writes real data (run) may not run on a development rig: one
    whose settings say ``real_data: false`` (docs/rigs.md §5). Every run.py
    starts on the shared laptop when no ``--rig`` is given, and run mode
    drives a rig exactly as written, so a forgotten ``--rig`` used to record a
    session with no tracker into the real data root — junk, filed where the
    analysis looks for subjects. Every other mode takes a development rig as
    it always has: rehearsing is what one is for.

    One function, like :func:`flag_refusal`, called by everything that can
    start a run-mode session — the command line as soon as the rig is read,
    ``build_mode_session`` for code that starts one itself, the experiment
    workspace before a launch — so the rule and its words live in one place.
    Each caller refuses before it writes or connects anything, which is why
    the message can say that nothing was.

    ``ref`` names the rig in the message and decides what the exception is: a
    shared rig is extended by a file of the experiment's own, an experiment
    rig gets one line added. None, for a rig built in code, names neither.
    ``instead`` returns the caller's own lines on what to do instead — the
    command line names ``--rig`` and ``--mode``, the workspace its menus —
    and is called only for a session that is refused, because finding the
    rigs that do collect reads every rig file.
    """
    if not mode.drives_subject or rig.real_data:
        return None
    if ref is None:
        who = "this rig"
        on_purpose = "give the experiment a rig file of its own that says `real_data: true`"
    elif ref.source == "alhazen":
        who = f"{ref.spec} (alhazen's shared rig)"
        on_purpose = (
            f"give the experiment its own configs/rig-{ref.name}.yaml saying "
            f"`extends: {ref.name}` and `real_data: true`"
        )
    else:
        who = f"{ref.name} ({ref.path})"
        on_purpose = f"write `real_data: true` in {ref.path}, with a comment saying why"
    what = "records real data" if mode is Mode.RUN else "drives a real subject"
    lines = [
        f"{mode.value} mode {what}, and {who} is a development rig: its settings "
        f"say `real_data: false`. Nothing was started and nothing was written.",
        *instead(),
        f"To record real data on this machine on purpose, {on_purpose} ({REAL_DATA_DOCS}).",
    ]
    # One line per thing to read, the later ones indented under the first, so
    # the refusal reads as a heading and its remedies on a terminal and in the
    # workspace's banner alike.
    return "\n  ".join(lines)


# `__all__` holds only the names docs/reference.md lists as public (a test in
# tests/unit/test_docs_snippets.py holds it to that). The other names defined
# here are internal: importable, but not exported.
__all__ = ["Mode"]
