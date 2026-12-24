"""SessionRunner: the outer loop an experimenter actually starts.

Contract, in order:

1. The config snapshot is written *before anything else* — a session that
   crashes still documents what it was trying to run — together with the
   rest of the run's record of itself: session.json, and byte copies of the
   rig and params files (session/identity.py), all or none. A session whose
   snapshot cannot be written never started: teardown releases its devices,
   writes nothing into its run directory, and removes the folders the
   builder made for it (``SessionPaths.discard_unused``).
2. File logging attaches at the root logger so every module's logging lands
   in this run's ``session.log``; then the recording pointer is written, if
   the rig names a recorder, and the subject is registered.
3. Loop: ask the paradigm for a condition, build the trial through the
   task's ``build_trial``, open the tracker's recording segment (and close it
   in a ``finally``), run it through the engine and let its mid-trial reward
   deliveries finish, tell the scheduler how it
   went (for **every** outcome — the scheduler alone decides re-queueing),
   pay what it earned, record the measurement (for every outcome except
   PAUSED, which produced none), wait out the ITI. A trial lost to a system
   fault — dropped frames, a tracker that stopped — is re-served like any
   non-completed trial, but paid all the same and held against nobody
   (``TrialResult.lost_to_fault``).
4. However the session ends (in the loop, or in any step before it that
   set the session up), teardown attempts *every* step — a session is
   unrepeatable work, so writing the trials table must survive a display
   that fails to close, and vice versa. Step errors are logged and collected;
   the first is re-raised only if no other exception is already propagating.
   A Ctrl-C abandons only the step it lands in (a second one abandons the
   rest), and is raised when teardown is done. A step that fails makes the
   run "failed" everywhere it is recorded: the database, the saved
   live monitor, and a closing "session end: FAILED in teardown" line.

This module keeps the loop and the lifecycle. Three decisions the loop
consults live beside it, built by the runner from its own arguments: when a
streak of bad trials pauses the session (session/streaks.py), what a trial
earned and paying it (session/reward_payer.py), and resolving a pause
(session/pause_control.py).
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from collections import Counter, deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal

import numpy as np

from alhazen.config.models import (
    DEFAULT_MAX_CONSECUTIVE_DROPOUTS,
    ERROR_TIMEOUT_AFTER,
    ITI_TIMED_FROM,
    SessionConfig,
)
from alhazen.config.reward_calibration import load_reward_calibration
from alhazen.core.clock import Clock
from alhazen.core.commands import DEFAULT_KEYMAP, LOCAL_SOURCE, Command, CommandSource
from alhazen.core.engine import QuitRequested, TrialEngine, TrialResult
from alhazen.core.events import Event, EventBus
from alhazen.core.trial import (
    ABORTED,
    CANCELLED_BY_LINE_FAULT,
    FAULT_DROPPED_FRAMES,
    FAULT_REWARD_LINE,
    FAULT_TRACKER_STOPPED,
    NO_FAULT,
    PAUSED,
    CircleRegion,
    Outcome,
    TrialContext,
)
from alhazen.data.exposure import ExposureView
from alhazen.data.journal import RunJournal, sync_directory
from alhazen.data.manifest import write_manifest
from alhazen.data.participants import check_participant, ensure_participant
from alhazen.data.paths import SessionPaths
from alhazen.data.percents import threshold_percent
from alhazen.devices.device_status import device_status
from alhazen.devices.eyetracker import EyeTracker, HostShape
from alhazen.devices.eyetracker.camera_setup import CameraRequest
from alhazen.devices.eyetracker.protocol import (
    PAYS_AT_PRESS,
    PAYS_MEASURED,
    AcceptPays,
    CameraFrame,
)
from alhazen.devices.recording import RecordingSystem
from alhazen.devices.reward import (
    ZERO_WIDTH,
    RewardDispenser,
    RewardFaultLatch,
    delivers_nothing,
    trace_payload,
)
from alhazen.devices.spikes import SpikeSource
from alhazen.devices.stand_ins import DeviceIdentity
from alhazen.devices.sync import SyncOutput
from alhazen.display.backend import DisplayBackend
from alhazen.display.frames import FrameMonitor
from alhazen.display.screen import Screen
from alhazen.errors import ConfigError, RewardLatchedError, RewardUncertainError, SessionError
from alhazen.live_monitor.controls import status_refusal
from alhazen.live_monitor.juice import JuiceLedger, juice_totals, ul_by_width
from alhazen.live_monitor.panels import frame_intervals_panel
from alhazen.live_monitor.runtime import (
    STREAM_LABELS,
    LiveMonitorController,
    live_monitor_state,
)
from alhazen.live_monitor.spec import LiveMonitorSpec
from alhazen.live_monitor.traces import TraceStore
from alhazen.live_monitor.trial_state import TrialStateFeed
from alhazen.paradigms.base import Condition, TrialSource
from alhazen.session.database import ExperimentDatabase, FrameInputBuffer
from alhazen.session.eyetracker import PROCEDURE_STATUS, EyeTrackerMonitor, eye_markers, grey_record
from alhazen.session.identity import (
    STOPPED_BY_ENV,
    RunIdentity,
    record_reward_delivered,
    record_run_status,
    record_tracker_settings,
    utc_now,
    write_run_identity,
)
from alhazen.session.operator_commands import (
    KEYBOARD_COMMAND_NAMES,
    KEYBOARD_TRIAL_NOTES,
    STAGE_COMMANDS,
    Capabilities,
    Offer,
    OperatorCommands,
    Result,
    command_payload,
)
from alhazen.session.pause import (
    PauseMenu,
    QuitConfirmation,
    command_labels,
    instructions_start_key,
    key_label,
)
from alhazen.session.pause_control import PauseController
from alhazen.session.procedure_control import ProcedureControl
from alhazen.session.recorder import DataRecorder, GazeInputLog
from alhazen.session.reward_payer import RewardPayer
from alhazen.session.startup_calibration import StartupCalibration
from alhazen.session.streaks import DropoutStreak, FailureStreak, StreakMonitor
from alhazen.stimuli.imageset import log_image_sets, with_image_stimuli
from alhazen.task.choices import SACCADE, choice_labels, trial_result
from alhazen.task.live import LiveAnalysis

# Re-exported through this module as well as its own: experiment code and
# tests written before the task layer existed import them from here.
from alhazen.task.plan import BuildTrial, TrialPlan, TrialSetup
from alhazen.task.reward_policy import RewardPolicy
from alhazen.task.schematic import trial_view
from alhazen.task.subject_kind import subject_kind_of
from alhazen.training.history import stage_tally
from alhazen.training.supervisor import TrainingSupervisor

log = logging.getLogger(__name__)

# How many earlier final values of one readout group travel with a trial's
# picture: more than a staircase's reversals, few enough to stay small.
_READOUT_HISTORY = 50
# The statuses a session publishes once it is over: what its devices were
# doing is then the last known, not the present.
_ENDED_STATUSES = frozenset({"complete", "stopped", "failed", "cancelled"})


def host_overlay_shapes(screen: Screen, regions: dict[str, CircleRegion]) -> list[HostShape]:
    """The trial's fixation cross and region boxes, in screen px, for the
    tracker's operator display.

    Lives here rather than in the engine because it is a *session* courtesy
    to whoever is watching the rig, not part of running a trial. The min/max
    normalization matters: centered y grows up and screen y grows down, so
    "the top corner" swaps sides in the conversion, and a box handed over
    with x1 > x2 simply does not draw.
    """

    def box(center: tuple[float, float], radius: float) -> HostShape:
        cx, cy = center
        ax, ay = screen.centered_to_screen(cx - radius, cy + radius)
        bx, by = screen.centered_to_screen(cx + radius, cy - radius)
        return HostShape(
            kind="box",
            x1=round(min(ax, bx)),
            y1=round(min(ay, by)),
            x2=round(max(ax, bx)),
            y2=round(max(ay, by)),
        )

    fx, fy = screen.centered_to_screen(0.0, 0.0)
    shapes = [HostShape(kind="cross", x1=round(fx), y1=round(fy))]
    shapes.extend(box(region.center, region.radius) for region in regions.values())
    return shapes


def _response_by(plan: TrialPlan) -> tuple[list[str], bool]:
    """How a plan's trial is answered: the columns a key press is recorded in,
    and whether it is answered by eye alone.

    By eye alone means a gaze-response phase and no key: a plan that also
    takes a key (a report after the saccade) is a key task, and a missing
    press there is "No response".
    """
    response_fields = list(plan.response_fields)
    for phase in plan.phases:
        field = getattr(phase, "key_record_key", None) or getattr(phase, "_key_record_key", None)
        if isinstance(field, str):
            response_fields.append(field)
    takes_a_key = bool(response_fields) or any(
        choice.key != SACCADE for choice in plan.choices or ()
    )
    by_gaze = not takes_a_key and any(
        getattr(phase, "response_by_gaze", False) for phase in plan.phases
    )
    return response_fields, by_gaze


def _gaze_response_onset(plan: TrialPlan) -> str | None:
    """The event a plan's gaze response is timed from: the ``onset_event`` of
    its first phase answered by eye (``StimulusResponse``, or a task's own
    phase that says ``response_by_gaze`` and keeps one), or None."""
    for phase in plan.phases:
        if not getattr(phase, "response_by_gaze", False):
            continue
        for name in ("onset_event", "_onset_event"):
            event = getattr(phase, name, None)
            if isinstance(event, str) and event:
                return event
    return None


def _refuse_pay_once_without_a_plan(source: Any) -> None:
    """Refuse ``pay_recycled_once`` on a scheduler that cannot say which
    planned trial it served: the option pays a planned trial once, and
    without that identity it could only guess from the condition, which
    another planned trial of the same condition shares."""
    has = getattr(source, "has_plan_key", None)
    known = has() if callable(has) else callable(getattr(source, "plan_key", None))
    if not known:
        raise ConfigError(
            f"reward.pay_recycled_once pays a planned trial once, and this session's "
            f"scheduler ({type(source).__name__}) does not say which planned trial it "
            f"serves (it defines no plan_key()). Use one of alhazen's schedulers, give "
            f"this one a plan_key(), or set pay_recycled_once: false"
        )


def _validates_after_break(source: TrialSource) -> bool:
    """Whether ``source`` asks for every break to end with a validation of the
    eye tracker's calibration (``BlockPlan.validate_after_break``).

    An optional attribute, looked up the way ``take_block_break`` is: a
    scheduler without it asks for nothing. Only a real bool is taken as an
    answer, because anything else (a method of that name, a string) is truthy
    and would switch the validation on while reading as if it did something
    else — the same rule ``Task.mid_trial_reward`` is held to.
    """
    flag = getattr(source, "validate_after_break", False)
    if not isinstance(flag, bool):
        raise TypeError(
            f"{type(source).__name__}.validate_after_break must be True or False, got {flag!r}"
        )
    return flag


# The statuses during which a camera frame is read for the live monitor: when
# the device is not busy with a trial and somebody is looking at the image.
CAMERA_STATUSES = frozenset({"paused", PROCEDURE_STATUS})


# What each system fault was, in the words the session log uses. A health
# check the engine gains later would report a reason not listed here; it is
# still named, by that reason, in the fallback where this is read.
_FAULT_CAUSES = {
    FAULT_DROPPED_FRAMES: "the display dropped more frames than frame QA allows",
    FAULT_TRACKER_STOPPED: (
        "the eye tracker stopped recording before the trial's outcome was decided"
    ),
    FAULT_REWARD_LINE: (
        "the reward line faulted after a delivery may have started, and rewards are stopped"
    ),
}

# The pause a latched reward queue raises, on the rig's screen and the live
# monitor: what happened, and the one thing that lets the session go on.
REWARD_LINE_FAULT_HEADING = (
    "REWARD LINE FAULTED — rewards are stopped. Inspect the valve and line, then "
    "press R (Reward) to reset the fault"
)

# Why a session that ended on a latched reward queue stopped (session.json's
# status): it did not reach its scheduler's finish, whoever ended it.
REWARD_FAULT_UNATTENDED = "reward line faulted; session ended unattended"
REWARD_FAULT_QUIT = "operator quit at the reward-fault pause"


class SessionRunner:
    def __init__(
        self,
        cfg: SessionConfig,
        paths: SessionPaths,
        display: DisplayBackend,
        screen: Screen,
        clock: Clock,
        bus: EventBus,
        engine: TrialEngine,
        source: TrialSource,
        build_trial: BuildTrial,
        recorder: DataRecorder,
        frame_monitor: FrameMonitor,
        commands: CommandSource,
        refresh_rate_hz: float,
        task_rng: np.random.Generator,
        iti_s: float = 0.0,
        iti_error_timeout_s: float = 0.0,
        iti_error_timeout_after: str | None = None,
        iti_timed_from: str = "trial_end",
        display_timing: dict[str, Any] | None = None,
        display_record: dict[str, Any] | None = None,
        image_sets: Sequence[Any] = (),
        hardware_record: dict[str, Any] | None = None,
        device_identities: Mapping[str, DeviceIdentity] | None = None,
        score: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        on_pause: Callable[[PauseMenu], str] | None = None,
        eyetracker: EyeTrackerMonitor | None = None,
        wait: Callable[[float], None] | None = None,
        tracker: EyeTracker | None = None,
        reward: RewardDispenser | None = None,
        sync: SyncOutput | None = None,
        before_release: Sequence[tuple[str, Callable[[], None]]] = (),
        before_write: Sequence[tuple[str, Callable[[], None]]] = (),
        reward_policy: RewardPolicy | None = None,
        training: TrainingSupervisor | None = None,
        instructions: str | None = None,
        await_start: Callable[[], bool] | None = None,
        database: ExperimentDatabase | None = None,
        frame_inputs: FrameInputBuffer | None = None,
        gaze_inputs: GazeInputLog | None = None,
        exposure: ExposureView | None = None,
        live_monitor: LiveMonitorController | None = None,
        live_monitor_spec: LiveMonitorSpec | None = None,
        manual_reward: Callable[[], None] | None = None,
        manual_reward_payload: dict[str, Any] | None = None,
        spikes: SpikeSource | None = None,
        live: LiveAnalysis | None = None,
        setup_notes: Sequence[str] = (),
        max_consecutive_failures: int | None = None,
        autopilot: str | None = None,
        rest_resume_after_s: float | None = None,
        max_consecutive_dropouts: int | None = DEFAULT_MAX_CONSECUTIVE_DROPOUTS,
        experiment_dir: Path | None = None,
        identity: RunIdentity | None = None,
        recording: RecordingSystem | None = None,
        startup_calibration: StartupCalibration | None = None,
        operator_commands: OperatorCommands | None = None,
        quit_confirmation: QuitConfirmation | None = None,
    ) -> None:
        # What the run records about how it was set up: the experiment and
        # version its data is filed under, the mode, the files it started
        # from (session/identity.py). Required, though it comes last with a
        # None default so the positional parameters before it keep their
        # places: every row, the manifest and the database are stamped with
        # the version, and a runner that had none to stamp would write data
        # nobody could place. build_session always supplies it.
        if identity is None:
            raise ValueError(
                "SessionRunner needs identity=RunIdentity(experiment=...): the experiment "
                "version the run's data is filed under. build_session supplies it."
            )
        self._pays_for_targets = (
            reward is not None
            and reward_policy is not None
            and (
                reward_policy.on_calibration_target is not None
                or reward_policy.on_validation_target is not None
            )
        )
        configured_accept_pays = reward_policy.accept_pays if reward_policy is not None else None
        self._accept_pays: AcceptPays = configured_accept_pays or (
            PAYS_AT_PRESS if self._pays_for_targets else PAYS_MEASURED
        )
        params_reward = cfg.task_params.get("reward")
        if isinstance(params_reward, dict):
            cfg = cfg.model_copy(
                update={
                    "task_params": {
                        **cfg.task_params,
                        "reward": {**params_reward, "accept_pays": self._accept_pays},
                    }
                }
            )
        if identity.training is not None and isinstance(identity.training.get("reward"), dict):
            identity = replace(
                identity,
                training={
                    **identity.training,
                    "reward": {**identity.training["reward"], "accept_pays": self._accept_pays},
                },
            )
        self._identity = identity
        self._cfg = cfg
        kind = subject_kind_of(cfg.task_params)
        self._subject_kind = kind.value if kind is not None else None
        stage = identity.training
        self._training_stage_columns: dict[str, Any] = (
            {"training_ladder": stage["ladder"], "training_stage": stage["stage"]}
            if stage is not None
            else {}
        )
        # The external recorder this run belongs to (devices.recording), or
        # None. Its pointer file is written once the snapshot is, in run():
        # a run directory says which recording it pairs with even if the
        # session then crashes, and nothing is written for a session refused
        # before it became a run.
        self._recording = recording
        # Where the experiment's code lives, so the snapshot's
        # `experiment_git_sha` describes that repository. None falls back to
        # the working directory (config.snapshot.build_provenance), which is
        # only right when the session happens to be started from inside the
        # experiment's checkout; build_session passes the task's own folder.
        self._experiment_dir = experiment_dir
        # The subject's failure streak and the device's dropout streak: which
        # trials count toward which, and when either stops the session at the
        # pause screen (session/streaks.py, which also validates both limits).
        # max_consecutive_dropouts is the rig's number, from
        # eyetracker.max_consecutive_dropouts (session/builder.py), and on by
        # default here too, for a runner built by hand;
        # max_consecutive_failures is the task's, read off its params.
        # ``autopilot`` is the class whose simulation() plays the subject
        # (modes/session.py), or None with a person in the chair. With it, 50
        # trials in a row not completed end the session (_autopilot_gave_up):
        # nobody is there to answer a pause, and a simulated participant that
        # cannot do what the task waits for never will.
        self._autopilot = autopilot
        self._streaks = StreakMonitor(
            max_consecutive_failures, max_consecutive_dropouts, autopilot=autopilot is not None
        )
        # Why the session ended itself short of its plan, or None: what
        # `alhazen run` exits non-zero on.
        self._ended_without_progress: str | None = None
        # How long a rest between blocks waits for somebody before it resumes
        # by itself, or None to wait for a person however long that takes. A
        # real session leaves it None: the break is the subject's, and it ends
        # when the experimenter says so. Simulate mode sets it
        # (modes/session.py). A rehearsal on a real display has a keyboard
        # wired, so it is not "unattended" and its break used to wait for a
        # SPACE that nobody watching a dry run had a reason to press.
        if rest_resume_after_s is not None and rest_resume_after_s <= 0:
            raise ValueError(f"rest_resume_after_s must be > 0 or None, got {rest_resume_after_s}")
        # Kept here as well as handed to the pause controller below, so the
        # builder's wiring of it can be read back off the runner.
        self._rest_resume_after_s = rest_resume_after_s
        # What was decided about this session before it started — a mode's
        # reductions and stood-down devices (modes/session.py describe()),
        # in the experimenter's words. Logged right after "session start",
        # so the run directory itself records what was live and what was
        # reduced; printing them to a terminal left no trace in the run. A
        # public attribute because the mode learns them after the builder
        # has already returned the runner.
        self.setup_notes: list[str] = list(setup_notes)
        self._paths = paths
        self._display = display
        self._screen = screen
        self._clock = clock
        self._bus = bus
        self._engine = engine
        self._source = source
        self._build_trial = build_trial
        self._recorder = recorder
        self._frame_monitor = frame_monitor
        self._refresh_rate_hz = refresh_rate_hz
        self._task_rng = task_rng
        self._iti_s = iti_s
        if iti_timed_from not in ITI_TIMED_FROM:
            raise ValueError(
                f"iti_timed_from must be one of {ITI_TIMED_FROM}, got {iti_timed_from!r}"
            )
        if iti_error_timeout_s < 0:
            raise ValueError("iti_error_timeout_s must be >= 0")
        if iti_error_timeout_s > 0 and iti_error_timeout_after not in ERROR_TIMEOUT_AFTER:
            raise ValueError(
                f"an error timeout needs iti_error_timeout_after, one of {ERROR_TIMEOUT_AFTER}: "
                f"which trials it follows is the experiment's choice, got "
                f"{iti_error_timeout_after!r}"
            )
        self._display_timing = display_timing
        self._display_record = display_record
        # The task's declared image sets (Task.image_sets; none by default),
        # kept to record at the end how image stimuli used them.
        self._image_sets = tuple(image_sets)
        self._hardware_record = hardware_record
        # What each device of this session is (devices/stand_ins.py), for the
        # operator's device view; None from a caller that builds a runner
        # without the builder, which then shows no device view.
        self._device_identities = device_identities
        self._recording_answer: dict[str, Any] | None = None
        self._iti_error_timeout_s = iti_error_timeout_s
        self._iti_error_timeout_after = iti_error_timeout_after
        self._iti_timed_from = iti_timed_from
        # The session-clock time the last trial ended and an inter-trial
        # interval began, until the next trial starts and measures it; None
        # when what came before the next trial was not an interval (the first
        # trial, a pause, a rest).
        self._iti_began_t: float | None = None
        # ``score`` is the experiment's derived-measure hook: task-specific
        # metrics (a saccade bias, a shift estimate) are computed here by
        # experiment code, never inside the engine.
        self._score = score
        # The tracker's procedures and their results (session/eyetracker.py).
        # It reports through the runner: its progress lines go out as
        # live monitor publishes, and its results as session events, both of
        # which are the runner's to send.
        self._eyetracker = eyetracker
        if eyetracker is not None:
            eyetracker.publisher = self._publish_live_monitor
            eyetracker.emit = self._emit_session_event
        # The calibration request before trial 1 (session/startup_calibration.py),
        # for the rig's own real tracker; None for every other session, which
        # keeps the older check below (_require_tracker_calibration).
        self._startup_calibration = startup_calibration
        if startup_calibration is not None:
            startup_calibration.emit = self._emit_session_event
        # Whether every break between blocks ends with a validation of the eye
        # tracker's calibration (BlockConfig.validate_after_break, carried by
        # the scheduler: paradigms/blocks.py). Read once, here, where it is
        # also enforced: a design that asks for the validation on a session
        # with no eye tracker would take every break without it — what the
        # pilot's breaks did — so it is refused before anything is written.
        self._validates_after_break = _validates_after_break(source)
        if self._validates_after_break and eyetracker is None:
            raise ConfigError(
                "the scheduler validates the eye tracker's calibration at every break between "
                "blocks (validate_after_break: true), and this session has no eye tracker to "
                "validate. Run it on a rig with one (devices.eyetracker). To rehearse it: test "
                "mode stands the mouse cursor in on a machine with a window (or pass --mouse), "
                "and simulate mode validates the tracker the task's simulation() supplies. "
                "Otherwise set validate_after_break: false."
            )
        self._wait = wait if wait is not None else time.sleep
        # Devices are owned here, not by the engine: the engine sees only the
        # narrow hooks the builder derived from them (gaze inputs, health
        # checks, the manual-reward callback). What is left for the runner is
        # their *lifecycle* — per-trial recording segments and teardown.
        self._tracker = tracker
        self._reward = reward
        # The reward queue's fault latch, when the dispenser has one (the
        # builder's QueuedReward): set by a delivery that failed after it may
        # have started, cleared only by the operator from the pause menu.
        self._reward_latch: RewardFaultLatch | None = (
            reward if isinstance(reward, RewardFaultLatch) else None
        )
        # The latched fault already recorded as REWARD_FAULT_LATCHED, so each
        # latch gets the event once however many times it is looked at.
        self._reward_fault_reported: str | None = None
        # µL per pulse for each width the rig's reward calibration measured on
        # this session's line and voltage (live_monitor/juice.py): what the
        # juice panel and session.json's reward.delivered count volumes in.
        # Empty with no reward line, no rig file or no calibration: the
        # amounts are then in pulses, and say so.
        self._juice_ul: dict[int, float] = {}
        hardware = cfg.rig.devices.reward
        if reward is not None and hardware is not None and identity.rig_file is not None:
            self._juice_ul = ul_by_width(
                load_reward_calibration(identity.rig_file.path),
                line=hardware.line,
                voltage=hardware.voltage,
                identity=hardware.calibration_identity(),
            )
        self._juice_ledger = JuiceLedger(self._juice_ul)
        self._juice_event_cursor = 0
        self._sync = sync
        # Named steps run at teardown while every device is still held
        # (tracker messages still queued go out before the tracker closes).
        self._before_release = tuple(before_release)
        # Run at teardown before the run's tables are written: outputs that
        # finish on their own thread put their last rows on the record here.
        self._before_write = tuple(before_write)
        # The pay rule and its delivery at the end of each trial
        # (session/reward_payer.py): what each outcome earns under
        # `reward_policy`, paid through `reward`. The runner keeps `reward`
        # itself for its lifecycle (teardown closes it).
        self._payer = RewardPayer(reward, reward_policy, display, self._emit)
        if reward_policy is not None and reward_policy.pay_recycled_once:
            _refuse_pay_once_without_a_plan(source)
        if eyetracker is not None:
            eyetracker.accept_pays = self._accept_pays
            if reward is not None:
                eyetracker.on_target_accepted = self._pay_procedure_target
                if reward_policy is not None:
                    eyetracker.validation_pays = reward_policy.validation_pays
        # The curriculum, if this session runs under one. It owns the task's
        # current parameters; the runner only asks it what to stamp on a
        # record, tells it how each trial went, and applies its transitions
        # between trials.
        self._training = training
        self._instructions = instructions
        self._await_start = await_start
        self._database = database
        self._frame_inputs = frame_inputs or FrameInputBuffer()
        # The recent trials' gaze paths for the live monitor's eye-trace panel
        # (live_monitor/traces.py), read from the frame-input buffer above
        # between trials: nothing is added to the frame loop. Only a session
        # with a tracker and a live monitor has paths to show.
        self._gaze_traces: TraceStore | None = (
            TraceStore(self._frame_inputs.records, screen.px2deg)
            if tracker is not None and live_monitor is not None and screen is not None
            else None
        )
        # Each frame's gaze input, on its way to the journal; None on a
        # session with no tracker.
        self._gaze_inputs = gaze_inputs
        # What the subject had seen before this session (data/exposure.py),
        # handed to build_trial; None unless the task declares presentations.
        self._exposure = exposure
        self._live_monitor = live_monitor
        self._live_monitor_spec = live_monitor_spec or LiveMonitorSpec()
        # --- Trial view: result, readout, phase (task/choices.py) ---------
        # The picture published for the running trial, kept to publish it
        # again with the trial's result once its row is written.
        self._trial_view: dict[str, Any] | None = None
        self._trial_plan: TrialPlan | None = None
        self._trial_planned_fields: tuple[str, ...] = ()
        # Raw response name -> a Choice's label, from every published trial:
        # the responses panel shows them as display twins of the raw names.
        self._trial_choice_labels: dict[str, str] = {}
        # Whether every trial planned so far is answered by eye alone (None
        # before the first): the responses panel says so instead of waiting
        # for a key press.
        self._answered_by_gaze: bool | None = None
        # Earlier final values of each readout, by (name, group), oldest
        # first: the page draws them beside the live value.
        self._readout_history: dict[tuple[str, str | None], deque[float]] = {}
        # The running trial's phase and live values, on a channel of its own
        # (live_monitor/trial_state.py). Only with a monitor that takes them;
        # a frame's event lights its frame, so the feed hears the bus.
        publish_state = getattr(live_monitor, "publish_trial_state", None)
        self._trial_state: TrialStateFeed | None = (
            TrialStateFeed(publish_state, clock.now) if publish_state is not None else None
        )
        if self._trial_state is not None:
            bus.subscribe(self._trial_state.on_event)
        # --- end Trial view ---------------------------------------------
        # [workstream B] The live monitor's buttons as the session reads them
        # (session/operator_commands.py): the builder makes one and hands the
        # same object to the engine's command source, so a click taken during
        # a trial and one taken while paused are acknowledged in one record.
        # A runner given a live monitor and none (a test's) makes its own,
        # which then serves the pauses only.
        if live_monitor is not None and operator_commands is None:
            operator_commands = OperatorCommands(
                live_monitor, keymap=getattr(commands, "keymap", None)
            )
        self._operator = operator_commands
        self._keymap = getattr(commands, "keymap", None) or DEFAULT_KEYMAP
        # Somebody is at the rig to answer a blocking screen (a keyboard and a
        # rendering display): what the instruction screen's offer to the
        # live monitor needs, since an auto-start never reads it.
        self._on_pause_attended = on_pause is not None
        # How many commands this session recorded by itself, by source
        # (their request ids: ``keyboard-<n>``, ``fault-<n>``).
        self._recorded_by_source: Counter = Counter()
        if operator_commands is not None:
            operator_commands.bind(
                emit=self._emit_session_event,
                capabilities=Capabilities(
                    tracker=eyetracker is not None,
                    reward=manual_reward is not None,
                    training=training is not None,
                    attended=on_pause is not None,
                ),
                clock=clock,
            )
        # The rig's keys during a trial, on the record as the page's buttons
        # are (``_on_engine_command``). getattr: a stand-in engine has none.
        observe = getattr(engine, "observe_commands", None)
        if observe is not None:
            observe(self._on_engine_command)
        # The live spike stream and the analysis consuming it. The runner
        # owns their *lifecycle* only — the analysis is driven between
        # trials, and both are released in teardown — exactly as it owns the
        # tracker's; what they compute is the experiment's business.
        self._spikes = spikes
        self._live = live
        # Each (panel title, problem) already written to session.log as an
        # ERROR: a malformed live monitor panel is reported once, not on every
        # publish it stays malformed for (_report_invalid_panel).
        self._invalid_panels_reported: set[tuple[str, str]] = set()
        # The live monitor's stream switches as last logged (_note_stream_switches).
        self._stream_switches: dict[str, bool] | None = None
        # Insertion-ordered, so the first factor a task names is the one the
        # spatial panels take their colours from.
        self._condition_fields: list[str] = []
        # The manual-reward hook the engine's key and the pause menu share,
        # kept here as well as handed to the pause controller below, so the
        # builder's wiring of it can be read back off the runner.
        self._manual_reward = manual_reward
        self._manual_reward_payload = dict(manual_reward_payload or {})
        # The pause screen, from the moment a pause is raised until the
        # experimenter resumes or quits (session/pause_control.py): the
        # keyboard loop and the live monitor loop, the menu's procedures, the
        # manual reward and the stage keys, and the RESUMED event. It acts
        # on the session through the runner's own publisher, emitter and
        # stage-command handler.
        self._pauses = PauseController(
            display=display,
            clock=clock,
            commands=commands,
            wait=self._wait,
            on_pause=on_pause,
            rest_resume_after_s=rest_resume_after_s,
            eyetracker=eyetracker,
            live_monitor=live_monitor,
            has_training=training is not None,
            manual_reward=manual_reward,
            manual_reward_payload=self._manual_reward_payload,
            publish=self._publish_from_pause,
            last_message=lambda: self._live_monitor_message,
            emit_session_event=self._emit_session_event,
            on_session_command=self.on_session_command,
            operator=self._operator,
            reward_latch=self._reward_latch,
            note_reward_fault=self._note_reward_fault,
            record_intervention=self._record_intervention,
            confirm_quit=(
                (lambda: confirmation.ask("the pause menu"))
                if (confirmation := quit_confirmation) is not None
                else None
            ),
        )
        # The second-ESC question before a quit key ends the session
        # (session/pause.py): its answer is a session event, and while it is
        # up the live monitor says why the session is waiting.
        self._quit_confirmation = quit_confirmation
        if quit_confirmation is not None:
            quit_confirmation.emit = self._emit_session_event
            quit_confirmation.on_ask = self._quit_asked
        self._live_monitor_revision = 0
        self._live_monitor_message: str | None = None
        # The status of the last publish: a trial that starts right after a
        # procedure (the calibration request before trial 1 publishes nothing
        # once it is answered) says "running" itself (_start_tracker_trial).
        self._live_monitor_status: str | None = None
        # A session cancelled at the instructions screen flows through the
        # same teardown a finished one does, so without this the mirror
        # recorded status="complete" for a run with zero trials —
        # indistinguishable from one that ran and produced nothing.
        self._cancelled = False
        # Why the session stopped before its scheduler was done (an operator's
        # quit), or None. Such a run is "stopped", never "complete".
        self._stop_reason: str | None = None
        self._journal: RunJournal | None = None

        self._trial_index = 0
        self._attempt_counts: Counter = Counter()
        # The most recent trial's context. Teardown settles its mid-trial
        # reward deliveries: a quit or a fault leaves the loop before the
        # between-trials settle, and those drops still happened.
        self._last_ctx: TrialContext | None = None

    # ------------------------------------------------------------------

    @property
    def live_monitor_url(self) -> str | None:
        """Where the live monitor is being served, or None when this session
        has none. Known from the build (the controller starts its server
        before the runner exists), so a caller can print it before trial one
        — the CLI does, and the experiment workspace reads that line to embed
        the page. Read-only: the session, not its caller, owns the server."""
        return self._live_monitor.url if self._live_monitor is not None else None

    @property
    def seed(self) -> int:
        """The seed this session runs with: the one it was given, or the one
        drawn for it when it was given none (``core.rng.resolve_seed``).

        Known from the build, like ``live_monitor_url``, so a caller can print
        it before trial one — the CLI does, since the snapshot and session.log
        that record it are read after the session, and the experiment
        workspace reads that line to show which seed a launch drew."""
        return self._cfg.info.seed

    def run(self) -> None:
        # How far the start got, for the teardown in the finally below. Every
        # setup step runs inside that try, not before it: by the time run() is
        # called the builder has opened the window, the reward and sync
        # devices, connected the tracker and the spike stream, and started the
        # live monitor's child process. A setup step that failed before the try —
        # a session.log that could not be opened, a participants.tsv another
        # program held, a live monitor publish that raised — left every one of
        # them held, and no "session end" line anywhere.
        snapshot_written = False
        file_handler: logging.FileHandler | None = None
        try:
            # First, before anything else is written: a session that crashes
            # still documents what it was trying to run. Until it is on disk
            # the run directory is not a run, and teardown releases the
            # devices without writing anything into it (_teardown). The
            # snapshot comes with session.json and the rig and params copies,
            # all or none (session/identity.py), so "the snapshot was written"
            # means all four were.
            #
            # The subject's initials are checked against the registry once
            # more just before: the builder checked them, but a built session
            # can wait (a window up, a tracker connected) while another
            # session registers the subject. Refused here, nothing has been
            # written and the folder is not a run.
            check_participant(
                self._cfg.rig.data_root, self._cfg.info.subject, self._cfg.info.initials
            )
            min_item_distance = getattr(self._source, "min_item_distance", 0)
            item_order_fallback = bool(
                min_item_distance and getattr(self._source, "item_order_fallback", False)
            )
            write_run_identity(
                self._cfg,
                self._paths,
                self._identity,
                self._experiment_dir,
                min_item_distance=min_item_distance,
                item_order_fallback=item_order_fallback,
            )
            snapshot_written = True
            # The log before the registry, so a participants.tsv that cannot
            # be written ends with a "session end: FAILED" line in this run's
            # own log rather than only on a terminal.
            file_handler = self._attach_file_logging()
            if item_order_fallback:
                log.warning(
                    "item spacing used the structured round-based fallback (min_item_distance=%d)",
                    min_item_distance,
                )
            # What the session's image sets are on this display, in this
            # run's own log (stimuli/imageset.py); nothing for a session
            # that declares none.
            log_image_sets((self._display_record or {}).get("image_sets"))
            # From here on the run is recoverable: the journal is open and
            # session.json says "running" until teardown says how it ended.
            self._start_journal()
            # Which external recording this run pairs with, before trial 1, so
            # a session that crashes still says; the manifest hashes the
            # pointer with everything else. Written here, after the snapshot,
            # rather than by the builder: a file written before the snapshot
            # would outlive a session refused at its start and keep its
            # folder from being removed.
            if self._recording is not None:
                self._recording.annotate_session(self._cfg.info, self._paths.run_dir)
            # Records the subject's initials with a new subject, fills them in
            # on a row from before 2.0, and refuses ones that disagree — the
            # builder already checked, before anything was written; this is
            # the same check against the file as it is now. A subject this
            # session registers gets its age and sex columns too, when given;
            # an existing row is never rewritten (age is the age at its first
            # session there; session.json has each session's own).
            demographics = self._identity.demographics
            ensure_participant(
                self._cfg.rig.data_root,
                self._cfg.info.subject,
                demographics.as_participant_columns() if demographics is not None else None,
                initials=self._cfg.info.initials,
            )

            log.info(
                "session start: subject %s, ses %d, run %d, task %s, seed %d",
                self._cfg.info.subject,
                self._cfg.info.session,
                self._cfg.info.run,
                self._cfg.info.task_name,
                self._cfg.info.seed,
            )
            # Its own line, so the one above reads as it always has. The log
            # must name the protocol too: a session.log copied out of its
            # v<version> folder no longer has the folder to say it.
            experiment = self._identity.experiment
            log.info(
                "experiment: %s %s (version from %s)",
                experiment.name,
                experiment.version,
                experiment.version_source,
            )
            # Who ran it, on a line of its own, when the command line said.
            if self._identity.experimenter is not None:
                who = self._identity.experimenter
                log.info("experimenter: %s%s", who.name, f" ({who.id})" if who.id else "")
            # The subject's age and sex likewise, when given ("not recorded"
            # for the one that was not).
            if self._identity.demographics is not None:
                given = self._identity.demographics
                log.info(
                    "subject: age %s, sex %s",
                    given.age if given.age is not None else "not recorded",
                    given.sex if given.sex is not None else "not recorded",
                )
            if self._identity.site is not None:
                log.info("site: %s", self._identity.site.describe())
            if self._subject_kind is not None:
                log.info("subject kind: %s", self._subject_kind)
            log.info("devices: %s", self._devices_line())
            if not self._pays_for_targets:
                log.info("accept_pays: %s (no target rewards)", self._accept_pays)
            for note in self.setup_notes:
                log.info("setup: %s", note)
            # What the tracker was asked for and what it reports, into
            # session.json before trial 1.
            self._record_tracker_settings()
            if self._live_monitor is not None:
                log.info("live monitor: %s", self._live_monitor.url)
                self._note_stream_switches()
                if self._eyetracker is not None:
                    # Camera frames stream to the page on their own channel
                    # while the session is paused or a procedure runs. Wired
                    # here, once the live monitor is known to be open, so a
                    # session without one never reads a frame nobody will see.
                    self._eyetracker.camera_sink = self._send_camera_frame
                    # The operator's eye camera switch, looked up like
                    # publish_trial: a stand-in controller has none.
                    self._eyetracker.camera_enabled = getattr(self._live_monitor, "camera_on", None)
                    # And the tracker settings the page sends (the iris size),
                    # applied between frames, even while a procedure runs.
                    self._eyetracker.settings_source = self._poll_tracker_settings
                    self._eyetracker.requests_source = self._poll_camera_requests
                    # The page's hold on a running procedure: its Resume,
                    # Back and Pause read by the walk, the Trial view's
                    # picture of the targets and the gaze measured on them.
                    if self._operator is not None:
                        self._eyetracker.control = self._procedure_control()
                if self._startup_calibration is not None:
                    # The calibration request answers the page too.
                    self._startup_calibration.operator = self._operator
                    self._startup_calibration.publish = self._publish_live_monitor
            self._publish_live_monitor("running")

            if self._instructions:
                self._display.show_message(self._instructions)
                # A simulated session has no subject and therefore no start
                # callback.  It records the message and proceeds immediately.
                if self._await_start is not None and not self._wait_at_instructions():
                    log.info("session cancelled from instructions screen")
                    self._cancelled = True
                    return
            if self._startup_calibration is not None:
                if not self._startup_calibration.request():
                    log.info("session cancelled at the calibration request")
                    self._cancelled = True
                    return
                # Answered: the page's buttons are a trial's again.
                self._publish_live_monitor("running")
            elif not self._require_tracker_calibration():
                self._stop_reason = "operator quit at the calibration pause before trial 1"
                return
            while True:
                # Whatever happened since the last trial's commit (a pause, a
                # manual reward, a calibration) is on the disk before the
                # next trial starts.
                self._commit_journal()
                # No trial starts while the reward queue is latched: the
                # pause comes back until the operator resets the fault or
                # ends the session. Before next(), so no condition is taken
                # from the plan for a trial that will not run.
                if not self._hold_for_reward_fault():
                    # The latch, the pause and a reset or quit are on the
                    # disk too.
                    self._commit_journal()
                    break
                condition = self._source.next()
                if condition is None:
                    break  # the scheduler's definition of "session done"
                # A scheduler that knows its block boundaries (BlockPlan)
                # leaves a break here when one has just ended; the session
                # takes it now, before this block's first trial is built.
                take_break = getattr(self._source, "take_block_break", None)
                pending = take_break() if take_break is not None else None
                if pending is not None:
                    # A break is not an inter-trial interval: the next row
                    # carries no iti_before_s.
                    self._iti_began_t = None
                if pending is not None and not self._block_break(*pending):
                    self._stop_reason = "operator quit at a block break"
                    break
                # A manual reward given at the break may have latched the
                # queue after the hold above: held again, so the block's
                # first trial is not started only for its health check to
                # end it.
                if pending is not None and not self._hold_for_reward_fault():
                    self._commit_journal()
                    break
                if pending is not None:
                    # The break's own events (a validation, its pause and
                    # resume) are on the disk before the trial after it.
                    self._commit_journal()

                # Attempts are keyed by condition identity so a re-served
                # condition increments the same counter, never restarts it.
                self._attempt_counts[condition.key()] += 1
                attempt = self._attempt_counts[condition.key()]
                # The factors this experiment actually varies, learned from
                # the conditions served rather than declared in advance. The
                # live monitor colours and groups its plots by them, so a task
                # gets condition-aware monitoring without saying anything.
                for name in condition.params:
                    if name not in self._condition_fields:
                        self._condition_fields.append(name)
                self._trial_index += 1

                # The scheduler's own columns for this trial (which attempt
                # at a planned trial it is, an adaptive estimate before it),
                # from a scheduler that has any (TrialSource.row_state).
                row_state = getattr(self._source, "row_state", None)
                scheduler_columns = dict(row_state()) if callable(row_state) else {}
                # Which planned trial this is an attempt at, for a policy
                # that pays a planned trial once (TrialSource.plan_key).
                key_of_plan = getattr(self._source, "plan_key", None)
                plan_key = key_of_plan() if callable(key_of_plan) else None

                ctx, phases = self._assemble_trial(condition, attempt, scheduler_columns)
                self._last_ctx = ctx
                try:
                    # Inside the try, not before it: opening the recording
                    # segment can fail partway through (a tracker that starts
                    # recording and then reports no usable eye), and the
                    # finally below is what stops it again.
                    self._start_tracker_trial(ctx, attempt)
                    if self._journal is not None:
                        self._journal.in_trial = True
                    result = self._engine.run_trial(ctx, phases)
                    # Every mid-trial drop finishes and is counted before
                    # anything else: before the outcome's own pay, so the two
                    # pulse trains never overlap on the valve, and before the
                    # row is written, so its counts are final. Inside the
                    # tracker's recording segment, so the eye data covers the
                    # last drop's whole delivery. A no-op for a task that
                    # does not ask for reward mid-trial.
                    self._engine.settle_rewards(ctx)
                    try:
                        self._record_iti(ctx, result)
                    except Exception:
                        # A record of the interval, not the trial: logged,
                        # counted on the row, and the session carries on.
                        result.record["n_timing_record_errors"] = (
                            result.record.get("n_timing_record_errors", 0) + 1
                        )
                        log.exception(
                            "trial %d: recording the inter-trial interval failed",
                            self._trial_index,
                        )
                except QuitRequested:
                    log.info("session terminated by experimenter on trial %d", self._trial_index)
                    self._stop_reason = f"operator quit during trial {self._trial_index}"
                    if min_item_distance:
                        ctx.record.update(
                            outcome=ABORTED.name, completed=False, abort_reason="quit_by_user"
                        )
                        self._source.record(
                            condition, TrialResult(outcome=ABORTED, record=ctx.record)
                        )
                        self._recorder.add_trial(ctx.record)
                        self._log_trial(attempt, ctx.record, ABORTED, requeued=True)
                        if self._trial_state is not None:
                            self._trial_state.end()
                    break
                finally:
                    if self._journal is not None:
                        self._journal.in_trial = False
                    # Guaranteed, however the trial ended (outcome, quit, a
                    # bug, a hardware fault): a tracker left believing it is
                    # still recording writes the next trial's samples into
                    # this trial's segment.
                    if self._tracker is not None:
                        self._tracker.stop_trial()

                if self._trial_state is not None:
                    # The trial's final phase and values, before the
                    # between-trials work (the feed stops taking values).
                    self._trial_state.end()
                outcome = result.outcome
                self._log_trial(attempt, result.record, outcome, requeued=bool(min_item_distance))
                self._note_recording_status()
                # The system fault this trial was lost to — the display
                # dropped frames, or the eye tracker stopped before its outcome
                # was decided — or None. Such a trial is not the subject's
                # fault: it is flagged (the row's `fault`, written by the
                # engine), served again (its outcome is non-completed, below),
                # paid anyway, and held against nobody (the failure streak
                # further down, and the training criteria).
                fault = result.lost_to_fault

                # Two different questions, two different gates. The SCHEDULER
                # holds the plan and must hear about every outcome — the
                # condition was already popped by next(), and record() alone
                # decides whether it goes back (a paused trial's condition
                # must not silently vanish from the plan). The RECORDER holds
                # measurements — a paused trial produced none, so it writes
                # no row unless the scheduler records item gaps for all attempts.
                self._source.record(condition, result)

                # Reward before recording, so record["rewarded"] states what
                # actually happened at the pump rather than what was owed.
                #
                # Paid on what the subject's response earned, not on the
                # outcome the scheduler sees. They differ on one kind of trial
                # only: one frame QA recycled into DROPPED_FRAMES because the
                # display dropped frames. That trial is still served again
                # (its measurement is discarded), but the subject did the
                # trial and was shown its feedback, and a display fault must
                # never cost them the reward — nor go unrecorded as a
                # NO_REWARD when the response did not pay. A task cannot fix
                # that by paying DROPPED_FRAMES: that would pay a recycled
                # wrong answer too.
                #
                # A trial the eye tracker cut short has no response to pay
                # for, so `fault` routes it to the task's fault reward
                # (RewardPolicy.on_fault) instead — see RewardPayer.deliver.
                reward_failed = self._payer.deliver(
                    ctx,
                    result.response_outcome,
                    fault=fault,
                    plan_key=plan_key,
                )
                if fault is not None:
                    # After the pay, so the line can say what was paid.
                    self._log_fault_trial(attempt, result, fault, pay_failed=reward_failed)
                # A mid-trial drop that failed takes the same pause flow as
                # an end-of-trial failure. Held until now rather than
                # stopping the trial: the measurement was still being made,
                # and it is recorded below before a human looks at the pump.
                if ctx.record.get("n_mid_trial_reward_failures", 0) > 0:
                    reward_failed = True
                if getattr(self._engine, "manual_reward_failures", 0) > 0:
                    # A manual reward the key queued failed at the pump
                    # during the trial: the same pause as any pump failure.
                    reward_failed = True
                # The reward queue latched during this trial (a mid-trial drop
                # or the pay above failed after it may have started): flagged
                # on the row as a system fault before the row is written, and
                # the pause below is the reward line's own.
                reward_line_fault = self._note_reward_fault(ctx.record)
                if reward_line_fault is not None:
                    reward_failed = True

                record = result.record
                if outcome.name != PAUSED.name:
                    if self._score is not None:
                        record = self._score(record)
                    self._recorder.add_trial(record)
                    # On the disk before anything else is done with it: the
                    # row, the trial's events and its frame intervals. From
                    # here a crash cannot take this trial.
                    self._commit_journal()
                    # The live analysis runs between trials, after the row is
                    # written and before the live monitor publish — so the
                    # panels it contributes to that publish already include
                    # this trial. It sees the SCORED record, like training.
                    if self._live is not None:
                        self._live.on_trial(record)
                    # The result under the trial's picture, from the row as
                    # written; before the state publish, so the page has
                    # both by the time it redraws.
                    self._publish_trial_result(record)
                    self._publish_live_monitor("running")
                else:
                    # A constrained plan records every served attempt's gap,
                    # even when a pause prevented it from collecting data.
                    if min_item_distance:
                        self._recorder.add_trial(record)
                    self._commit_journal()

                # Training hears about the trial after the row is written,
                # and moves the subject only here — between trials, never
                # inside one. It sees the SCORED record, which is the one that
                # was written: a task's derived measures (an rt_ms computed in
                # `score`) are exactly what a criterion would want to gate on,
                # and they exist nowhere else.
                if self._training is not None:
                    self._training.observe(outcome, record)
                    if not self._apply_stage_transition():
                        break

                # Counted here, before the pause branches, so that a trial
                # the subject completed clears the count even when its reward
                # pump failed. The reward branch below `continue`s, and used
                # to carry the counter past a completed trial untouched: two
                # fixation breaks, a completed trial with a dead pump, one
                # more fixation break and the screen said three in a row.
                failure_streak = self._failure_streak(outcome, fault=fault)
                # Counted here too, for the same reason: before any branch
                # below can `continue` past it.
                dropout_streak = self._dropout_streak(outcome, result.record)
                # Before any pause: with the autopilot as the subject a pause
                # resumes by itself, and the session would never end.
                if self._autopilot_gave_up(outcome, fault=fault):
                    break

                if outcome.name == PAUSED.name or reward_failed:
                    # A reward failure goes through the same pause flow as a
                    # deliberate pause: a human has to look at the pump before
                    # the session carries on rewarding nothing. The
                    # measurement is already recorded above — a hardware fault
                    # after the fact must never discard a trial the subject
                    # actually completed.
                    fault = "REWARD FAILURE — check the pump" if reward_failed else None
                    if reward_line_fault is not None:
                        fault = self._reward_line_fault_heading()
                    if not self._pauses.handle(result.record, fault=fault):
                        self._stop_reason = (
                            REWARD_FAULT_QUIT
                            if reward_line_fault is not None
                            else f"operator quit at the pause after trial {self._trial_index}"
                        )
                        break
                    continue  # the pause menu already gave all the time needed; skip ITI

                if dropout_streak is not None:
                    # Before the subject's failure streak: a device failing
                    # trial after trial is the rig, and the thing to look at
                    # first. The count starts again from here, so resuming on
                    # a tracker that was fixed gets a whole new run of chances
                    # and one that was not pauses again after as many.
                    heading = dropout_streak.heading()
                    self._streaks.dropout_pause_raised()
                    if not self._pauses.handle(result.record, fault=heading):
                        self._stop_reason = (
                            f"operator quit at the pause after trial {self._trial_index}"
                        )
                        break
                    continue

                if failure_streak is not None:
                    # The budget written as frame QA writes it (the same rule
                    # as the log line in _failure_streak): "7.5%", never a
                    # rounded "8%".
                    fault = failure_streak.heading(
                        threshold_percent(self._frame_monitor.dropped_fraction_budget)
                    )
                    if not self._pauses.handle(result.record, fault=fault):
                        self._stop_reason = (
                            f"operator quit at the pause after trial {self._trial_index}"
                        )
                        break
                    continue

                self._wait_iti(result.record)
        finally:
            self._teardown(file_handler, snapshot_written=snapshot_written)

    # ------------------------------------------------------------------
    # The inter-trial interval
    # ------------------------------------------------------------------

    def _validation_columns(self) -> dict[str, Any]:
        """The validation in force as a trial starts, for its row: whether
        it passed, when it ran (session clock) and its errors. A validation
        changes only between trials (a pause, a block break), so the one
        held at the start is the trial's. Nothing for a session with no eye
        tracker. Never raises: a row's bookkeeping does not stop a trial.
        """
        if self._eyetracker is None:
            return {}
        try:
            validation = self._eyetracker.validation
            if validation is None:
                status, t, mean, worst = "none", None, None, None
            else:
                status = (
                    "fault"
                    if validation.fault
                    else "aborted"
                    if validation.aborted
                    else "passed"
                    if validation.accepted
                    else "failed"
                )
                t = validation.t
                mean, worst = validation.mean_error_deg, validation.max_error_deg
        except Exception:
            log.exception("trial %d: reading the validation in force failed", self._trial_index)
            status, t, mean, worst = "unknown", None, None, None
        return {
            "validation_status": status,
            "validation_t": t,
            "validation_mean_error_deg": mean,
            "validation_max_error_deg": worst,
        }

    def _record_iti(self, ctx: TrialContext, result: TrialResult) -> None:
        """Put the trial's inter-trial interval on its row, before the row is
        written: the gap that came before it, as measured, and the one asked
        for after it.

        ``iti_before_s`` is TRIAL_END of the trial before to this trial's
        TRIAL_START, on the session clock: everything that happened between
        them, the wait and the bookkeeping. Absent when no interval came
        before (the first trial, one after a pause or a rest). ``iti_s`` is
        what will be waited after this trial, the error timeout
        (``iti_error_timeout_s``, 0 when none applies) included. The interval
        actually obtained after this trial is the next row's ``iti_before_s``.
        """
        record = result.record
        began, self._iti_began_t = self._iti_began_t, None
        started = record.get("t_trial_start")
        if began is not None and started is not None:
            record["iti_before_s"] = started - began
        timeout = 0.0
        if self._iti_error_timeout_s > 0 and self._is_subject_error(result):
            timeout = self._iti_error_timeout_s
        record["iti_error_timeout_s"] = timeout
        record["iti_s"] = self._iti_s + timeout

    def _is_subject_error(self, result: TrialResult) -> bool:
        """Does the error timeout follow this trial? Judged on what the
        subject did (config.models.ErrorTimeout)."""
        outcome = result.response_outcome
        if outcome.name in (PAUSED.name, ABORTED.name) or result.outcome.name == ABORTED.name:
            return False
        if result.lost_to_fault is not None and result.outcome_before_frame_qa is None:
            return False
        after = self._iti_error_timeout_after
        if not outcome.completed:
            return after in ("not_completed", "incorrect_or_not_completed")
        return outcome.success is False and after in ("incorrect", "incorrect_or_not_completed")

    def _wait_iti(self, record: dict[str, Any]) -> None:
        """Wait the trial's inter-trial interval (its row's ``iti_s``).

        Timed from the trial's end by default: the wait is what is left of
        the interval once the row is written and the pay is done. Bookkeeping
        that took longer than the interval is not a reason to stop a session:
        the next trial starts at once, the log says by how much, and the
        next row's ``iti_before_s`` holds the gap there really was.
        """
        planned = float(record.get("iti_s", self._iti_s))
        ended = record.get("t_trial_end")
        now = self._clock.now()
        self._iti_began_t = ended if ended is not None else now
        if planned <= 0:
            return
        if self._iti_timed_from == "after_bookkeeping" or ended is None:
            self._wait(planned)
            return
        remaining = ended + planned - now
        if remaining > 0:
            self._wait(remaining)
        else:
            log.warning(
                "trial %d: the work after the trial took %.0f ms, longer than its %.0f ms "
                "inter-trial interval; the next trial starts now and its row's iti_before_s "
                "records the gap",
                self._trial_index,
                (now - ended) * 1000,
                planned * 1000,
            )

    # ------------------------------------------------------------------
    # The session log's structure
    # ------------------------------------------------------------------

    def _devices_line(self) -> str:
        """Which backend drives each device this session, in one line.

        The snapshot holds the same facts, but a log that says "eyetracker
        viewpixx" on its third line is the one a reader opens first when a
        run looks wrong.
        """
        devices = self._cfg.rig.devices
        parts = [f"display {self._cfg.rig.display.backend}"]
        for name in ("eyetracker", "reward", "sync", "recording", "spikes"):
            device = getattr(devices, name, None)
            backend = getattr(device, "backend", None) if device is not None else None
            if name == "reward" and backend is not None and self._subject_kind == "human":
                # The rig has a line, and a human session never opens it.
                backend = f"{backend} (closed: human subject)"
            parts.append(f"{name} {backend if backend is not None else 'none'}")
        return ", ".join(parts)

    def _log_trial(
        self, attempt: int, record: dict[str, Any], outcome: Outcome, *, requeued: bool = False
    ) -> None:
        """One line per trial: the backbone a session log is read by."""
        detail = ""
        if record.get("abort_reason"):
            detail = f" ({record['abort_reason']})"
        elif record.get("frame_qa_reason"):
            detail = f" (was {record.get('outcome_before_frame_qa')}: {record['frame_qa_reason']})"
        elif record.get("fault", NO_FAULT) != NO_FAULT:
            # Neither an abort nor a recycle, yet a fault on the row: a device
            # stopped during the closing phase, after the measurement. The
            # engine flagged it and let the outcome stand (core/engine.py).
            detail = f" (fault {record['fault']} during its closing phase — the outcome stands)"
        log.info(
            "trial %d attempt %d: %s%s%s",
            self._trial_index,
            attempt,
            outcome.name,
            ""
            if outcome.completed
            else " — not completed, condition queued for retry"
            if requeued
            else " — not completed, condition re-served",
            detail,
        )

    def _log_session_end(self) -> None:
        """The last line the session writes about itself, so a log that stops
        mid-trial can be told from one that ended: how it ended, how many
        trials were served, and how their rows came out."""
        rows = self._recorder.trials
        counts = Counter(str(row.get("outcome")) for row in rows)
        outcomes = ", ".join(f"{name} {count}" for name, count in sorted(counts.items()))
        exc = sys.exc_info()[1]
        if exc is not None and not isinstance(exc, KeyboardInterrupt):
            log.error(
                "session end: FAILED on trial %d after %d rows (%s) — %s: %s",
                self._trial_index,
                len(rows),
                outcomes or "no rows",
                type(exc).__name__,
                exc,
            )
            return
        status = self._terminal_status(teardown_failed=False)
        reason = self._interrupt_reason() or self._stop_reason
        if reason is not None and status == "stopped":
            status = f"stopped ({reason})"
        log.info(
            "session end: %s — %d trials served, %d rows recorded (%s)",
            status,
            self._trial_index,
            len(rows),
            outcomes or "no rows",
        )

    # ------------------------------------------------------------------

    def _assemble_trial(
        self,
        condition: Condition,
        attempt: int,
        scheduler_columns: dict[str, Any] | None = None,
    ) -> tuple[TrialContext, list]:
        setup = TrialSetup(
            cfg=self._cfg,
            screen=self._screen,
            display=self._display,
            rng=self._task_rng,
            refresh_rate_hz=self._refresh_rate_hz,
            site=self._identity.site,
            trial_index=self._trial_index,
            attempt=attempt,
            condition=condition,
            exposure=self._exposure,
        )
        # For the presentation table, which rows a trial that leaves no
        # trials row as well (session/recorder.py); a no-op otherwise.
        self._recorder.begin_trial(self._trial_index, attempt)
        plan = self._build_trial(setup)
        self._publish_trial_view(plan, condition, attempt)
        record = {
            "trial_index": self._trial_index,
            "attempt": attempt,
            # Which protocol ran this trial (core/trial.py TRIAL_RECORD_COLUMNS).
            # On the row, not only in the folder name, because rows travel:
            # into the database, into a table concatenated across runs.
            "experiment_version": self._identity.experiment.version,
            # The validation this trial's gaze is read under (core/trial.py
            # TRIAL_RECORD_COLUMNS); only on a session with an eye tracker.
            **self._validation_columns(),
            # Who the subject was (core/trial.py TRIAL_RECORD_COLUMNS); only
            # when the params say, so a run of undeclared params writes the
            # same columns it always did.
            **({"subject_kind": self._subject_kind} if self._subject_kind is not None else {}),
            # The training-ladder stage this session runs (core/trial.py
            # TRIAL_RECORD_COLUMNS); only on a training stage's rows.
            **self._training_stage_columns,
            # Stage and ramp values first, so a task that records a column of
            # the same name wins — the task's own measurement is never
            # shadowed by bookkeeping.
            **(self._training.stamp() if self._training is not None else {}),
            # The scheduler's columns (core/trial.py SCHEDULER_RECORD_COLUMNS),
            # under the condition and the task for the same reason.
            **(scheduler_columns or {}),
            **condition.params,
            **plan.record,
        }
        ctx = TrialContext(
            clock=self._clock,
            screen=self._screen,
            rng=self._task_rng,
            trial_index=self._trial_index,
            params=dict(condition.params),
            stimuli=plan.stimuli,
            regions=plan.regions,
            record=record,
        )
        if self._trial_state is not None:
            ctx.value_sink = self._trial_state.set_value
            self._trial_state.begin(self._trial_index, attempt, plan.frames)
        return ctx, plan.phases

    def _wait_at_instructions(self) -> bool:
        """The instruction screen's wait (``await_start``): True to start.

        With the live monitor open and somebody to answer, the screen is
        published as ``waiting`` and offered to the page — Resume starts, Quit
        cancels — so the operator need not click into the subject's window to
        press SPACE (session/operator_commands.py ``offer``; the gate reads
        the page between its keys, session/builder.py _psychopy_await_start).
        """
        assert self._await_start is not None
        operator = self._operator
        if operator is None or self._on_pause_attended is False:
            return self._await_start()
        quit_keys = getattr(self._quit_confirmation, "quit_keys", ("escape",))
        operator.offer(
            Offer(
                "waiting",
                {
                    "resume": "the session starts",
                    "quit": "the session is cancelled; nothing more is recorded",
                },
                {
                    "resume": instructions_start_key(quit_keys),
                    "quit": " or ".join(key_label(key) for key in quit_keys),
                },
                "the instructions screen",
            )
        )
        self._publish_live_monitor(
            "waiting", "Instructions on the subject's screen: Resume starts, Quit cancels."
        )
        try:
            started = self._await_start()
        finally:
            operator.withdraw("the instructions screen had been answered; not acted on")
        if started:
            self._publish_live_monitor("running")
        return started

    def _quit_asked(self, where: str) -> None:
        """A quit key at the rig is waiting for its second ESC: said on the
        live monitor, in the status the session is in."""
        if self._live_monitor is None:
            return
        keys = getattr(self._quit_confirmation, "keys_label", "ESC")
        confirm = "a second ESC quits" if keys == "ESC" else f"press {keys} again to quit"
        self._publish_live_monitor(
            self._live_monitor_status or "running",
            f"{keys} pressed at the rig ({where}): {confirm}, any other key goes back.",
        )

    def _procedure_control(self) -> ProcedureControl:
        """The page's hold on a running eye-tracker procedure
        (session/procedure_control.py), with this session's channels: the
        Trial view's, the gaze channel and the operator's switches."""
        assert self._operator is not None
        monitor = self._live_monitor
        gaze_sink = getattr(monitor, "publish_gaze", None) if self._tracker is not None else None
        return ProcedureControl(
            operator=self._operator,
            screen=self._screen,
            clock=self._clock,
            publish_view=getattr(monitor, "publish_trial", None),
            camera=self._procedure_camera,
            trial_index=lambda: self._trial_index,
            gaze_sink=gaze_sink,
            gaze_switch=getattr(monitor, "gaze_traces_on", None),
            manual_reward=(
                self._manual_reward_in_procedure if self._manual_reward is not None else None
            ),
        )

    def _manual_reward_in_procedure(self) -> tuple[Result, str, str]:
        """The live monitor's Reward button during an eye-tracker procedure:
        one manual reward, recorded as the pause menu's is."""
        assert self._manual_reward is not None
        if self._manual_delivers_nothing():
            self._emit_session_event(
                "REWARD_CANCELLED",
                {"manual": True, **self._manual_reward_payload, "cancelled_by": ZERO_WIDTH},
            )
            return (
                "refused",
                "the manual reward is zero-width: nothing was delivered",
                "No reward — the manual reward is set to zero width.",
            )
        try:
            self._manual_reward()
        except RewardLatchedError as e:
            self._emit_session_event(
                "REWARD_CANCELLED",
                {
                    "manual": True,
                    **self._manual_reward_payload,
                    "cancelled_by": CANCELLED_BY_LINE_FAULT,
                    **trace_payload(self._reward),
                },
            )
            return (
                "refused",
                f"the reward was refused: {e}",
                "Reward refused — the reward line faulted.",
            )
        except Exception as e:
            log.exception("manual reward failed during an eye-tracker procedure")
            self._emit_session_event(
                "REWARD_FAILED",
                {
                    "manual": True,
                    **self._manual_reward_payload,
                    "error": str(e),
                    "uncertain": isinstance(e, RewardUncertainError),
                    **trace_payload(self._reward),
                },
            )
            return "failed", f"the reward failed: {e}", "Manual reward failed — check the pump."
        self._emit_session_event(
            "REWARD",
            {"manual": True, **self._manual_reward_payload, **trace_payload(self._reward)},
        )
        return "applied", "one reward delivered; the walk carries on", "Manual reward delivered."

    def _manual_delivers_nothing(self) -> bool:
        """Is the session's manual reward a zero-width train? Read from the
        payload every manual event carries. Such a reward is never sent to
        the pump and never recorded as delivered."""
        pulses = self._manual_reward_payload.get("pulses") or {}
        return (
            isinstance(pulses, dict)
            and "n_pulses" in pulses
            and "pulse_ms" in pulses
            and (pulses["n_pulses"] < 1 or pulses["pulse_ms"] < 1)
        )

    def _procedure_camera(self) -> dict[str, Any]:
        """What the Trial view says of the camera while a procedure runs: it
        streams (session/eyetracker.py), so it is live, or the reason not."""
        monitor = self._eyetracker
        if monitor is None or not monitor.has_camera:
            return {
                "live": False,
                "has_frames": False,
                "reason": "This eye tracker gives the session no camera image.",
            }
        if monitor.camera_switched_off:
            camera = monitor.trial_camera()  # the switch's own sentence
            return {**camera, "live": False}
        return {"live": True, "has_frames": True, "reason": "Live while the procedure runs."}

    def _publish_trial_view(self, plan: TrialPlan, condition: Condition, attempt: int) -> None:
        """Send the live monitor's Trial view the picture of the trial about to
        run (task/schematic.py), before its first frame.

        One small JSON on its own channel, never a state publish:
        between trials, where the session already spends its bookkeeping
        time. Its gaze follows frame by frame (live_monitor/gaze.py, wired in
        session/builder.py).
        """
        # An optional capability of the live monitor, looked up here and
        # nowhere else: a monitor written before the Trial view (a harness's
        # stand-in, an experiment's own) simply gets no trial pictures.
        self._trial_view = None
        self._trial_plan = plan
        self._trial_planned_fields = tuple(set(plan.record) | set(condition.params))
        _, by_gaze = _response_by(plan)
        if self._gaze_traces is not None:
            # Where this trial's eye trace starts: the onset its gaze response
            # is timed from (StimulusResponse's onset_event, or a task's own
            # response phase that names one).
            self._gaze_traces.note_onset(self._trial_index, _gaze_response_onset(plan))
        said = bool(self._answered_by_gaze)
        self._answered_by_gaze = by_gaze and self._answered_by_gaze is not False
        if bool(self._answered_by_gaze) != said and self._live_monitor is not None:
            # The responses panel changes what it says the moment the session
            # knows how its trials are answered, not a trial later: at most
            # twice in a session, so not a cost paid before every trial.
            self._publish_live_monitor(
                self._live_monitor_status or "running", self._live_monitor_message
            )
        publish_trial = getattr(self._live_monitor, "publish_trial", None)
        if publish_trial is None:
            return
        self._note_stream_switches()
        if plan.choices:
            self._trial_choice_labels.update(choice_labels(plan.choices))
        view = trial_view(
            schematic=tuple(plan.schematic) if plan.schematic is not None else None,
            regions=plan.regions,
            screen=self._screen,
            trial_index=self._trial_index,
            attempt=attempt,
            condition=condition.params,
            t=self._clock.now(),
            choices=plan.choices,
            frames=plan.frames,
            stream=plan.stream,
            readout=plan.readout,
            readout_history=tuple(self._readout_finals(plan)),
        )
        view["gaze"] = self._tracker is not None
        if self._eyetracker is not None:
            view["camera"] = self._eyetracker.trial_camera()
        else:
            view["camera"] = {
                "live": False,
                "has_frames": False,
                "reason": "This rig has no eye tracker."
                if self._tracker is None
                else "This eye tracker gives the session no camera image.",
            }
        self._trial_view = view
        publish_trial(view)

    def _readout_finals(self, plan: TrialPlan) -> deque[float]:
        """The earlier final values of the plan's readout's group (created
        empty on first use); an empty deque for a plan with no readout."""
        readout = plan.readout
        if readout is None:
            return deque()
        return self._readout_history.setdefault(
            (readout.name, readout.group), deque(maxlen=_READOUT_HISTORY)
        )

    def _publish_trial_result(self, record: dict[str, Any]) -> None:
        """Publish the running trial's picture again, with its result
        (task/choices.py ``trial_result``): what was chosen, whether it was
        right, the RT and the line to print. Between trials, from the row as
        written; a no-op without a published picture. A readout's final value
        (``record_key``) joins its group's history first, so this message's
        history is retained for the next picture. Never raises: the live monitor is a view of
        the data, and a malformed row or a task's failing ``result_line``
        gives a plainer line, not a stopped session."""
        plan, view = self._trial_plan, self._trial_view
        if plan is None:
            return
        readout = plan.readout
        values: dict[str, Any] = self._trial_state.values if self._trial_state is not None else {}
        if readout is not None and readout.record_key is not None:
            final = record.get(readout.record_key)
            if (
                isinstance(final, (int, float))
                and not isinstance(final, bool)
                and np.isfinite(final)
            ):
                self._readout_finals(plan).append(float(final))
                values[readout.name] = float(final)
        publish_trial = getattr(self._live_monitor, "publish_trial", None)
        if view is None or publish_trial is None:
            return
        try:
            response_fields, by_gaze = _response_by(plan)
            result = trial_result(
                record,
                plan.choices,
                result_line=plan.result_line,
                values=values,
                response_fields=response_fields,
                planned_fields=self._trial_planned_fields,
                by_gaze=by_gaze,
            )
        except Exception:  # a view of the data must not end the recording of it
            log.exception(
                "trial %s: its result could not be built for the live monitor", self._trial_index
            )
            return
        message = {**view, "result": result}
        # The picture's history contains earlier trials only. The new final
        # is retained for the NEXT picture, and is drawn separately as the
        # result's final marker now, never counted as an "earlier trial".
        publish_trial(message)

    def _apply_stage_transition(self) -> bool:
        """Move the subject if the curriculum says so. Returns False when the
        session should stop (a finished curriculum that asked to stop)."""
        assert self._training is not None
        change = self._training.transition()
        if change is not None:
            # Emitted like any other event, so a stage change lands in
            # events.csv and — where a rig maps it — on a sync line.
            self._emit_session_event(
                "STAGE_CHANGED",
                {"from": change.from_stage, "to": change.to_stage, "reason": change.reason},
            )
            self._display.show_message(f"stage: {change.to_stage}")
            # A correction owed for a trial missed at the old stage is not
            # run at the new one (paradigms/correction.py).
            drop = getattr(self._source, "drop_pending", None)
            if callable(drop) and drop():
                log.info("stage changed: the correction trial that was owed is dropped")
        # Every transition rebinds the task's reward policy to a copy scaled
        # for the new stage. The runner's payer pays from its own reference,
        # so it has to re-read it here — otherwise the pump keeps delivering
        # the previous stage's amount while every row stamps the new scale,
        # and the data claims a reward that was never given.
        self._payer.policy = self._training.reward_policy
        if self._training.complete and self._training.stop_when_complete:
            log.info("curriculum complete; ending the session")
            return False
        return True

    def on_session_command(self, command: Any) -> None:
        """Commands the engine handed on: the training stage keys, and the
        calibrate key pressed during a trial, which is refused.

        Stage keys are queued rather than applied: this arrives mid-trial, and
        the transition happens between trials like every other one.
        """
        name = KEYBOARD_COMMAND_NAMES.get(command)
        if name is not None and (refusal := status_refusal(name, "running")) is not None:
            # A rig key the controls table does not allow during a trial
            # (today: C, calibrate, which runs only while the task is
            # paused). The same table and wording as the live monitor's
            # buttons, on every rig. The trial goes on; the refusal is
            # logged, written to events.csv as OPERATOR_COMMAND from the
            # keyboard, and listed under the page's buttons. Never drawn on
            # the rig's screen: during a trial that is the subject's screen.
            log.warning("%s key during a trial refused: %s", name, refusal)
            self._record_intervention(name, "keyboard", "refused", refusal)
            return
        if self._training is None:
            log.info("ignoring %s: this session has no curriculum", command)
            return
        if command is Command.PROMOTE_STAGE:
            self._training.request(+1)
        elif command is Command.DEMOTE_STAGE:
            self._training.request(-1)
        elif command is Command.HOLD_STAGE:
            held = self._training.toggle_hold()
            self._display.show_message(
                "stage transitions held" if held else "stage transitions resumed"
            )

    def _on_engine_command(self, command: Command, source: str, acted: bool) -> None:
        """A command the engine took off its source during a trial
        (``TrialEngine.observe_commands``). A key at the rig goes on the
        record here, as the page's click on the same button did when it was
        taken off the queue (``OperatorCommands.take_for_trial``): which key,
        and whether the engine acted on it. Said before the engine acts, as
        the page's acknowledgement is. A manual reward's own event (REWARD,
        REWARD_FAILED, REWARD_CANCELLED) says what the valve did."""
        if source != LOCAL_SOURCE:
            return  # the page's: acknowledged as it was taken
        name = KEYBOARD_COMMAND_NAMES.get(command)
        if name is None or status_refusal(name, "running") is not None:
            return  # refused, and recorded, in on_session_command
        if not acted:
            self._record_intervention(
                name,
                "keyboard",
                "discarded",
                "read on the same frame as a key that ended the trial; not acted on",
            )
        elif name in STAGE_COMMANDS and self._training is None:
            self._record_intervention(
                name, "keyboard", "refused", "this session runs no curriculum"
            )
        else:
            self._record_intervention(name, "keyboard", "applied", KEYBOARD_TRIAL_NOTES[name])

    def _record_intervention(self, name: str, source: str, result: Result, note: str) -> None:
        """Record a command no page sent — a key at the rig, or what a fault
        made the session do — as an OPERATOR_COMMAND event, and, with a live
        monitor, in the record the page lists under its buttons. The
        ``request_id`` is the session's own: ``<source>-<n>``."""
        self._recorded_by_source[source] += 1
        request_id = f"{source}-{self._recorded_by_source[source]}"
        if self._operator is not None:
            record = (
                self._operator.record_fault if source == "fault" else self._operator.record_keyboard
            )
            record(name, request_id, result, note)
        else:
            self._emit_session_event(
                "OPERATOR_COMMAND", command_payload(name, request_id, source, result, note)
            )

    def _log_fault_trial(
        self, attempt: int, result: TrialResult, fault: str, *, pay_failed: bool
    ) -> None:
        """The WARNING a trial lost to a system fault gets: which trial, what
        failed, what the subject was paid, and that the trial is served again.

        One line per such trial, beside the trial's own INFO line, because
        this is what an experimenter reading session.log afterwards needs in
        one place: a trial that failed through no fault of the subject's, and
        was not held against them. WARNING because the rig failed — a display
        dropping frames or a tracker dropping out, several times in a
        session, is the rig to fix before the next one.
        """
        cause = _FAULT_CAUSES.get(fault, f"a device health check failed ({fault})")
        # What the device said about it, when it said anything — the row's
        # fault_detail — so the lab can tell a pulled cable from a Host PC
        # abort from this line alone.
        detail = result.record.get("fault_detail")
        log.warning(
            "trial %d attempt %d: %s%s — a system fault, not the subject's. %s. Flagged "
            "fault=%s; the condition will be served again, and the trial is not counted "
            "against the subject.",
            self._trial_index,
            attempt,
            cause,
            f" ({detail})" if detail else "",
            self._payer.describe_fault_pay(result, fault, pay_failed),
            fault,
        )

    def _note_reward_fault(self, record: dict[str, Any] | None = None) -> str | None:
        """The fault the reward queue is latched on, or None; recorded the
        first time it is seen.

        Recording is the REWARD_FAULT_LATCHED event, once per latch, and —
        given a trial's ``record`` — the row's ``fault`` /``fault_detail``,
        unless the row already names a fault (the health check's abort wrote
        this same one; frame QA's or the tracker's stays). The outcome is
        left alone: a trial whose pay faulted after its response is still
        the subject's trial, flagged as the closing-phase flag is.
        """
        latch = self._reward_latch
        fault = latch.fault if latch is not None else None
        if fault is None:
            self._reward_fault_reported = None
            return None
        if record is not None and record.get("fault", NO_FAULT) in (None, "", NO_FAULT):
            record["fault"] = FAULT_REWARD_LINE
            record["fault_detail"] = fault
        if self._reward_fault_reported != fault:
            self._reward_fault_reported = fault
            log.error(
                "REWARD LINE FAULTED on trial %d: every further reward is refused and the "
                "session pauses until the operator resets the fault. %s",
                self._trial_index,
                fault,
            )
            self._emit_session_event("REWARD_FAULT_LATCHED", {"fault": fault})
        return fault

    def _hold_for_reward_fault(self) -> bool:
        """Keep the session at the pause screen while the reward queue is
        latched. True once it is clear; False when the session ends here
        instead, with ``_stop_reason`` saying which way: session.json then
        says stopped, never complete.

        A resume that leaves the fault in place brings the pause back: no
        trial runs on a line whose state is unknown. A run nobody attends
        (no pause strategy: a simulation, a dry run) has nobody to reset it
        and its pauses resume by themselves, so it ends here, the way a quit
        does: the trials so far are saved by the ordinary teardown, and no
        further trial runs unrewarded.
        """
        while self._note_reward_fault() is not None:
            if not self._on_pause_attended:
                log.error(
                    "the reward line faulted and nobody is at the rig to inspect it and "
                    "reset the fault: the session ends here, with the trials so far saved"
                )
                self._stop_reason = REWARD_FAULT_UNATTENDED
                return False
            self._iti_began_t = None
            if not self._pauses.handle({}, fault=self._reward_line_fault_heading()):
                self._stop_reason = REWARD_FAULT_QUIT
                return False
        return True

    def _pay_procedure_target(
        self,
        procedure: Literal["calibration", "validation"],
        target_index: int,
        accepted: Literal["manual", "auto", "manual_sent"] = "auto",
    ) -> None:
        """Pay one target of an eye-tracker walk: a calibration target its
        ``on_calibration_target``, a validation target its
        ``on_validation_target`` (the calibration amount when the task sets
        none). ``accepted`` is how the target was taken: ``manual`` at the
        experimenter's press, ``auto`` by the routine, ``manual_sent`` at an
        accept sent to an EyeLink's calibration, which says the experimenter
        judged the eye on the target and not that the Host PC took it. The
        record also carries ``accept_pays``, the mode the walk paid under."""
        policy = self._payer.policy
        if self._reward is None or policy is None:
            return
        pulses = policy.pulses_for_target(procedure)
        if pulses is None:
            return
        payload = {
            "procedure": procedure,
            "target_index": target_index,
            "accepted": accepted,
            "accept_pays": self._accept_pays,
            "pulses": pulses.model_dump(mode="json"),
        }
        if delivers_nothing(pulses):
            # Zero width: the pump is not asked and nothing is recorded as
            # paid. Said once per target, so the record shows why a walk
            # that should have paid did not.
            self._emit_session_event("REWARD_CANCELLED", {**payload, "cancelled_by": ZERO_WIDTH})
            return
        try:
            self._reward.deliver(pulses)
        except RewardLatchedError as refused:
            # Refused by the latched reward queue: nothing was delivered and
            # the hardware was not asked. Recorded as cancelled, and the
            # procedure unwinds as it does for a pump failure.
            self._emit_session_event(
                "REWARD_CANCELLED",
                {
                    **payload,
                    "cancelled_by": CANCELLED_BY_LINE_FAULT,
                    **trace_payload(self._reward),
                },
            )
            raise SessionError(
                f"Reward refused during {procedure} target {target_index}: the reward line "
                "faulted. Inspect the valve and the line before starting another session."
            ) from refused
        except Exception as error:
            log.exception("reward failed for %s target %d", procedure, target_index)
            self._emit_session_event(
                "REWARD_FAILED",
                {
                    **payload,
                    "error": str(error),
                    "uncertain": isinstance(error, RewardUncertainError),
                    **trace_payload(self._reward),
                },
            )
            # The procedure has no pump-check pause of its own. Unwind it
            # before another target (or trial) can attempt a delivery.
            raise SessionError(
                f"Reward failed during {procedure} target {target_index}. Check the pump "
                "before starting another session."
            ) from error
        else:
            self._emit_session_event("REWARD", {**payload, **trace_payload(self._reward)})

    def _note_recording_status(self) -> None:
        """Between trials: what the external recorder last said, when it is
        not what it said before. A read of a stored answer (the asking is on
        another thread, devices/recording.py), so it costs the trial loop no
        wait. The session carries on whatever it finds: it is written down,
        and said loudly."""
        changed = getattr(self._recording, "status_change", None)
        if changed is None:
            return
        try:
            status = changed()
        except Exception:  # a record of the recorder, not the session
            log.exception("reading the recording status failed")
            return
        if status is None:
            return
        self._recording_answer = status.to_dict()
        self._emit_session_event("RECORDING_STATUS", self._recording_answer)
        if status.verified:
            log.info(
                "recording after trial %d: verified, saving %s",
                self._trial_index,
                status.file_base,
            )
        else:
            log.warning(
                "recording after trial %d: NOT VERIFIED (%s): %s",
                self._trial_index,
                status.state,
                status.reason,
            )

    def _emit_session_event(self, name: str, payload: dict[str, Any]) -> None:
        """An event between trials, with no trial record to mirror it into."""
        self._bus.emit(
            Event(
                name=name,
                t=self._clock.now(),
                trial_index=self._trial_index,
                payload=payload,
            )
        )

    def _emit(self, ctx: TrialContext, name: str, payload: dict[str, Any]) -> None:
        """Emit a between-trials event. Stamped now and mirrored into the
        record exactly as the engine does mid-trial, so the two sources of
        events are indistinguishable downstream."""
        t = self._clock.now()
        ctx.record[f"t_{name.lower()}"] = t
        self._bus.emit(Event(name=name, t=t, trial_index=self._trial_index, payload=payload))

    def _block_break(self, done: int, total: int) -> bool:
        """The rest between blocks: the pause screen, headed with how far
        the session has got, until the experimenter resumes. Returns False
        when they quit instead.

        Its own heading and colour, because the pause menu now also leads
        with faults, and a subject looking at the screen during a break must
        not be looking at the thing that appears when a calibration dies.
        The block count is the heading because "how much longer" is the one
        question a break gets asked.

        Under ``validate_after_break`` resuming from the break validates the
        eye tracker's calibration first, before this block's first trial is
        built: the pause runs the V key's validation, and the break ends only
        once it passes or the experimenter resumes on one that did not
        (PauseController.handle, ``validate_before_resuming``).
        """
        log.info(
            "block %d of %d complete: taking the break%s",
            done,
            total,
            # Said in the log's own line for the break, so a reader can see
            # which breaks were meant to end with a validation, and find the
            # validation's verdict right after it.
            "; the eye tracker's calibration is validated before the next block"
            if self._validates_after_break
            else "",
        )
        self._emit_session_event(
            "PAUSED", {"reason": "block_break", "blocks_done": done, "blocks_total": total}
        )
        return self._pauses.handle(
            {},
            rest=f"BLOCK {done} OF {total} COMPLETE — REST",
            validate_before_resuming=self._validates_after_break,
        )

    def _failure_streak(self, outcome: Outcome, fault: str | None) -> FailureStreak | None:
        """Count this trial toward the subject's failure streak (the rules are
        StreakMonitor.count_failure's); the streak, logged, on the trial that
        reaches the task's limit, which the caller turns into a pause.

        ``fault`` is the system fault the trial was lost to
        (``TrialResult.lost_to_fault``), or None.
        """
        streak = self._streaks.count_failure(
            outcome, fault=fault, display_failing=self._display_was_failing()
        )
        if streak is None:
            return None
        if streak.display_trials:
            log.warning(
                "%d trials in a row not completed, the last %s on trial %d, and %d of them "
                "dropped more than %s of their frames: pausing. The display was failing "
                "through this streak, and a panel missing vsyncs causes real fixation breaks "
                "— check the display before recalibrating.",
                streak.count,
                outcome.name,
                self._trial_index,
                streak.display_trials,
                # The budget exactly as configured. Whole percents wrote a
                # 7.5% budget as "8%", which the trials counted here (each over
                # 7.5%) need not have dropped.
                threshold_percent(self._frame_monitor.dropped_fraction_budget),
            )
        else:
            log.warning(
                "%d trials in a row not completed, the last %s on trial %d: pausing. The "
                "subject may not be seeing what this session is measuring — a calibration "
                "that passed but sits at the edge of the fixation window looks exactly like "
                "this.",
                streak.count,
                outcome.name,
                self._trial_index,
            )
        return streak

    def _autopilot_gave_up(self, outcome: Outcome, fault: str | None) -> bool:
        """Count this trial toward the autopilot's run of trials not completed
        (the rules are StreakMonitor.count_autopilot_failure's). True on the
        trial that reaches the limit: the session ends there by the ordinary
        teardown, "stopped", with the reason in session.json and the log.
        Always False with a person in the chair."""
        streak = self._streaks.count_autopilot_failure(outcome, fault=fault)
        if streak is None:
            return False
        reason = streak.message(self._autopilot or "the task")
        log.error(
            "%s Trial %d was the last; the trials so far are saved.", reason, self._trial_index
        )
        self._stop_reason = reason
        self._ended_without_progress = reason
        return True

    @property
    def ended_without_progress(self) -> str | None:
        """Why the session ended itself short of its plan — the task's
        autopilot left too many trials in a row not completed — or None. A
        launcher exits non-zero on it, so the run is not filed as a success."""
        return self._ended_without_progress

    def _display_was_failing(self) -> bool:
        """Did the trial that just ended drop more of its frames than frame QA's
        budget allows?

        False on a simulated display: its frame times measure how accurately
        the host can wait, not a panel, which is also why the session builder
        stands frame QA down there (session/builder.py).
        """
        if getattr(self._display, "kind", None) == "simulated":
            return False
        frames = self._frame_monitor.last_trial
        return (
            frames is not None
            and frames.dropped_fraction > self._frame_monitor.dropped_fraction_budget
        )

    def _dropout_streak(self, outcome: Outcome, record: dict[str, Any]) -> DropoutStreak | None:
        """Count this trial toward the device's dropout streak (the rules are
        StreakMonitor.count_dropout's); the streak, logged, on every trial from
        ``max_consecutive_dropouts`` on until its pause is raised."""
        streak = self._streaks.count_dropout(outcome, record)
        if streak is None:
            return None
        log.warning(
            "a device failed its health check (%s) on %d trials in a row, the last trial %d%s: "
            "pausing so the device can be checked. Every one of them that the fault cut short "
            "is served again.",
            streak.fault,
            streak.count,
            self._trial_index,
            f" — {streak.detail}" if streak.detail else "",
        )
        return streak

    def _require_tracker_calibration(self) -> bool:
        """Before trial 1: a tracker that can say it holds no calibration
        stops the session at the pause screen, with that reason, until the
        experimenter has calibrated (or chosen to go on). Returns False
        when they quit instead.

        Only trackers with the optional ``calibration_state`` capability
        (the TRACKPixx3) are asked; the EyeLink's Host PC owns its own
        calibration and the stand-ins have none. Gaze from an uncalibrated
        device is not a position, and a session that ran on it would look
        like a session where the subject never fixated — every trial a
        fixation break, nothing in the record saying why.
        """
        state = getattr(self._tracker, "calibration_state", None)
        if state is None or state():
            return True
        key = command_labels(self._keymap).get(Command.CALIBRATE)
        log.warning("the eye tracker reports NO calibration before trial 1")
        hint = f" — press {key} to calibrate" if key is not None else ""
        return self._pauses.handle({}, fault=f"TRACKER NOT CALIBRATED{hint}")

    def _reward_line_fault_heading(self) -> str:
        label = command_labels(self._keymap).get(Command.MANUAL_REWARD)
        if label is None:
            return (
                "REWARD LINE FAULTED — rewards are stopped. Inspect the valve and line "
                "before resetting the fault with the live monitor."
            )
        return REWARD_LINE_FAULT_HEADING.replace("press R (Reward)", f"press {label} (Reward)")

    def _start_tracker_trial(self, ctx: TrialContext, attempt: int) -> None:
        """Refresh the tracker's operator overlay and open its recording
        segment, in that order, before the trial's first frame.

        A trial starting is the session running again, however it got here
        (a resume, the calibration request before trial 1 answered): a failed
        procedure's guide comes off the live monitor, and a live monitor
        still saying "calibrating" is told "running".
        """
        if self._eyetracker is not None:
            dismissed = self._eyetracker.dismiss_procedure()
            if dismissed or self._live_monitor_status == PROCEDURE_STATUS:
                self._publish_live_monitor("running")
        if self._tracker is None:
            return
        # The overlay first: an EyeLink's Host PC draws only while offline,
        # so its screen is drawn and the recording then starts on it.
        self._tracker.draw_host_overlay(host_overlay_shapes(self._screen, ctx.regions))
        self._tracker.start_trial(ctx.trial_index, f"attempt {attempt}")

    def _device_summary(self, status: str) -> list[dict[str, Any]] | None:
        """What the session knows of its devices, for the monitor's device
        view. Stored answers only (the recorder's last, the reward latch):
        nothing is asked of a device here."""
        if self._device_identities is None:
            return None
        latch = self._reward_latch
        try:
            return device_status(
                self._device_identities,
                self._cfg.rig,
                recording=self._recording_answer,
                reward_fault=latch.fault if latch is not None else None,
                ended=status in _ENDED_STATUSES,
            )
        except Exception:  # the view of the devices, not the session
            log.exception("summarising the devices for the live monitor failed")
            return None

    def _publish_live_monitor(
        self, status: str, message: str | None = None, full: bool = False
    ) -> dict[str, Any]:
        """Push one snapshot to the browser.

        Between trials the snapshot carries only the most recent
        ``live_monitor.max_rows`` trials and events. Sending the whole history
        after every trial makes publishing cost grow with the square of the
        session's length, and a long session spends that time between trials
        where a subject is waiting. ``full=True`` — used once, at teardown —
        builds the complete state that gets written to disk.
        """
        if self._live_monitor is None:
            return {}
        if self._stream_switches is not None:
            self._note_stream_switches()
        self._live_monitor_revision += 1
        # The panels no trial record produces: the live analysis's, then the
        # eye tracker's. A camera frame is read only while the device is
        # between trials and somebody is looking (paused, or a procedure
        # running), and the pixels stay out of the copy written to disk.
        extra_panels: list[dict[str, Any]] = [self._frame_timing_panel()]
        # A session that pays through the reward line (a monkey's, training
        # or experiment): what each trial paid and the juice so far.
        if self._reward is not None:
            events = self._recorder.events_since(self._juice_event_cursor)
            self._juice_ledger.update(events)
            self._juice_event_cursor += len(events)
            extra_panels.append(
                {
                    "title": "Juice delivered",
                    "section": "Reward",
                    "data": self._juice_ledger.payload(),
                }
            )
        if self._live is not None:
            extra_panels += self._live.panels()
        if self._eyetracker is not None:
            extra_panels += self._eyetracker.panels(
                camera=status in CAMERA_STATUSES and not full, image=not full
            )
        state = live_monitor_state(
            revision=self._live_monitor_revision,
            status=status,
            identity={
                "subject": self._cfg.info.subject,
                "session": self._cfg.info.session,
                "run": self._cfg.info.run,
                "task_name": self._cfg.info.task_name,
            },
            trials=self._recorder.trials,
            events=self._recorder.events,
            spec=self._live_monitor_spec,
            condition_fields=self._condition_fields,
            training=(
                self._training.stamp()
                if self._training is not None
                else self._live_training_stage()
            ),
            message=message,
            max_rows=None if full else self._cfg.rig.live_monitor.max_rows,
            extra_panels=extra_panels,
            # A panel whose payload fails its check is drawn as an error card
            # and reported, never raised: this runs after every trial and in
            # teardown, and a broken view of the data must not end the
            # recording of it.
            on_invalid_panel=self._report_invalid_panel,
            controls=self._operator.controls(status) if self._operator is not None else None,
            commands=self._operator.recent() if self._operator is not None else (),
            # The guide panel to an eye-tracker procedure (running, or failed
            # and not yet resumed past); never in the saved copy, which is a
            # record of the session, not of a moment at the rig.
            procedure=(
                self._eyetracker.procedure if self._eyetracker is not None and not full else None
            ),
            calibration_routine=(
                self._eyetracker.calibration_routine
                if self._eyetracker is not None and not full
                else None
            ),
            # A keyboard rig's page drops the gaze panels and says so; a
            # simulated tracker is a tracker (it is wired like a real one).
            has_eye_tracker=self._tracker is not None,
            choice_labels=self._trial_choice_labels,
            answered_by_gaze=bool(self._answered_by_gaze),
            devices=self._device_summary(status),
            gaze_traces=self._updated_gaze_traces(),
        )
        if self._frame_monitor.has_measurements:
            state["frame_drops"] = self._frame_monitor.n_dropped
        self._live_monitor_status = status
        self._live_monitor_message = message
        self._live_monitor.publish(state)
        return state

    def _updated_gaze_traces(self) -> TraceStore | None:
        """The eye-trace store with the frames recorded since the last publish
        filed, or None on a session that keeps none. Never raises: a broken
        view of the gaze must not end the recording of it."""
        if self._gaze_traces is None:
            return None
        try:
            self._gaze_traces.update()
        except Exception:  # pragma: no cover - defensive; logged and dropped
            log.exception("eye traces could not be updated; the panel is left out")
            self._gaze_traces = None
        return self._gaze_traces

    def _publish_from_pause(self, status: str, message: str | None = None) -> dict[str, Any]:
        """The pause controller's live monitor publisher. It says "running"
        exactly when the pause ends in a resume, and a resume is what takes a
        failed procedure's guide down (EyeTrackerMonitor.dismiss_procedure):
        until then the guide stays, so the operator has seen the failure."""
        if status == "running" and self._eyetracker is not None:
            self._eyetracker.dismiss_procedure()
        return self._publish_live_monitor(status, message)

    def _live_training_stage(self) -> dict[str, Any] | None:
        """The training-ladder stage, for the live monitor's header; None
        when this session is not a training stage."""
        stage = self._identity.training
        if stage is None:
            return None
        keys = ("ladder", "ladder_title", "stage", "stage_title", "stage_number", "stage_count")
        tally = stage_tally(self._recorder.trials, str(stage.get("success")))
        return {**{key: stage.get(key) for key in keys}, "success": stage.get("success"), **tally}

    def _report_invalid_panel(self, title: str, problem: str) -> None:
        """One ERROR line in session.log for a live monitor panel that could
        not be drawn — once per panel and problem, however many publishes it
        stays that way for. The page shows the same problem in the panel's
        place, so the experimenter watching it and the log read later agree."""
        if (title, problem) in self._invalid_panels_reported:
            return
        self._invalid_panels_reported.add((title, problem))
        log.error(
            "live monitor panel %r is not drawn: %s. The session goes on; the panel shows "
            "this message in its place until its payload is valid.",
            title,
            problem,
        )

    def _note_stream_switches(self) -> None:
        """Say in session.log how the live monitor's streams stand: once as
        the session starts, then whenever the operator has switched one since
        (checked as each trial starts and at each publish, so a line says when
        the session noticed, not the instant of the click). The switches are
        the page's, not the experiment's, and change nothing that is recorded;
        the log is where a slow session can later be matched to them."""
        streams = getattr(self._live_monitor, "streams", None)
        if streams is None:
            return
        now = streams()
        before = self._stream_switches
        self._stream_switches = now
        if before is None:
            log.info(
                "live monitor streams: %s",
                ", ".join(f"{STREAM_LABELS[n]} {'on' if on else 'off'}" for n, on in now.items()),
            )
            return
        for name, on in now.items():
            if before.get(name) != on:
                log.info(
                    "live monitor: %s switched %s from the page",
                    STREAM_LABELS[name],
                    "on" if on else "off",
                )

    def _poll_tracker_settings(self) -> list[tuple[str, object]]:
        """The tracker settings the page sent, for the monitor to apply."""
        return self._live_monitor.poll_settings() if self._live_monitor is not None else []

    def _poll_camera_requests(self) -> list[CameraRequest]:
        """The page's named camera-setup requests, for the monitor to judge
        and execute. A controller from before they existed has none."""
        poll = getattr(self._live_monitor, "poll_camera_requests", None)
        return list(poll()) if poll is not None else []

    def _send_camera_frame(self, frame: CameraFrame) -> None:
        """The monitor's streamed camera frames, onto the live monitor's camera channel."""
        if self._live_monitor is not None:
            # The eye markers go with the frame they were read with.
            # The grey levels too, from a tracker that measures them.
            grey = grey_record(frame)
            levels: dict[str, Any] = {} if grey is None else {"grey": grey}
            if frame.rgb is not None:
                levels["rgb"] = frame.rgb
            self._live_monitor.publish_camera(
                frame.pixels, frame.t, eyes=eye_markers(frame), **levels
            )

    def _frame_timing_panel(self) -> dict[str, Any]:
        """The frame-interval histogram, from the monitor's own record: the
        one panel whose data is the frame log rather than the trials."""
        monitor = self._frame_monitor
        return frame_intervals_panel(
            monitor.intervals_s(),
            monitor.expected_s,
            monitor.threshold_s,
            n_dropped=monitor.n_dropped,
        )

    # ------------------------------------------------------------------

    def _attach_file_logging(self) -> logging.FileHandler:
        # UTF-8 by name, not the platform default: on Windows that default
        # is cp1252, and every line with a dash or a degree sign in it came
        # back from the rig's own logs as mojibake.
        handler = logging.FileHandler(self._paths.log_path, encoding="utf-8")
        handler.setLevel(logging.INFO)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root = logging.getLogger()
        root.addHandler(handler)
        # The handler's level filters what IT writes; the root LOGGER's level
        # is checked first and defaults to WARNING, which would swallow every
        # info line before it reached the file. Raise it only if it is less
        # permissive than INFO — never lower an experimenter's DEBUG setting.
        if root.level == logging.NOTSET or root.level > logging.INFO:
            root.setLevel(logging.INFO)
        return handler

    def _teardown(
        self, file_handler: logging.FileHandler | None, *, snapshot_written: bool
    ) -> None:
        """Release every device and write everything the session produced.

        ``file_handler`` is None when the session failed before session.log
        was attached; every other step still runs.

        ``snapshot_written`` is False when the session failed writing its
        config snapshot, the first file a run writes. Nothing then says what
        the run directory was for and `load_run` cannot read it, so it is not
        a run: every device is still released, but nothing is written into it
        — no data files, no manifest, no saved live monitor, no database row, and
        the tracker is not handed a destination for its recording, which
        holds no trial. A curriculum hands its task back, but the subject's
        training state is not saved for a session that never started. Last of
        all the folders the builder made for it are removed again, while they
        hold nothing else (SessionPaths.discard_unused), so its run number is
        not spent and the data root is as the session found it.

        A Ctrl-C during a step abandons that step only; the rest still run,
        and the interrupt is raised when they are done. A second one abandons
        the rest of teardown (see ``step``).
        """
        # Exceptions a step raised; the first is re-raised once every step
        # has run. Kept apart from interrupts, which are not a step's error.
        errors: list[Exception] = []
        # The KeyboardInterrupt (or other BaseException) that abandoned a
        # step. At most one: a second one abandons teardown on the spot.
        interrupts: list[BaseException] = []
        # Every step that did not finish, named with what stopped it, for the
        # session log's corrected verdict and the live monitor's final notice.
        failed_steps: list[str] = []

        def step(name: str, fn: Callable[[], object]) -> None:
            try:
                fn()
            except Exception as e:  # logged loudly + collected, never swallowed
                log.exception("teardown step %r failed", name)
                errors.append(e)
                failed_steps.append(f"{name} ({type(e).__name__}: {e})")
            except BaseException as e:
                # A Ctrl-C, most likely, landing in a slow step (an EDF
                # transfer, the live monitor child's 2 s join). Left uncaught, it
                # used to abort every step after this one: session.log left
                # unclosed, no manifest, no database row, the window open. So
                # the first one abandons only this step, and is raised once
                # the rest have run.
                if interrupts:
                    # A second one is somebody who means it: a teardown hung
                    # on a device must still be escapable from the keyboard.
                    log.error(
                        "teardown step %r interrupted again: abandoning the rest of teardown "
                        "(this step and every one after it did not run)",
                        name,
                    )
                    raise
                log.error(
                    "teardown step %r interrupted (%s): that step is abandoned and the "
                    "remaining steps still run; interrupt again to abandon them too",
                    name,
                    type(e).__name__,
                )
                interrupts.append(e)
                failed_steps.append(f"{name} (interrupted)")

        def record_step(name: str, fn: Callable[[], object]) -> None:
            # A step that records the session — into its run directory, the
            # subject's training state or the database mirror. Only for a
            # session whose snapshot was written; see the docstring.
            if snapshot_written:
                step(name, fn)

        # First, before any other step can fail: the log's own account of how
        # the session ended is worth more than a step's failure message, and
        # a log that simply stops is what this line exists to prevent. A step
        # like every other, so if even this line cannot be written, the data
        # below still is. It says how the SESSION ended. A step that fails
        # after it makes the run "failed", and a second "session end:" line
        # says so before the log closes (below).
        logged_status = self._terminal_status(teardown_failed=False)
        step("log.session_end", self._log_session_end)
        if not snapshot_written:
            # Said once, so an experimenter who looks for the folder knows why
            # it is not there (or, holding something this session did not
            # make, why it was left: discard_unused says so).
            log.warning(
                "the config snapshot was never written, so %s is not a run: the devices are "
                "released, nothing is written into it, and the folders made for it are removed",
                self._paths.run_dir,
            )

        # Before the recorder writes: a trial cut short by a quit or a fault
        # left the loop before its between-trials settle, and its drops'
        # completions belong in events.csv like any other.
        if self._last_ctx is not None:
            last_ctx = self._last_ctx
            step("reward.settle", lambda: self._engine.settle_rewards(last_ctx))
        for name, settle in self._before_write:
            step(name, settle)
        # The journal first, so it holds everything the tables below do even
        # if writing one of them fails.
        record_step("journal.commit", self._commit_journal)
        record_step("recorder.write", self._recorder.write)
        # What reached the valve, in session.json (reward.delivered): written
        # from the same events the live monitor's juice panel draws.
        if self._reward is not None:
            record_step(
                "reward.summary",
                lambda: record_reward_delivered(
                    self._paths.session_json_path,
                    juice_totals(self._recorder.events, self._juice_ul),
                ),
            )
        # Its own step, and early: a subject's place in its curriculum is
        # weeks of work, and must be written even if something later in
        # teardown fails.
        if self._training is not None:
            training = self._training
            record_step("training.save", training.save)
            # A Task instance can outlive this session. The supervisor mutated
            # it stage by stage, so handing it back untouched is what stops a
            # second session from treating this one's last stage as its base.
            step("training.restore_base", training.restore_base)
        record_step("paradigm.summary", self._write_paradigm_summary)
        record_step("data_quality.summary", self._write_data_quality_summary)
        record_step("frames.save", lambda: self._frame_monitor.save(self._paths.frames_path))
        # Closed once the three tables are written, and kept beside them.
        if self._journal is not None:
            step("journal.close", self._journal.close)
        # The live analysis finishes BEFORE the final live monitor publish (so
        # the saved live monitor shows the flushed, final maps), before the
        # spike source closes (finishing drains it one last time), and
        # before the manifest is written (so what it saves is hashed).
        if self._live is not None:
            live = self._live
            record_step("live.finish", lambda: live.finish(self._paths.run_dir))
        final_state: dict[str, Any] = {}
        if self._live_monitor is not None:
            terminal = self._terminal_status(teardown_failed=bool(failed_steps))
            unfinished = self._unfinished_trial(terminal, sys.exc_info()[1])

            def publish_final() -> None:
                # The Trial view still holds the picture of a trial that was
                # starting or running when the session failed: sent again
                # marked as not completed, so it is not read as running.
                publish_trial = getattr(self._live_monitor, "publish_trial", None)
                if unfinished is not None and publish_trial is not None:
                    publish_trial(unfinished)
                # Complete state, not the capped one: what lands in figures/
                # is the record of the session, and it is written once.
                final_state.update(
                    self._publish_live_monitor(terminal, f"Session {terminal}.", full=True)
                )

            # A step, not a bare call: building the final state asks the live
            # analysis and the eye tracker for their panels, and a device that
            # died mid-session can fail right here. Unguarded, that failure
            # skipped every step below it — the tracker's recording, the
            # manifest, closing the window. Built here, while every device is
            # still held; saved once they are released (below).
            record_step("live_monitor.publish", publish_final)
        # Devices release BEFORE the manifest is written: the tracker's
        # recording is retrieved into this run's directory during shutdown,
        # and a manifest written first would not cover the very file the
        # session exists to produce. The display closes with them, before
        # anything records the verdict: a window that fails to close fails
        # the run, and the saved live monitor, session.log and the database
        # must say so.
        tracker, sync, reward = self._tracker, self._sync, self._reward
        if self._spikes is not None:
            step("spikes.close", self._spikes.close)
        for name, release in self._before_release:
            step(name, release)
        if tracker is not None:
            # This run's directory and base name, carrying the EyeLink's
            # historical .edf suffix. Only the directory and the stem are a
            # promise: a backend whose native recording is not an EDF replaces
            # the suffix and may write more than one file (the viewpixx
            # backend writes samples and their clock alignment separately).
            # None when the snapshot was never written: released all the same,
            # with nothing delivered into a directory that is not a run.
            recording_path = (
                self._paths.run_dir / f"{self._paths.base}.edf" if snapshot_written else None
            )
            # The device's settings read once more while it is still held.
            if snapshot_written:
                self._record_tracker_settings_at_end()
            step("tracker.shutdown", lambda: tracker.shutdown(recording_path))
        if sync is not None:
            step("sync.close", sync.close)
        if reward is not None:
            step("reward.close", reward.close)
        step("display.close", self._display.close)
        if self._live_monitor is not None:
            live_monitor = self._live_monitor
            # Saved after the devices are released, not when the state was
            # built: a tracker that fails only at teardown (an EyeLink whose
            # link died after the last trial, and its EDF with it) fails the
            # run, and a live monitor saved before that shutdown said "complete"
            # for a run the database records as failed. Saved only when the
            # final state was built. When it was not, that failure is already
            # logged and collected, and an earlier, capped state saved in its
            # place would pose as the session's record.
            if final_state:
                record_step(
                    "live_monitor.save",
                    lambda: self._save_final_live_monitor(live_monitor, final_state, failed_steps),
                )
            step("live_monitor.stop", live_monitor.stop)
        # The session log's last word on the run, before it closes. The
        # "session end:" line at the top of teardown said how the session
        # ended; if a step has failed since, the run is "failed" in the
        # database and the saved live monitor, and the log must not be the one
        # record still saying "complete". A second line rather than a later
        # first one: the first is written before anything can fail, which is
        # its point. The steps after this one (closing the log, the manifest,
        # the database) cannot report into a log that is closed; their
        # failures reach the terminal, the database's status and the raise.
        if self._terminal_status(teardown_failed=bool(failed_steps)) != logged_status:
            log.error(
                "session end: FAILED in teardown — the session ended %s, then %d teardown "
                "step(s) did not finish: %s",
                logged_status,
                len(failed_steps),
                "; ".join(failed_steps),
            )
        # Close the log file before the manifest hashes it, so session.log's
        # recorded hash covers its complete contents. None when the session
        # failed before the log was attached: there is nothing to close.
        if file_handler is not None:
            handler = file_handler
            step("log.close", lambda: self._detach_file_logging(handler))
        # session.json stops saying "running": how the run ended, why, and
        # when. Before the manifest, which hashes the card.
        if self._journal is not None:
            record_step("session.status", self._record_terminal_status(bool(failed_steps)))
        record_step(
            "manifest.write",
            lambda: write_manifest(
                self._paths.run_dir,
                self._paths.manifest_path,
                experiment_version=self._identity.experiment.version,
            ),
        )
        if self._database is not None:
            database = self._database
            status = self._terminal_status(teardown_failed=bool(failed_steps))
            record_step(
                "database.write",
                lambda: database.write_run(
                    self._cfg,
                    self._paths,
                    trials=self._recorder.trials,
                    events=self._recorder.events,
                    frames=self._frame_monitor.records,
                    frame_inputs=self._frame_inputs.records,
                    status=status,
                    experiment_version=self._identity.experiment.version,
                ),
            )
        if not snapshot_written:
            # Last, once nothing can write into it: a session refused before
            # its snapshot (the registry changed since the build, a snapshot
            # that cannot be written) never became a run, so the folders the
            # builder made for it are removed again, as a refused build's
            # are — only while they hold nothing it did not make
            # (SessionPaths.discard_unused). Its run number is not spent.
            step("run_folder.discard", self._paths.discard_unused)

        # Nothing is raised here while the session's own exception is
        # propagating: a teardown failure must never mask the exception that
        # actually ended the session — nor an interrupt, since that exception
        # ends the program all the same. Otherwise an interrupt comes first,
        # because somebody asked for the program to stop; then the first
        # teardown error.
        if sys.exc_info()[0] is None:
            if interrupts:
                raise interrupts[0]
            if errors:
                raise errors[0]

    def _save_final_live_monitor(
        self, live_monitor: LiveMonitorController, state: dict[str, Any], failed_steps: list[str]
    ) -> None:
        """Save the final live monitor state as the run finally ended.

        ``state`` was built before the devices were released, with the status
        known then. When a step has failed since, the run is "failed": the
        state is corrected and published again first, so the browser, the
        saved copy, session.log and the database all say the same thing.
        """
        status = self._terminal_status(teardown_failed=bool(failed_steps))
        if status != state.get("status"):
            self._live_monitor_revision += 1
            message = f"Session {status} — teardown step(s) did not finish: " + "; ".join(
                failed_steps
            )
            state.update(revision=self._live_monitor_revision, status=status, message=message)
            self._live_monitor_message = message
            live_monitor.publish(state)
        live_monitor.save(self._paths.figures_dir, state)
        self._save_figures(state)

    def _save_figures(self, state: dict[str, Any]) -> None:
        """Draw the run's publication figures beside its saved live monitor.

        The figures are a rendering of the state just saved, which
        ``alhazen figures --run`` can draw again at any time, so a failure to
        draw them is logged and never fails the run or stops the teardown.
        """
        try:
            from alhazen.plotting.figures import section_figures

            section_figures(state, self._paths.figures_dir)
        except Exception:
            log.warning("could not draw the run's figures", exc_info=True)

    def _unfinished_trial(self, terminal: str, exc: BaseException | None) -> dict[str, Any] | None:
        """The Trial view's picture of a trial the session failed in, marked
        ``failed``: how many trials were completed and, when an exception
        ended the session, what it said. None unless the run failed with a
        trial's picture up that has no recorded row."""
        view = self._trial_view
        if terminal != "failed" or view is None:
            return None
        trials = self._recorder.trials
        index = view.get("trial_index")
        if any(row.get("trial_index") == index for row in trials):
            return None
        reason = f"{type(exc).__name__}: {exc}" if exc is not None else None
        return {**view, "failed": {"completed": len(trials), "reason": reason}}

    def _terminal_status(self, *, teardown_failed: bool) -> str:
        """How this session ended, in one word, for the mirror, the saved
        live monitor and session.log's closing line. "cancelled" is its own
        answer: a run abandoned before the first trial is not a run that
        completed with no data, and so is "stopped": a run an operator quit
        (``_stop_reason`` says where) or interrupted (the dashboard's Stop
        run, Ctrl+C: ``_interrupt_reason``) did not reach its scheduler's
        finish, and did not crash either. Any other exception fails the run.
        ``teardown_failed`` is whether a teardown step has failed or been
        interrupted so far; either fails the run, a stopped one included:
        what it was writing may not be whole."""
        exc = sys.exc_info()[1]
        if teardown_failed:
            return "failed"
        if isinstance(exc, KeyboardInterrupt):
            return "stopped"
        if exc is not None:
            return "failed"
        if self._cancelled:
            return "cancelled"
        return "stopped" if self._stop_reason is not None else "complete"

    def _interrupt_reason(self) -> str | None:
        """Why the session is ending, when it is ending on an interrupt: who
        sent it (the launcher says, ``STOPPED_BY_ENV``; a Ctrl+C otherwise)
        and where the session was. None when no interrupt is propagating."""
        if not isinstance(sys.exc_info()[1], KeyboardInterrupt):
            return None
        who = os.environ.get(STOPPED_BY_ENV)
        how = f"stopped from {who}" if who else "interrupted from the keyboard (Ctrl+C)"
        where = (
            f"during or after trial {self._trial_index}"
            if self._trial_index
            else "before the first trial"
        )
        return f"{how} {where}"

    def _start_journal(self) -> None:
        """Open the run's journal and mark session.json "running"."""
        journal = RunJournal(
            self._paths.journal_path,
            {
                # What a recovery needs to total the fluid as teardown would.
                "reward": self._reward is not None,
                "ul_per_pulse": {str(k): v for k, v in sorted(self._juice_ul.items())},
            },
        )
        self._journal = journal
        self._recorder.attach_journal(journal)
        record_run_status(
            self._paths.session_json_path,
            "running",
            started=utc_now(),
            journal=self._paths.journal_path.name,
            # Where the frame period came from and how steady it was
            # (display/frames.py measure_display_timing), and how the
            # inter-trial interval was timed.
            **({"display_timing": self._display_timing} if self._display_timing else {}),
            # What the window showed through: the gamma applied and the hash
            # of the file it came from (config/gamma.py apply_stored_gamma).
            **({"display": self._display_record} if self._display_record else {}),
            # The hardware by serial and firmware, where a device gives them
            # (devices/vpixx.py vpixx_records). Beside ``devices``, which says
            # which backend each device was.
            **({"hardware": self._hardware_record} if self._hardware_record else {}),
            inter_trial_interval={
                "iti_s": self._iti_s,
                "timed_from": self._iti_timed_from,
                "error_timeout_s": self._iti_error_timeout_s,
                "error_timeout_after": self._iti_error_timeout_after,
            },
        )
        # Both names, not only both files' contents, survive a power cut.
        sync_directory(self._paths.run_dir)

    def _commit_journal(self) -> None:
        """Everything recorded so far, onto the disk. Between trials only."""
        self._recorder.commit(
            self._frame_monitor.records_since(self._recorder.journalled_frames),
            gaze=self._gaze_inputs.take() if self._gaze_inputs is not None else (),
        )

    def _record_terminal_status(self, teardown_failed: bool) -> Callable[[], None]:
        # The status is read here, while the session's own exception (if any)
        # is still propagating, rather than when the step runs.
        status = self._terminal_status(teardown_failed=teardown_failed)
        exc = sys.exc_info()[1]
        interrupted = self._interrupt_reason()
        if status == "stopped" and interrupted is not None:
            reason: str | None = interrupted
        elif exc is not None:
            reason = f"{type(exc).__name__}: {exc}"
        elif status == "failed":
            reason = "a teardown step did not finish (see session.log)"
        elif status == "cancelled":
            reason = "cancelled before the first trial"
        else:
            reason = self._stop_reason
        journal_error = self._journal.error if self._journal is not None else None

        def record() -> None:
            fields: dict[str, Any] = {"ended": utc_now(), "status_reason": reason}
            if journal_error is not None:
                fields["journal_error"] = journal_error
            if self._image_sets and self._display_record:
                # The geometries of the image stimuli built from the
                # session's sets and their draw calls, known only now
                # (stimuli/imageset.py with_image_stimuli).
                fields["display"] = {
                    **self._display_record,
                    "image_sets": with_image_stimuli(
                        self._display_record["image_sets"], self._image_sets
                    ),
                }
            record_run_status(self._paths.session_json_path, status, **fields)

        return record

    def _record_tracker_settings(self) -> None:
        """Write session.json's ``eyetracker`` before trial 1: the rig's
        tracker settings, what the device reports, and each disagreement as
        a warning in the log (devices/eyetracker/settings.py).

        Bookkeeping: whatever goes wrong here is logged and the session
        goes on. No tracker, or a caller's own monitor without the record,
        writes nothing.
        """
        self._tracker_settings: dict[str, Any] | None = None
        build = getattr(self._eyetracker, "settings_record", None)
        if build is None:
            return
        try:
            record = build(self._subject_kind, utc_now())
            for warning in record["warnings"]:
                log.warning("eye tracker settings: %s", warning)
            reported = record["reported"]
            log.info(
                "eye tracker settings: %d reported by the device, %d it does not report "
                "(session.json, eyetracker)",
                len(reported["values"]),
                len(reported["not_reported"]),
            )
            record_tracker_settings(self._paths.session_json_path, record)
            self._tracker_settings = record
        except Exception:  # noqa: BLE001 - a record, never a reason to stop
            log.warning(
                "the eye tracker's settings could not be recorded in session.json; the "
                "session goes on",
                exc_info=True,
            )

    def _record_tracker_settings_at_end(self) -> None:
        """Add the device's settings as read at teardown, and what changed
        since trial 1, to session.json's ``eyetracker``. Never raises."""
        start = getattr(self, "_tracker_settings", None)
        build = getattr(self._eyetracker, "settings_end_record", None)
        if start is None or build is None:
            return
        try:
            end = build(start, utc_now())
            for name, change in end["changed"].items():
                log.info(
                    "eye tracker setting %s was %r before trial 1 and is %r at teardown",
                    name,
                    change["before_trial_1"],
                    change["teardown"],
                )
            record_tracker_settings(
                self._paths.session_json_path, {**start, "reported_at_end": end}
            )
        except Exception:  # noqa: BLE001 - a record, never a reason to fail the run
            log.warning(
                "the eye tracker's settings at teardown could not be recorded in session.json",
                exc_info=True,
            )

    def _write_data_quality_summary(self) -> None:
        """Write the session's eye-tracking data-quality summary, if it ran
        a validation: every validation's accuracy (nominal and physical
        degrees), precision and data loss per target. No tracker, or no
        validation, writes no file."""
        monitor = self._eyetracker
        # getattr: a caller's own monitor (a test's, an experiment package's)
        # written before this record existed keeps none.
        if monitor is None or not getattr(monitor, "validations", None):
            return
        self._paths.data_quality_path.write_text(
            json.dumps(monitor.data_quality_summary(), indent=2) + "\n", encoding="utf-8"
        )

    def _write_paradigm_summary(self) -> None:
        """Write the scheduler's end-of-session state, if it has one — an
        adaptive fit or the per-cell counts that say whether the session
        ended balanced. A scheduler with nothing to say writes no file, and
        an absent file means exactly that."""
        summary = self._source.summary()
        if summary is None:
            return
        summary.to_csv(self._paths.paradigm_path, index=False)

    @staticmethod
    def _detach_file_logging(handler: logging.FileHandler) -> None:
        logging.getLogger().removeHandler(handler)
        handler.close()
