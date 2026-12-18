"""The rig testing tasks: real alhazen tasks that exercise a rig's devices.

Each one runs ordinary trials through the same session, device and event code
an experiment uses, so what it checks is the rig as a session drives it, not a
device opened on its own (``alhazen check-rig``) or a calibration
(``--mode measure``). None of them holds a value that belongs to one lab: the
lines, channels, voltages and photodiode corner come from the rig config, and
the reward train from the parameters (``alhazen rig-test --reward-train``).

``alhazen rig-test`` runs them and reads their runs back
(:mod:`alhazen.rigtests.analysis`). A rig names its sync lines with its own
experiments' event names (TRIAL_START, STIM_ON, ...), which a task must
declare, so the command runs each task through :func:`for_rig`, which adds the
rig's names to the task's vocabulary. docs/rig-tests.md says what each test
claims.
"""

from __future__ import annotations

from typing import Any, ClassVar

import numpy as np

from alhazen.config.models import Duration, Model, RewardPulses
from alhazen.core.events import RESERVED_EVENTS, EventSchema
from alhazen.core.trial import CircleRegion, outcomes
from alhazen.display.frames import FrameTimeline
from alhazen.paradigms.base import Condition
from alhazen.paradigms.config import SchedulerConfig
from alhazen.stimuli.base import NullStimulus
from alhazen.stimuli.fixation import make_fixation
from alhazen.task import phases
from alhazen.task.plan import TrialPlan, TrialSetup
from alhazen.task.reward_policy import RewardPolicy
from alhazen.task.task import Task

# Event names the tests themselves emit. Prefixed so they can never collide
# with an experiment's own names on a rig's sync map.
FLASH = "RT_FLASH"
CUE = "RT_CUE"
LINE_TEST = "RT_LINE"


# ------------------------------------------------------------------ stimuli


class _Rect:
    """A filled rectangle in centred pixels (PsychoPy)."""

    def __init__(
        self, display: Any, size_px: tuple[float, float], pos=(0.0, 0.0), color=(1.0, 1.0, 1.0)
    ) -> None:
        from psychopy import visual

        self._stim = visual.Rect(
            display.window,
            width=size_px[0],
            height=size_px[1],
            pos=pos,
            fillColor=color,
            lineColor=color,
            units="pix",
        )

    def update(self, dt: float) -> None:
        return

    def draw(self) -> None:
        self._stim.draw()


class _Checker:
    """A square-wave checkerboard, ``n`` checks a side (PsychoPy)."""

    def __init__(self, display: Any, side_px: float, n: int, pos=(0.0, 0.0)) -> None:
        from psychopy import visual

        checks = np.kron((np.indices((n, n)).sum(axis=0) % 2) * 2.0 - 1.0, np.ones((1, 1)))
        self._stim = visual.ImageStim(
            display.window,
            image=checks,
            size=(side_px, side_px),
            pos=pos,
            units="pix",
            interpolate=False,
        )

    def update(self, dt: float) -> None:
        return

    def draw(self) -> None:
        self._stim.draw()


def _rect(setup: TrialSetup, name: str, size_px, pos=(0.0, 0.0), color=(1.0, 1.0, 1.0)):
    if setup.display.kind == "simulated":
        return NullStimulus(name)
    return _Rect(setup.display, size_px, pos, color)


def _checker(setup: TrialSetup, side_px: float, n: int, pos=(0.0, 0.0)):
    if setup.display.kind == "simulated":
        return NullStimulus("checker")
    return _Checker(setup.display, side_px, n, pos)


# ------------------------------------------------------------------ base


class RigTestTask(Task):
    """What every rig test shares: its key (rt1..rt6), the rig's event names
    (set by :func:`for_rig`), and a simulated subject for the bench, who looks
    at the fixation point and then the target, as the autopilot does."""

    rig_test: ClassVar[str] = ""
    rig_event_names: ClassVar[tuple[str, ...]] = ()
    diode_event_names: ClassVar[tuple[str, ...]] = ()

    def simulation(self, seed: int) -> Any:
        from alhazen.devices.automated import AutomatedGazeTracker
        from alhazen.modes.simulation import Simulation

        return Simulation(
            tracker=AutomatedGazeTracker(),
            describe={"seed": seed, "source": "alhazen.devices.automated"},
        )


# ------------------------------------------------------------------ the rig's names


def for_rig(task_class: type[Task], rig: Any) -> type[Task]:
    """``task_class`` with the rig's own event names added to its vocabulary.

    A rig's ``sync.event_lines`` and ``display.photodiode.events`` name the
    events of the experiments it runs, and the session refuses a name its
    task does not declare. A rig test declares them all, so every line the
    rig has is built; RT4 (:class:`RigEventsTask`) also sends each of them.
    """
    names: list[str] = list(rig_event_names(rig))
    base = task_class.events
    extra = [n for n in names if n not in base.all_names]
    if not extra and not names:
        return task_class
    declared = tuple(sorted(base.declared)) + tuple(extra)
    return type(
        task_class.__name__,
        (task_class,),
        {
            "events": EventSchema(declared),
            "__module__": task_class.__module__,
            "rig_event_names": tuple(names),
            "diode_event_names": tuple(diode_events(rig)),
        },
    )


def diode_events(rig: Any) -> list[str]:
    """The events the rig's photodiode patch flashes on (display.photodiode.events)."""
    display = getattr(rig, "display", None)
    diode = getattr(display, "photodiode", None) if display is not None else None
    return list(getattr(diode, "events", None) or [])


def flash_event(diode_names: tuple[str, ...] | list[str]) -> str:
    """The event RT1 flashes the patch with: the rig's own armed event (the
    patch lights only on those), else RT_FLASH, which no patch is armed on."""
    for name in diode_names:
        if name not in RESERVED_EVENTS:
            return name
    return FLASH


def rig_event_names(rig: Any) -> list[str]:
    """Every event name the rig's sync lines, visual trigger and photodiode carry,
    in the rig file's order."""
    names: list[str] = []
    devices = getattr(rig, "devices", None)
    sync = getattr(devices, "sync", None) if devices is not None else None
    for name in getattr(sync, "event_lines", None) or {}:
        if name not in names:
            names.append(name)
    trigger = getattr(sync, "visual_trigger", None) if sync is not None else None
    for name in getattr(trigger, "event_bits", None) or {}:
        if name not in names:
            names.append(name)
    display = getattr(rig, "display", None)
    diode = getattr(display, "photodiode", None) if display is not None else None
    for name in getattr(diode, "events", None) or []:
        if name not in names:
            names.append(name)
    return names


# ------------------------------------------------------------------ RT1 display


class DisplayParams(Model):
    timing_frames: int = 300  # frames of the timing trial
    timing_flash_every: int = 30  # a photodiode flash every this many frames in it
    codes: list[int] = [1, 2, 3]  # flashes per coded trial, to find the diode's input
    code_gap_ms: float = 100.0  # between flashes within a code (bursts need > 350 ms between them)
    code_repeats: int = 4
    ruler_dva: float = 10.0
    ruler_width_dva: float = 0.2
    checker_dva: float = 6.0
    checker_n: int = 12
    iti: Duration = Duration(ms=500)
    paradigm: SchedulerConfig = SchedulerConfig(kind="constant", n_per_condition=1)


class RigDisplayTask(RigTestTask):
    """RT1: frame timing, the photodiode patch, a ruler bar and a checkerboard.

    One timing trial of ``timing_frames`` frames, flashing the photodiode on
    every ``timing_flash_every``-th, then coded trials that flash it 1, 2, 3
    times: a recording that shows those bursts on one analog input names the
    input the diode is wired to (analysis.find_diode_channel). A flash is the
    rig's own armed photodiode event (:func:`flash_event`), so the patch is
    the rig's, in its corner, and the same event's sync line pulses with it.
    """

    name = "rig-display"
    rig_test = "rt1"
    events = EventSchema((FLASH, "RT_SCREEN_ON"))
    outcomes = outcomes(SHOWN=dict(completed=True, success=True))
    params_model = DisplayParams

    def conditions(self, rng: np.random.Generator) -> list[Condition]:
        p: DisplayParams = self.params  # type: ignore[assignment]
        conds = [Condition({"kind": "timing", "code": 0})]
        for _ in range(p.code_repeats):
            conds += [Condition({"kind": "code", "code": int(c)}) for c in p.codes]
        return conds

    def make_source(self, params: Any, rng: np.random.Generator):
        from alhazen.paradigms.base import SimpleSequence

        # Fixed order: timing first, then the codes in the order given, so a
        # recording can be read by eye as well as by analysis.
        return SimpleSequence(self.conditions(rng), rng=rng, shuffle=False)

    def build_trial(self, setup: TrialSetup) -> TrialPlan:
        p: DisplayParams = self.params  # type: ignore[assignment]
        screen = setup.screen
        cond = setup.condition.params
        flash = flash_event(self.diode_event_names)
        if cond["kind"] == "timing":
            n = p.timing_frames
            timeline = FrameTimeline(n).show("ruler", 0).show("checker", 0)
            timeline.event(0, "RT_SCREEN_ON")
            for k in range(0, n, max(1, p.timing_flash_every)):
                timeline.event(k, flash, {"k": k})
        else:
            code = int(cond["code"])
            gap = max(2, round(p.code_gap_ms * setup.refresh_rate_hz / 1000.0))
            n = (code + 1) * gap
            timeline = FrameTimeline(n).show("ruler", 0)
            timeline.event(0, "RT_SCREEN_ON")
            for i in range(code):
                timeline.event((i + 1) * gap - gap // 2, flash, {"code": code, "i": i})
        ruler_px = screen.deg2px(p.ruler_dva)
        stimuli = {
            "ruler": _rect(
                setup,
                "ruler",
                (ruler_px, max(2.0, screen.deg2px(p.ruler_width_dva))),
                pos=(0.0, -screen.deg2px(4.0)),
            ),
            "checker": _checker(setup, screen.deg2px(p.checker_dva), p.checker_n),
        }
        return TrialPlan(
            phases=[phases.FrameSequence(timeline, then=self.outcomes["SHOWN"])],
            stimuli=stimuli,
            record={
                "rt_kind": cond["kind"],
                "rt_code": int(cond["code"]),
                "rt_flash": flash,
                "rt_ruler_px": round(float(ruler_px), 2),
            },
        )


# ------------------------------------------------------------------ RT2 tracker


class TrackerParams(Model):
    n_targets: int = 8
    eccentricity_dva: float = 8.0
    fix_size_dva: float = 0.3
    fix_window_dva: float = 2.0
    target_size_dva: float = 0.5
    target_window_dva: float = 3.0
    acquire_timeout: Duration = Duration(ms=3000)
    fixation_hold: Duration = Duration(ms=500)
    response_timeout: Duration = Duration(ms=1000)
    landing_timeout: Duration = Duration(ms=500)
    target_hold: Duration = Duration(ms=300)
    iti: Duration = Duration(ms=300)
    paradigm: SchedulerConfig = SchedulerConfig(kind="constant", n_per_condition=5)


class RigTrackerTask(RigTestTask):
    """RT2: fixate, saccade to one of ``n_targets`` targets on a circle, hold.

    With a person it tests the tracker end to end; on the bench (the
    autopilot in place of the eye) it tests the gaze-contingent logic, the
    events and the tracker messages without anyone at the screen.
    """

    name = "rig-tracker"
    rig_test = "rt2"
    events = EventSchema(("FIX_ON", "FIX_ACQUIRED", "STIM_ON", "SACCADE_ONSET", "LANDED"))
    outcomes = outcomes(
        CORRECT=dict(completed=True, success=True),
        MISSED_TARGET=dict(completed=True, success=False),
        FIX_NOT_ACQUIRED=dict(completed=False),
        FIX_BREAK=dict(completed=False),
        NO_SACCADE=dict(completed=False),
    )
    params_model = TrackerParams

    def conditions(self, rng: np.random.Generator) -> list[Condition]:
        p: TrackerParams = self.params  # type: ignore[assignment]
        return [
            Condition({"angle_deg": round(360.0 * k / p.n_targets, 3)}) for k in range(p.n_targets)
        ]

    def build_trial(self, setup: TrialSetup) -> TrialPlan:
        p: TrackerParams = self.params  # type: ignore[assignment]
        hz = setup.refresh_rate_hz
        screen = setup.screen
        a = np.deg2rad(float(setup.condition.params["angle_deg"]))
        tx, ty = p.eccentricity_dva * np.cos(a), p.eccentricity_dva * np.sin(a)
        target_pos = (screen.deg2px(tx), screen.deg2px(ty))
        return TrialPlan(
            phases=[
                phases.AcquireFixation(
                    timeout_s=p.acquire_timeout.seconds(hz),
                    on_timeout=self.outcomes["FIX_NOT_ACQUIRED"],
                ),
                phases.HoldFixation(
                    duration_s=p.fixation_hold.seconds(hz), on_break=self.outcomes["FIX_BREAK"]
                ),
                phases.StimulusResponse(
                    stimulus_key="target",
                    depart_region="fixation",
                    timeout_s=p.response_timeout.seconds(hz),
                    on_timeout=self.outcomes["NO_SACCADE"],
                    response_event="SACCADE_ONSET",
                    concurrent=["fixation"],
                ),
                phases.LandingCheck(
                    region="target",
                    timeout_s=p.landing_timeout.seconds(hz),
                    on_hit=self.outcomes["CORRECT"],
                    on_miss=self.outcomes["MISSED_TARGET"],
                    stimulus_keys=["target"],
                ),
            ],
            stimuli={
                "fixation": make_fixation(setup.display, screen, p.fix_size_dva),
                "target": make_fixation(setup.display, screen, p.target_size_dva, pos=target_pos),
            },
            regions={
                "fixation": CircleRegion((0.0, 0.0), screen.deg2px(p.fix_window_dva)),
                "target": CircleRegion(target_pos, screen.deg2px(p.target_window_dva)),
            },
            record={"target_x_dva": round(float(tx), 4), "target_y_dva": round(float(ty), 4)},
        )


# ------------------------------------------------------------------ RT3 reward


class RewardTestParams(Model):
    # The train a paid trial asks for. A rig's own shape is given here, never
    # assumed (alhazen rig-test --reward-train N,WIDTH,GAP).
    train: RewardPulses = RewardPulses(n_pulses=2, pulse_ms=100, inter_pulse_ms=300)
    pattern: list[str] = ["paid", "withheld", "paid", "paid", "withheld", "paid"]
    repeats: int = 2
    cue_frames: int = 30
    after_ms: int = 1200  # waited after each trial, so every train finishes
    iti: Duration = Duration(ms=1200)
    paradigm: SchedulerConfig = SchedulerConfig(kind="constant", n_per_condition=1)


class RigRewardTask(RigTestTask):
    """RT3: trials that pay the configured train and trials that pay nothing.

    No gaze: the outcome is the trial's condition, so the reward path is
    tested alone, in a fixed order, and the recording (with RT4's lines) can
    be read trial by trial. Bench: the pump on a dummy load.
    """

    name = "rig-reward"
    rig_test = "rt3"
    events = EventSchema((CUE,))
    outcomes = outcomes(
        PAID=dict(completed=True, success=True), WITHHELD=dict(completed=True, success=False)
    )
    params_model = RewardTestParams
    rig_event_names: ClassVar[tuple[str, ...]] = ()

    def __init__(self, params: Any) -> None:
        super().__init__(params)
        # Per instance: the train is a parameter, not a property of the class.
        self.reward = RewardPolicy(by_outcome={"PAID": params.train})  # type: ignore[misc]

    def conditions(self, rng: np.random.Generator) -> list[Condition]:
        p: RewardTestParams = self.params  # type: ignore[assignment]
        return [Condition({"pay": kind == "paid"}) for _ in range(p.repeats) for kind in p.pattern]

    def make_source(self, params: Any, rng: np.random.Generator):
        from alhazen.paradigms.base import SimpleSequence

        return SimpleSequence(self.conditions(rng), rng=rng, shuffle=False)

    def build_trial(self, setup: TrialSetup) -> TrialPlan:
        p: RewardTestParams = self.params  # type: ignore[assignment]
        pay = bool(setup.condition.params["pay"])
        timeline = FrameTimeline(p.cue_frames).show("cue", 0)
        timeline.event(0, CUE, {"pay": pay})
        side = setup.screen.deg2px(2.0)
        color = (0.2, 0.9, 0.2) if pay else (0.6, 0.6, 0.6)
        return TrialPlan(
            phases=[
                phases.FrameSequence(timeline, then=self.outcomes["PAID" if pay else "WITHHELD"])
            ],
            stimuli={"cue": _rect(setup, "cue", (side, side), color=color)},
            record={"rt_pay": pay},
        )


# ------------------------------------------------------------------ RT4 event lines


class EventsParams(Model):
    repeats: int = 10
    gap_frames: int = 6  # frames between one line's event and the next's
    iti: Duration = Duration(ms=300)
    paradigm: SchedulerConfig = SchedulerConfig(kind="constant", n_per_condition=1)


class RigEventsTask(RigTestTask):
    """RT4: every event the rig maps to a line, sent once per trial in a fixed order.

    Trial k sends the rig's events one by one, ``gap_frames`` apart, so each
    line carries one pulse per trial at a known frame. A recording read
    against the run then shows every line by name: missing, swapped or
    doubled (analysis.analyze_events). With no rig names it sends RT_LINE.
    """

    name = "rig-events"
    rig_test = "rt4"
    events = EventSchema((LINE_TEST,))
    outcomes = outcomes(SENT=dict(completed=True, success=True))
    params_model = EventsParams
    rig_event_names: ClassVar[tuple[str, ...]] = ()

    def sent_names(self) -> list[str]:
        """The rig's own event names this task sends: the reserved ones
        (TRIAL_START, REWARD, ...) are the framework's to emit and already
        go out on every trial."""
        own = [
            n
            for n in self.rig_event_names
            if n not in RESERVED_EVENTS and n in type(self).events.declared
        ]
        return own or [LINE_TEST]

    def conditions(self, rng: np.random.Generator) -> list[Condition]:
        p: EventsParams = self.params  # type: ignore[assignment]
        return [Condition({"rep": r}) for r in range(p.repeats)]

    def make_source(self, params: Any, rng: np.random.Generator):
        from alhazen.paradigms.base import SimpleSequence

        return SimpleSequence(self.conditions(rng), rng=rng, shuffle=False)

    def build_trial(self, setup: TrialSetup) -> TrialPlan:
        p: EventsParams = self.params  # type: ignore[assignment]
        names = self.sent_names()
        n = (len(names) + 1) * p.gap_frames
        timeline = FrameTimeline(n)
        for i, name in enumerate(names):
            timeline.event((i + 1) * p.gap_frames, name, {"rt_line_order": i})
        return TrialPlan(
            phases=[phases.FrameSequence(timeline, then=self.outcomes["SENT"])],
            record={"rt_lines": ",".join(names)},
        )


# ------------------------------------------------------------------ RT5 / RT6


class RehearsalParams(TrackerParams):
    train: RewardPulses = RewardPulses(n_pulses=2, pulse_ms=100, inter_pulse_ms=300)
    paradigm: SchedulerConfig = SchedulerConfig(kind="constant", n_per_condition=3)


class RigRehearsalTask(RigTrackerTask):
    """RT6: the tracker task with everything on at once — display and
    photodiode, tracker, reward on CORRECT, event lines and the recording.
    Its analysis answers, per trial, what reward was asked for and what
    happened, when the target reached the screen, and at which recording
    sample each event landed."""

    name = "rig-rehearsal"
    rig_test = "rt6"
    params_model = RehearsalParams

    def __init__(self, params: Any) -> None:
        super().__init__(params)
        self.reward = RewardPolicy(by_outcome={"CORRECT": params.train})  # type: ignore[misc]


class RecordingParams(EventsParams):
    repeats: int = 20


class RigRecordingTask(RigEventsTask):
    """RT5: RT4's line pattern for 20 trials, run with the recorder on, so the
    recording can be checked against the session: it exists, its streams run
    at their rates, and the trials and events recovered from it are the ones
    the session logged."""

    name = "rig-recording"
    rig_test = "rt5"
    params_model = RecordingParams


TASKS: dict[str, type[Task]] = {
    "rt1": RigDisplayTask,
    "rt2": RigTrackerTask,
    "rt3": RigRewardTask,
    "rt4": RigEventsTask,
    "rt5": RigRecordingTask,
    "rt6": RigRehearsalTask,
}
