"""build_session: the one place a runnable session is wired together.

Everything an experiment supplies is explicit here — its params model, its
event schema, its trial builder, its scheduler factory — and everything
alhazen owns (display selection, refresh measurement, seed streams, paths,
recorder, devices, engine) is assembled around it. This is also the only
place a display backend or a device backend is selected by its config name.

Devices reach the engine only as narrow hooks derived here: gaze becomes an
input provider, "is it still recording" becomes a health check, the reward
dispenser becomes the manual-reward callback (and, for a task that asks for
reward mid-trial, the engine's reward-request sink), and tracker messages and sync
pulses become bus subscribers. That is what keeps every layer below this one
free of hardware.
"""

from __future__ import annotations

import dataclasses
import functools
import inspect
import logging
import math
import time
from collections.abc import Callable, Collection, Sequence
from contextlib import ExitStack
from pathlib import Path
from typing import Any, cast

import numpy as np
from pydantic import BaseModel

from alhazen.config.command_keys import compile_keymap
from alhazen.config.experiment import Experiment, session_experiment
from alhazen.config.gamma import apply_stored_gamma
from alhazen.config.loader import build_session_config, load_rig
from alhazen.config.models import (
    DEFAULT_MAX_CONSECUTIVE_DROPOUTS,
    Duration,
    ErrorTimeout,
    EyeTrackerConfig,
    RewardPulses,
    RigConfig,
    SessionInfo,
    ir_refusal,
    resolve_refresh,
)
from alhazen.config.reward_calibration import (
    SPACING_NOT_RECORDED,
    load_reward_calibration,
    spacing_match,
    ul_per_pulse_on,
)
from alhazen.config.site import Site
from alhazen.core.clock import Clock, MonotonicClock
from alhazen.core.commands import (
    Command,
    CommandSource,
    KeyboardCommands,
    MergedCommands,
    NullCommands,
)
from alhazen.core.engine import FlipMarker, TrialEngine
from alhazen.core.events import RESERVED_EVENTS, EventBus, EventSchema
from alhazen.core.rng import named_stream, resolve_seed, spawn_streams
from alhazen.core.trial import (
    FAULT_REWARD_LINE,
    FAULT_TRACKER_STOPPED,
    HealthFault,
    InputFrame,
)
from alhazen.data import naming
from alhazen.data.exposure import (
    ExposureLedger,
    ExposureView,
    exposure_refusal,
    record_run_exposure,
)
from alhazen.data.participants import check_participant
from alhazen.data.paths import SessionPaths, rehearsal_root
from alhazen.data.presentations import ItemSet, PresentationTable, flagged_path
from alhazen.devices.analog_events import (
    AnalogEventSubscriber,
    make_analog_events,
    share_analog_output,
)
from alhazen.devices.eyetracker import EyeTracker, TrackerMessageSubscriber, make_tracker
from alhazen.devices.eyetracker.messages import MessageMap
from alhazen.devices.eyetracker.procedures import GazeCorrection
from alhazen.devices.eyetracker.protocol import CalibrationResult
from alhazen.devices.eyetracker.settings import species_disagreement
from alhazen.devices.recording import make_recording
from alhazen.devices.response import (
    ResponseDevice,
    SubjectKeyboard,
    TimestampedKeyboard,
    make_response,
)
from alhazen.devices.reward import (
    QueuedReward,
    RewardDispenser,
    RewardFaultLatch,
    make_reward,
    trace_payload,
)
from alhazen.devices.spikes import SpikeSource, make_spikes
from alhazen.devices.stand_ins import (
    device_identities,
    devices_record,
    simulated_record,
    stand_in_refusal,
)
from alhazen.devices.sync import (
    LineSync,
    LineSyncSubscriber,
    SyncOutput,
    make_sync,
    make_sync_subscriber,
)
from alhazen.devices.visual_trigger import VisualTrigger, WordOutput
from alhazen.devices.vpixx import panel_video_unknown, vpixx_records
from alhazen.display.backend import DisplayBackend
from alhazen.display.background import WINDOW_BACKGROUND, validate_background_color
from alhazen.display.bit_depth import (
    OutputPrecision,
    declared_contrast_records,
    not_requested_record,
)
from alhazen.display.frames import FrameMonitor, measure_display_timing
from alhazen.display.psychopy_backend import PsychoPyDisplay
from alhazen.display.record import describe_display
from alhazen.display.record import refusals as display_refusals
from alhazen.display.screen import Screen
from alhazen.display.simulated import SimulatedDisplay
from alhazen.errors import ConfigError
from alhazen.live_monitor.gaze import GazeFeed
from alhazen.live_monitor.runtime import LiveMonitorController, start_live_streams
from alhazen.live_monitor.spec import LiveMonitorSpec
from alhazen.paradigms.base import TrialSource
from alhazen.paradigms.config import validate_after_break_paths
from alhazen.session.database import ExperimentDatabase, FrameInputBuffer
from alhazen.session.eyetracker import EyeTrackerMonitor
from alhazen.session.feedback import FeedbackSounder
from alhazen.session.high_bit_depth import enter_high_bit_depth, require_real_window
from alhazen.session.identity import (
    Experimenter,
    RunIdentity,
    SubjectDemographics,
    complete_rig,
    merged_rig,
    record_item_codes,
    record_recording,
    record_spikes,
    record_visual_trigger,
    recorded_command,
    source_file,
)
from alhazen.session.operator_commands import OperatorCommands
from alhazen.session.pause import (
    QUIT_CONFIRM_COLOR,
    PauseMenu,
    QuitConfirmation,
    command_key_help,
    command_labels,
    instructions_start_key,
    run_pause_menu,
)
from alhazen.session.recorder import DataRecorder, GazeInputLog
from alhazen.session.runner import SessionRunner
from alhazen.session.startup_calibration import TITLE_COLOR as STARTUP_TITLE_COLOR
from alhazen.session.startup_calibration import (
    CalibrationLedger,
    StartupCalibration,
    asks_for_calibration,
    ledger_entry,
)
from alhazen.stimuli.imageset import image_sets_record, session_item_set
from alhazen.stimuli.photodiode import make_photodiode
from alhazen.task.live import LiveAnalysis, LiveWiring
from alhazen.task.plan import BuildTrial
from alhazen.task.reward_policy import RewardPolicy
from alhazen.task.site import require_site
from alhazen.task.subject_kind import SubjectKind, opens_reward_line, subject_kind_of
from alhazen.task.task import Task, task_instructions
from alhazen.training.stages import Curriculum
from alhazen.training.state import TrainingState
from alhazen.training.supervisor import TrainingSupervisor

log = logging.getLogger(__name__)

MakeSource = Callable[[BaseModel, np.random.Generator], TrialSource]


def make_input_provider(
    screen: Screen,
    tracker: EyeTracker | None = None,
    response: ResponseDevice | None = None,
    correction: GazeCorrection | None = None,
) -> Callable[[], InputFrame] | None:
    """The engine's per-frame input snapshot: where the subject is looking and
    what their hands did, assembled in one place.

    This closure is the ONE place gaze changes coordinate frame: trackers
    report screen px with y growing down, phases read centered px with y
    growing up. A second conversion site anywhere else is how a task ends up
    silently mirrored about the horizontal midline.

    ``correction`` is the session's drift correction (session/eyetracker.py),
    applied after the conversion, in the centered px it was measured in. It
    is consulted on every frame rather than copied, so a correction applied
    at a pause takes effect on the next trial's first frame.

    ``None`` gaze passes straight through as ``None``: an unverifiable
    position stays unverifiable (the blink rule), never a guess. The sample's
    time rides along as ``InputFrame.gaze_t``, unconverted. Returns None
    when the rig has no input devices at all, so the engine keeps its own
    empty-frame default.
    """
    if tracker is None and response is None:
        return None

    def provide() -> InputFrame:
        gaze = None
        gaze_t = None
        gaze_time_base = None
        gaze_read_t = None
        if tracker is not None:
            sample = tracker.get_gaze()
            if sample is not None:
                gaze = screen.screen_to_centered(sample.gx, sample.gy)
                if correction is not None:
                    gaze = correction.apply(gaze)
                # The sample's own time, passed through untouched: it is
                # already on the session clock (GazeSample's contract), and it
                # is the only way a phase can tell a new sample from the
                # previous one repeated. Set only beside a position, so a
                # blink carries no time either.
                gaze_t = sample.t
                # getattr: an experiment package's own tracker may return a
                # sample type of its own without them.
                gaze_time_base = getattr(sample, "time_base", None)
                gaze_read_t = getattr(sample, "t_read", None)
        hands = response.poll() if response is not None else None
        return InputFrame(
            gaze=gaze,
            keys=hands.keys if hands is not None else (),
            wheel=hands.wheel if hands is not None else 0.0,
            gaze_t=gaze_t,
            # getattr: a response device written before presses existed
            # returns a sample of its own without them.
            presses=tuple(getattr(hands, "presses", ())) if hands is not None else (),
            gaze_time_base=gaze_time_base,
            gaze_read_t=gaze_read_t,
        )

    return provide


# The engine's per-frame input hook: (trial_index, frame_index, flip time, inputs).
FrameInputHook = Callable[[int, int, float, InputFrame], None]


def session_presentation_items(task: Any) -> ItemSet | None:
    """The item set of a session whose task declares presentation events.

    One identity for a session's items: a task that declares image sets
    (``Task.image_sets``) gets its item set from them, so the codes of the
    presentation table are the codes ``display.image_sets`` records and the
    image events carry (``stimuli.imageset.session_item_codes``, which
    refuses an id two sets share). A task may also declare ``item_set``
    itself; with image sets it must then list the same ids, because the
    codes are positions among the sorted ids.
    """
    declared: ItemSet | None = task.item_set()
    declare_sets = getattr(task, "image_sets", None)
    image_sets = list(declare_sets()) if callable(declare_sets) else []
    if not image_sets:
        return declared
    from_sets = session_item_set(image_sets)
    if declared is None:
        return from_sets
    # The image sets are what was verified: their ids, their files'
    # checksums and their names are the session's, and the ledger files
    # the items under them. An item_set beside them may only agree.
    if declared.codes != from_sets.codes:
        differ = sorted(set(declared.codes) ^ set(from_sets.codes))
        raise ConfigError(
            f"task {task.name!r} declares an item set and image sets with different item ids "
            f"({differ[:5]}): a session has one item-to-code mapping, so they list the same "
            "items (or leave item_set undeclared and it is taken from the image sets)"
        )
    wrong = sorted(
        item
        for item, checksum in declared.checksums.items()
        if checksum != from_sets.checksums[item]
    )
    if wrong:
        raise ConfigError(
            f"task {task.name!r}: item_set gives {wrong[:5]} another checksum than the "
            "manifest of the image set it declares; the manifest's is the file's"
        )
    moved = sorted(
        item for item in from_sets.items if declared.set_of(item) != from_sets.set_of(item)
    )
    if moved:
        raise ConfigError(
            f"task {task.name!r}: item_set puts {moved[:5]} in set "
            f"{declared.set_of(moved[0])!r}, and the image set that holds "
            f"{'it' if len(moved) == 1 else 'them'} is {from_sets.set_of(moved[0])!r}; the "
            "exposure ledger counts an item under its image set's name"
        )
    return from_sets


def _presentation_steps(
    paths: SessionPaths, recorder: DataRecorder, *, write_ledger: bool
) -> tuple[tuple[str, Callable[[], None]], ...]:
    """The teardown steps of a session whose task declares presentation
    events, run after the tables are written: the item codes the events
    carried into session.json, then — for real data only — the run's
    presentation table into the subject's exposure ledger."""

    def codes() -> None:
        written = recorder.presentations_written_to
        record_item_codes(
            paths.session_json_path,
            recorder.presentation_codes,
            faults=recorder.presentation_faults,
            table=written.name if written is not None and written.exists() else None,
        )

    def ledger() -> None:
        # A session that never became a run has nothing to record.
        if not paths.session_json_path.exists():
            return
        faults = recorder.presentation_faults
        if faults:
            # A table that contradicts the session's item identity is not
            # counted: which image a row was is exactly what is in doubt.
            log.error(
                "exposure ledger: NOT recorded. The presentation table has %d fault(s), the "
                "first: %s. It was written as %s; see docs/data.md (a flagged run)",
                len(faults),
                faults[0],
                flagged_path(paths.presentations_path).name,
            )
            return
        if not paths.presentations_path.exists():
            return
        done = record_run_exposure(paths.run_dir)
        log.info(
            "exposure ledger: %s %s (%d presentations)",
            done.session_id,
            "recorded" if done.recorded else "was already recorded",
            done.n_presentations,
        )

    steps: list[tuple[str, Callable[[], None]]] = [("presentations.codes", codes)]
    if write_ledger:
        steps.append(("exposure.record", ledger))
    return tuple(steps)


def _also_feeding(note: FrameInputHook, feed: GazeFeed | GazeInputLog) -> FrameInputHook:
    """``note`` first — the record of the frame — then ``feed``: the journal's
    gaze inputs, the Trial view's gaze."""

    def on_frame_input(trial_index: int, frame: int, t: float, inputs: InputFrame) -> None:
        note(trial_index, frame, t, inputs)
        feed.note(trial_index, frame, t, inputs)

    return on_frame_input


def make_gaze_input_provider(tracker: EyeTracker, screen: Screen) -> Callable[[], InputFrame]:
    """Gaze only — the shape a test that has a tracker and nothing else wants."""
    provider = make_input_provider(screen, tracker=tracker)
    assert provider is not None
    return provider


def make_tracker_health_check(tracker: EyeTracker) -> Callable[[], HealthFault | None]:
    """Abort a trial the moment the tracker's recording dies.

    A trial that runs on while its tracker has dropped out produces a record
    that looks like a normal trial but has no eye data behind it — worse than
    an abort, because nothing in the data says so. The reason,
    ``FAULT_TRACKER_STOPPED``, lands in the trial record as ``abort_reason``
    and as the row's ``fault``: a tracker that stops is a system fault, not
    the subject's (core/trial.py). What the tracker said about it lands as
    ``fault_detail``. During the trial's closing phase, after the
    measurement, the engine flags it without aborting.

    Two questions, asked every frame, in this order:

    1. ``is_recording()`` — is a recording segment open at all? A flag the
       backend keeps between ``start_trial`` and ``stop_trial``; no device
       call. On its own it cannot see a recording that died mid-trial, which
       is why there is a second question.
    2. ``recording_fault()`` — is the open recording still delivering? An
       optional capability (devices/eyetracker/protocol.py) of the backends
       with a real stream: the EyeLink and the TRACKPixx3 watch their newest
       sample's age, and ask their device *why* only once it has gone stale,
       so a healthy frame costs no round trip to the device. A tracker
       without it (the stand-ins, an experiment's own fake) is judged by the
       first question alone, as before.
    """
    probe = getattr(tracker, "recording_fault", None)

    def check() -> HealthFault | None:
        if not tracker.is_recording():
            return HealthFault(
                FAULT_TRACKER_STOPPED,
                "the tracker reports no recording open (is_recording() is False)",
            )
        detail = probe() if probe is not None else None
        return None if detail is None else HealthFault(FAULT_TRACKER_STOPPED, detail)

    return check


def reward_line_open(task_params: object, rig_cfg: RigConfig) -> bool:
    """May this session open, or use, a reward dispenser?

    Not for a declared human (task/subject_kind.py). And not when the task
    declares no subject_kind and the rig's tracker is explicitly set to
    ``species: human``: the tracker's setting is then the only statement of
    who is in the chair, and it says a human. A tracker with no species, or
    no tracker, decides nothing, and a declared kind is never overridden.
    """
    tracker = rig_cfg.devices.eyetracker
    return opens_reward_line(task_params, tracker.species if tracker is not None else None)


def reward_in_pulses(
    policy: RewardPolicy,
    rig: RigConfig | str | Path,
    rig_cfg: RigConfig,
    rig_source: str | None,
    task_name: str,
) -> RewardPolicy:
    """``policy`` with its µL entries turned into pulse counts from the rig's
    reward calibration, the file beside the rig config. Refused, with the
    entry named, when a width was never measured on this rig's reward line
    at its voltage, or when the rig came as settings with no file to find a
    calibration beside: a volume nobody measured is never assumed."""
    hardware = rig_cfg.devices.reward
    rig_path = rig if not isinstance(rig, RigConfig) else rig_source
    calibration = load_reward_calibration(rig_path) if rig_path else None

    def measured(width: int) -> float | None:
        if hardware is None:
            return None
        entry = ul_per_pulse_on(calibration, pulse_ms=width, hardware=hardware)
        return None if entry is None else float(entry["ul_per_pulse"])

    # A volume is of a width at a spacing, and of the train that was
    # weighed. Checked against the count the volume comes to: an entry
    # measured at another spacing, separated pulses for a zero-gap
    # (continuous) train, or a continuous opening of another length is
    # refused by name here; a width never measured is refused below.
    entries = {**policy.by_outcome, "on_fault": policy.on_fault}
    entries["on_calibration_target"] = policy.on_calibration_target
    entries["on_validation_target"] = policy.on_validation_target
    for name, pulses in entries.items():
        if pulses is None or pulses.volume_ul is None or hardware is None:
            continue
        entry = ul_per_pulse_on(calibration, pulse_ms=pulses.pulse_ms, hardware=hardware)
        if entry is None or not float(entry.get("ul_per_pulse") or 0.0) > 0:
            continue
        count = max(1, round(pulses.volume_ul / float(entry["ul_per_pulse"])))
        why, spacing = spacing_match(entry, pulses.inter_pulse_ms, count)
        if why is not None:
            raise ConfigError(
                f"task {task_name!r}: reward {name} asks for {pulses.volume_ul:g} µL "
                f"({count} x {pulses.pulse_ms} ms), but {why}. Measure it as it is delivered "
                f"(Measure rig, Reward, Juice per pulse), set the reward to what was "
                f"measured, or give n_pulses instead of volume_ul"
            )
        if spacing == SPACING_NOT_RECORDED:
            log.warning(
                "task %r: reward %s (%g µL) uses the %d ms calibration, which does not "
                "record how its pulses were spaced. It is accepted as a separated-pulse "
                "measurement, not as one made at this reward's %d ms spacing: measure it "
                "again to record the spacing.",
                task_name,
                name,
                pulses.volume_ul,
                pulses.pulse_ms,
                pulses.inter_pulse_ms,
            )
    try:
        return policy.in_pulses(measured)
    except ValueError as error:
        raise ConfigError(f"task {task_name!r}: {error}") from error


def make_reward_health_check(reward: RewardFaultLatch) -> Callable[[], HealthFault | None]:
    """End a trial on the first frame after the reward queue latches.

    A delivery that failed after it may have started leaves the valve line in
    a state nobody knows, and the queue refuses every further reward
    (devices/reward.py, ``QueuedReward.latched``). The session must stop for
    the operator at once rather than run on unrewarded: the reason,
    ``FAULT_REWARD_LINE``, lands on the row as ``abort_reason`` and ``fault``
    — a system fault, not the subject's — with the failure's own words as
    ``fault_detail``, and the runner then pauses until the fault is reset.
    During the closing phase the engine flags the row without aborting.
    Costs one lock per frame; no device call.
    """

    def check() -> HealthFault | None:
        fault = reward.fault
        return None if fault is None else HealthFault(FAULT_REWARD_LINE, fault)

    return check


def make_manual_reward(
    reward: RewardDispenser | None, pulses: RewardPulses
) -> Callable[[], None] | None:
    """The experimenter's manual reward: the hook behind the ``r`` key during
    a trial and R in the pause menu (keyboard or live monitor). None when the
    rig has no dispenser.

    Through a ``QueuedReward`` — every session the builder assembles — it
    overrides the queue (``QueuedReward.deliver_manual``): every drop still
    waiting is cancelled, each with its own REWARD_CANCELLED, and the manual
    reward is delivered once, as soon as the train already on the valve
    finishes. This hook delivers and waits; it is what the pause menu and
    the procedure's Reward button call, where no frame is waiting. The `r`
    key during a trial does not use it: build_session gives the engine
    ``QueuedReward.submit_manual``, which queues and returns. The end-of-trial
    pay does not come through here — the runner calls ``deliver`` — so it is
    never cancelled and takes its turn as before.

    Any other dispenser is the device itself, called on the session thread
    exactly as before.

    One closure serves the engine and the runner's pause menu, and the test
    harness reuses it, so there is one routing to get right.
    """
    if reward is None:
        return None
    queued = reward if isinstance(reward, QueuedReward) else None

    def manual_reward() -> None:
        if queued is not None:
            queued.deliver_manual(pulses)
        else:
            reward.deliver(pulses)

    # What the caller's event adds about the delivery just attempted: its
    # request id and times (empty for a bare device, which keeps neither).
    manual_reward.trace = lambda: trace_payload(reward)  # type: ignore[attr-defined]
    return manual_reward


def validate_event_names(
    names: dict[str, str] | list[str], schema: EventSchema, where: str
) -> None:
    """Check config keys that name events against the experiment's schema.

    Done at build time, and loudly: an event name that no schema declares
    never fires, so a typo in a sync map or a photodiode's event list would
    otherwise show up as a silently missing TTL pulse or an unmarked frame —
    discovered, at best, during analysis of a session that cannot be re-run.
    """
    for name in names:
        if name not in schema.all_names:
            raise ConfigError(
                f"{where} names event {name!r}, which this experiment never declares. "
                f"Declared events: {sorted(schema.all_names)}"
            )


def _release_on_abort(what: str, release: Callable[..., object], *args: object) -> None:
    """One release in a failed build's cleanup: attempted, and logged rather
    than raised when it fails.

    The build's own error is already propagating when this runs, and it is
    the one that says what went wrong. A release that raised would replace
    it: ExitStack chains the two, but the one a caller catches and the CLI
    reports would be the release's. An unguarded ``live_monitor.stop()`` did
    exactly that. ExitStack runs every later release either way; catching
    here is what keeps the build's error on top. Logged with its traceback,
    so the failed release is not lost either.
    """
    try:
        release(*args)
    except Exception:
        log.exception("could not %s while aborting the build", what)


def _iti_error_timeout(value: Any, refresh_hz: float) -> dict[str, Any]:
    """The runner's two error-timeout arguments from the params' field."""
    if value is None:
        return {}
    timeout = value if isinstance(value, ErrorTimeout) else ErrorTimeout.model_validate(value)
    return {
        "iti_error_timeout_s": timeout.duration.seconds(refresh_hz),
        "iti_error_timeout_after": timeout.after,
    }


def task_validation_points(task: Task) -> tuple[tuple[float, float], ...]:
    """The task's validation points (Task.validation_points_deg), checked:
    each one [x, y] in finite degrees. A task written before the method
    existed, or one that does not inherit Task, has none."""
    declared = getattr(task, "validation_points_deg", None)
    if declared is None:
        return ()
    points = []
    for point in declared():
        try:
            x, y = (float(value) for value in point)
        except (TypeError, ValueError) as e:
            raise ConfigError(
                f"task {task.name!r}: validation_points_deg() returned {point!r}, which is not "
                f"an [x, y] position in degrees"
            ) from e
        if not (math.isfinite(x) and math.isfinite(y)):
            raise ConfigError(
                f"task {task.name!r}: validation_points_deg() returned {point!r}, which is not "
                f"a finite position"
            )
        points.append((x, y))
    return tuple(points)


def _rehearsals(rig_cfg: RigConfig) -> str:
    """The modes that stand a simulated dispenser in, as a refusal names
    them. Not test mode on a rig with no window: nobody can sit through it
    there (alhazen.modes.window_refusal)."""
    if rig_cfg.display.backend == "simulated":
        return "--mode simulate, which stands in a simulated one"
    return "--mode simulate or --mode test, which stand in a simulated one"


def build_session(
    *,
    rig: RigConfig | str | Path,
    subject: str,
    session: int,
    run: int,
    task: Task | None = None,
    task_name: str | None = None,
    task_params: BaseModel | None = None,
    event_schema: EventSchema | None = None,
    build_trial: BuildTrial | None = None,
    make_source: MakeSource | None = None,
    seed: int | None = None,
    iti: Duration | None = None,
    iti_error_timeout: ErrorTimeout | None = None,
    iti_timed_from: str = "trial_end",
    max_consecutive_failures: int | None = None,
    autopilot: str | None = None,
    rest_resume_after_s: float | None = None,
    score: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    reward_pulses: RewardPulses | None = None,
    tracker_messages: MessageMap | None = None,
    tracker: EyeTracker | None = None,
    response: ResponseDevice | None = None,
    reward: RewardDispenser | None = None,
    sync: SyncOutput | None = None,
    spikes: SpikeSource | None = None,
    clock: Clock | None = None,
    curriculum: Curriculum | None = None,
    windowed: bool = False,
    sources: dict[str, str] | None = None,
    simulated_frame_period_s: float | None = None,
    date_yyyymmdd: str | None = None,
    instructions: str | None = None,
    auto_start: bool = False,
    live_monitor: bool | None = None,
    open_live_monitor: bool | None = None,
    experiment: Experiment | None = None,
    experiment_version: str | None = None,
    experiment_name: str | None = None,
    mode: str | None = None,
    initials: str | None = None,
    command: Sequence[str] | None = None,
    experimenter: Experimenter | None = None,
    demographics: SubjectDemographics | None = None,
    training_stage: dict[str, Any] | None = None,
    simulated: dict[str, Any] | None = None,
    rig_origin: dict[str, Any] | None = None,
    site: Site | None = None,
    substituted: Collection[str] = (),
    rehearsal: bool = False,
    gamma_beside: str | Path | None = None,
    exposure_root: str | Path | None = None,
) -> SessionRunner:
    """Wire one runnable session.

    The run's data is filed under its experiment's version,
    ``<data_root>/v<version>/sub-<ID>/ses-<NNN>/run-<NN>_task-<name>/``, and
    the version is found from the first of these that is given
    (`config.experiment.session_experiment`):

    - ``experiment`` — already found (the modes pass the one they numbered
      the run with);
    - ``experiment_version`` (and optionally ``experiment_name``) — given
      explicitly, for a session with no task class to read one from, or a
      test; recorded as "given to build_session";
    - ``task=`` — the version in the ``pyproject.toml`` of the project that
      defines the task's class (`config.experiment.find_experiment`); this
      is the normal case, and ``experiment_name`` renames what it finds.

    A session hand-wired from parts, with no ``task=`` and no version, is
    refused with a ConfigError before anything is opened or written: a
    default would file its data under a version nobody declared.

    ``mode`` is the mode that started the session (``"run"``, ``"test"``,
    ``"simulate"``), recorded in the run's session.json; None for a session
    built here directly. A mode that drives a real subject (``"run"``,
    ``"training"``) is refused, before anything is written or connected, when
    any device is a stand-in — a fake backend named in the rig, or an object
    handed in here that does not say ``is_stand_in = False`` — unless
    ``simulated`` says the launch chose to rehearse (devices/stand_ins.py,
    docs/rigs.md §5). Every session records what each device was, in
    session.json's ``devices``, and ``simulated`` is set from it.
    ``rehearsal=True`` is that same decision for code that calls this
    directly (a test harness, a script): the session is a rehearsal whatever
    ``mode`` says, so it is not refused, its data goes to the rehearsal root
    (``<data_root>-rehearsal``, modes/rehearsal.py) and not the rig's, and
    session.json's ``simulated`` lists its stand-ins. ``build_mode_session``
    does not pass it: it has moved the data root already. ``mode=None`` (a
    session built here with no mode named) drives no subject as far as this
    rule knows and is never refused; its stand-ins are recorded all the same.
    ``substituted`` names the devices whose stand-in backend the launch put
    in ``rig`` (modes/session.py, rig_for_mode), so the record says the
    launch chose it and not the rig file.

    ``experimenter`` is who ran the session, recorded in session.json and
    session.log (`session.identity.Experimenter`); None records null.

    ``demographics`` are the subject's age and sex
    (`session.identity.SubjectDemographics`), recorded in session.json and
    session.log, and in participants.tsv with a subject registered by this
    session; None records both as null.

    ``training_stage`` is the training-ladder stage this session runs
    (``alhazen.training.ladder.ResolvedStage.record``), recorded in
    session.json as ``training`` and stamped on every row as
    ``training_ladder``/``training_stage``; None for every other session.

    ``gamma_beside`` is a second rig file to look for a measured gamma beside,
    after the rig's own: for a shared rig, whose own file is inside alhazen's
    installation, the experiment's file of that name
    (`config.rigs.local_rig_file`), where `alhazen calibrate gamma` keeps it.

    ``rig_origin`` is where the rig came from when the experiment workspace
    launched the session on its machine rig (``--rig-origin``), recorded in
    session.json as ``rig.origin``; None records null.

    ``command`` is the command line the session was started with — the
    program, then the arguments exactly as its parser received them — which
    run.py and ``alhazen run`` pass down. It is recorded in session.json and
    the snapshot with the program made relative to the experiment's folder
    (session.identity.recorded_command); None, for a session built in code,
    records null.

    ``initials`` are the subject's (1 to 5 letters, recorded uppercase —
    config.models.normalize_initials), recorded in the snapshot, session.json
    and participants.tsv, never in a path. When the registry already holds
    other initials for this subject id the session is refused, before
    anything is written (data.participants.check_participant). None records
    nothing and checks nothing.

    Pass ``task=`` (a Task instance) and everything the experiment declares —
    name, params, events, trial builder, scheduler, score, reward policy, the
    subject's instructions — comes from it. The explicit parameters still work
    and still win when both are given, which is what a test overriding one
    piece of a real task needs. For ``instructions`` that includes an empty
    string: ``instructions=""`` shows no instruction screen whatever the task
    declares.

    ``tracker``/``reward``/``sync`` likewise override what the rig config
    would have built, so a simulated session can be driven by a scripted gaze
    trace through this same function rather than through a hand-wired copy of
    it — a copy is how an experiment's tests end up exercising different
    wiring from the sessions they are meant to rehearse.

    A device handed in is the session's to release from then on, like one
    the rig config built: the runner's teardown releases it when the session
    ends, and a build that fails releases it before raising.

    A build that fails — a window refused for its size, a tracker that will
    not connect, any refusal after the run folder was made — also removes the
    folders it made for the run (``SessionPaths.discard_unused``), so a
    refused session leaves the data root as it found it and spends no run
    number. The build writes no file of its own into the run folder; the
    first ones are the run's record of itself, written by the runner.

    ``clock`` is the session clock: every time the session records — events,
    the trial rows' ``t_*`` stamps, flips, gaze — is read from it (the
    one-clock invariant, CONTRIBUTING.md). None makes a ``MonotonicClock``,
    which is what a real session wants. A caller that builds its own tracker
    or subject stand-in must build it on this same clock, not a second one:
    create the clock first and hand it to both. A tracker configured by the
    session is given this clock anyway (``configure(screen, clock)``), but an
    object that only reads the clock it was constructed with would otherwise
    stamp its samples on a timebase nothing else in the run shares.

    A clock that moves only when it is told to — one with an ``advance``
    method, such as ``alhazen.testing.FakeClock`` — runs the session in
    simulated time: the simulated display advances it one frame per flip,
    and the runner's waits (the inter-trial interval, a timed rest's key
    polls) advance it instead of sleeping. Every recorded time is then
    exact and the same on every run, however loaded the machine, which is
    what a test of a whole session wants. It needs the simulated display: a
    real one's flips do not move it, and every timed phase would run forever,
    so that pairing is refused before a run directory is created.
    """
    rig_cfg = rig if isinstance(rig, RigConfig) else load_rig(rig)
    # Where the subject's exposure ledger is: the rig's own data root, as it
    # was before a rehearsal moved this session's data aside, unless the
    # caller says (the modes do, having moved the root already). Read only
    # for a task that declares presentation events.
    ledger_root = Path(exposure_root) if exposure_root is not None else Path(rig_cfg.data_root)
    if rehearsal:
        # Declared a rehearsal by the caller: filed apart from the rig's data.
        rig_cfg = rig_cfg.model_copy(update={"data_root": rehearsal_root(rig_cfg.data_root)})
    if live_monitor is not None or open_live_monitor is not None:
        live_monitor_cfg = rig_cfg.live_monitor.model_copy(
            update={
                **({"enabled": live_monitor} if live_monitor is not None else {}),
                **({"auto_open": open_live_monitor} if open_live_monitor is not None else {}),
            }
        )
        rig_cfg = rig_cfg.model_copy(update={"live_monitor": live_monitor_cfg})

    reward_policy = None
    reward_policies: tuple[RewardPolicy, ...] = ()
    live_monitor_spec = LiveMonitorSpec()
    training: TrainingSupervisor | None = None
    if task is not None:
        task_name = task_name if task_name is not None else task.name
        task_params = task_params if task_params is not None else task.params
        event_schema = event_schema if event_schema is not None else task.events
        build_trial = build_trial if build_trial is not None else task.build_trial
        make_source = make_source if make_source is not None else task.make_source
        score = score if score is not None else task.score
        reward_policy = task.reward
        live_monitor_spec = task.live_monitor or LiveMonitorSpec()
        # Reward asked for in µL becomes a pulse count here, from the rig's
        # measured µL per pulse (config/reward_calibration.py), before the
        # training supervisor reads the policy it rescales. Bound back on the
        # task, which is what the supervisor and the estimate read.
        if reward_policy is not None:
            uses_volume = reward_policy.asks_for_volume()
            if uses_volume:
                reward_policy = reward_in_pulses(
                    reward_policy, rig, rig_cfg, (sources or {}).get("rig"), task.name
                )
            # Check the same policies the supervisor can apply as the subject
            # moves through the curriculum, including an unpaid opening stage.
            reward_policies = (
                tuple(reward_policy.scaled_by(stage.reward_scale) for stage in curriculum.stages)
                if curriculum is not None
                else (reward_policy,)
            )
            if uses_volume:
                # A continuous (zero-gap) volume is the one opening that was
                # weighed. A scale that changes its pulse count makes it
                # another opening, which nobody measured: refused, never
                # delivered under the volume's name.
                base = {**reward_policy.by_outcome, "on_fault": reward_policy.on_fault}
                base["on_calibration_target"] = reward_policy.on_calibration_target
                base["on_validation_target"] = reward_policy.on_validation_target
                for name, pulses in base.items():
                    if pulses is None or pulses.volume_ul is None:
                        continue
                    if pulses.inter_pulse_ms != 0 or pulses.n_pulses == 1:
                        continue
                    for policy in reward_policies:
                        scaled = round(pulses.n_pulses * policy.scale)
                        if scaled not in (0, pulses.n_pulses):
                            raise ConfigError(
                                f"task {task_name!r}: reward {name} is a zero-gap "
                                f"(continuous) train of {pulses.n_pulses} x {pulses.pulse_ms} "
                                f"ms given as a volume, and a reward scale of "
                                f"{policy.scale:g} would make it {scaled} x "
                                f"{pulses.pulse_ms} ms: another opening, which was not "
                                f"measured. Use separated pulses (inter_pulse_ms above 0) for "
                                f"a reward that is scaled, or give n_pulses instead of "
                                f"volume_ul"
                            )
                # A curriculum can deliberately disable every payout with zero scales.
                requests_payout = curriculum is None or any(
                    stage.reward_scale > 0 for stage in curriculum.stages
                )
                if (
                    subject_kind_of(task_params) is SubjectKind.MONKEY
                    and requests_payout
                    and not any(policy.has_payable_reward() for policy in reward_policies)
                ):
                    scale = (
                        "at any curriculum stage's effective reward scale"
                        if curriculum is not None
                        else f"at reward scale {reward_policy.scale:g}"
                    )
                    raise ConfigError(
                        f"task {task_name!r} runs with subject_kind: monkey, but {scale} none of "
                        "its reward entries comes to a single pulse on this rig"
                    )
                task.reward = reward_policy  # type: ignore[misc]
    mid_trial_reward = task.mid_trial_reward if task is not None else False
    # A task that draws at the recording site (Task.requires_site) and a
    # session without one: refused here, before a device is opened or a
    # folder made.
    if task is not None and getattr(task, "requires_site", False):
        require_site(site, task.name)
    analog_pulses_wanted = getattr(task, "analog_event_pulses", True) is not False
    missing = [
        name
        for name, value in (
            ("task_name", task_name),
            ("task_params", task_params),
            ("event_schema", event_schema),
            ("build_trial", build_trial),
            ("make_source", make_source),
        )
        if value is None
    ]
    if missing:
        raise ConfigError(
            f"build_session needs {', '.join(missing)} — pass task=<Task instance>, or "
            f"pass them explicitly"
        )
    assert task_name is not None and task_params is not None and event_schema is not None
    assert build_trial is not None and make_source is not None

    # The experiment and version this run's data is filed under, settled
    # first: it names the run folder, and a session with no version to file
    # under is refused before a window opens or a file is written.
    experiment = session_experiment(
        type(task) if task is not None else None,
        task_name,
        experiment=experiment,
        version=experiment_version,
        name=experiment_name,
    )

    resolved_seed = resolve_seed(seed)
    info = SessionInfo(
        subject=subject,
        session=session,
        run=run,
        task_name=task_name,
        seed=resolved_seed,
        # Normalised by SessionInfo (uppercase, 1 to 5 letters); what is
        # checked against the registry below is what is recorded.
        initials=initials,
    )

    if curriculum is not None:
        if task is None:
            raise ConfigError(
                "a curriculum overrides a task's own parameters, so build_session needs "
                "task=<Task instance> to apply it to"
            )
        # Built before the display opens: a stage whose overrides the task
        # rejects must fail here, not once a subject is in front of a window.
        training = TrainingSupervisor(
            curriculum=curriculum,
            state=TrainingState.load(
                rig_cfg.data_root, subject, default_stage=curriculum.stages[0].name
            ),
            task=task,
            data_root=rig_cfg.data_root,
            subject=subject,
            # Where the run is, for the transitions the subject's history
            # records. The version leads it: the training state sits at the
            # unversioned root and spans versions, where ses-001_run-01 can
            # name one run per version.
            session_id=(
                f"{naming.version_dirname(experiment.version)}/ses-{session:03d}_run-{run:02d}"
            ),
        )
        # The supervisor may have rebuilt the task's params and reward policy
        # for the current stage, so what the session runs is read back from
        # the task rather than from what was captured above.
        task_params = task.params
        reward_policy = task.reward

    background_color = (
        validate_background_color(task.background_color())
        if task is not None
        else WINDOW_BACKGROUND
    )

    # The snapshot is built from `cfg`, and `cfg` is built HERE — after the
    # curriculum block — because a curriculum rewrites the task's parameters
    # before trial 1. Built earlier, the snapshot would record the task
    # config's file values for a session that ran at a stage's values, which
    # is the one thing the snapshot exists to prevent.
    cfg = build_session_config(rig_cfg, info, task_params, sources or {})

    # What the subject reads before trial one: the caller's text when it
    # passed one (run.py's `instructions=`, an example's instructions.md),
    # otherwise whatever the task declares (Task.instructions). Asked here,
    # after the curriculum block, because a stage may have rebuilt the params
    # the text is allowed to depend on; and before the run directory is
    # created, so a task whose instructions file is missing fails without
    # leaving an empty run behind.
    if instructions is None and task is not None:
        instructions = task_instructions(task)
    # A monkey reads nothing: its session opens on no instruction screen,
    # whatever the task or the caller would show a human (task/subject_kind.py).
    subject_kind = subject_kind_of(task_params)
    if subject_kind is SubjectKind.MONKEY:
        instructions = None

    # Refused here, before a run directory exists or a window opens, rather
    # than at the first drop: a task that pays during the trial on a rig with
    # nothing to pay with would run a subject through trials it believes are
    # rewarded. Simulate and test modes substitute a simulated dispenser
    # (modes/session.py), so a rehearsal on a laptop still builds.
    # Who the subject is decides whether the reward line opens at all
    # (task/subject_kind.py). A human session takes no dispenser, whatever
    # the rig has: refused when one is handed in, and the rig's own is never
    # opened below. A monkey session must have one to be paid through; test
    # and simulate modes stand a simulated one in (modes/session.py).
    if subject_kind is SubjectKind.HUMAN and reward is not None:
        raise ConfigError(
            f"task {task_name!r} runs with subject_kind: human, which never opens a reward "
            f"line, but build_session was handed a reward dispenser"
        )
    if subject_kind is SubjectKind.MONKEY and reward is None and rig_cfg.devices.reward is None:
        raise ConfigError(
            f"task {task_name!r} runs with subject_kind: monkey, which is paid through the "
            f"rig's reward line, but the rig has none (devices.reward). Run it on a rig with "
            f"a reward line (lab), or rehearse with {_rehearsals(rig_cfg)}."
        )
    if (
        subject_kind is SubjectKind.MONKEY
        and tracker is None
        and rig_cfg.devices.eyetracker is None
        and any(policy.pays_only_targets() for policy in reward_policies)
    ):
        raise ConfigError(
            f"task {task_name!r} only pays for eye-tracker targets "
            "(reward.on_calibration_target, reward.on_validation_target), which requires an "
            "eye tracker (devices.eyetracker)"
        )

    # Human safety also reads the tracker's species. A task that declares no
    # subject_kind says nothing about who is in the chair, but a rig whose
    # tracker is explicitly set to species: human does: the reward line is
    # then closed as it is for a declared human, before any dispenser is
    # opened or used, one handed in included. Only the line is decided here:
    # nothing else infers the subject, and a declared kind is never
    # overridden (a declared monkey on such a rig is the species mismatch).
    line_open = reward_line_open(task_params, rig_cfg)
    if not line_open and opens_reward_line(task_params):
        if mid_trial_reward:
            raise ConfigError(
                f"task {task_name!r} declares mid_trial_reward = True and no subject_kind, "
                f"and the rig's tracker is set to species: human, so the reward line is not "
                f"opened. Declare subject_kind: monkey in the params for a monkey session, "
                f"or run the task without mid-trial reward."
            )
        log.warning(
            "the rig's tracker is set to species: human and the task declares no "
            "subject_kind: the reward line is not opened and nothing is paid%s. Declare "
            "subject_kind: monkey in the params for a monkey session.",
            " (the dispenser handed in is not used)" if reward is not None else "",
        )
        reward = None

    if mid_trial_reward and reward is None and rig_cfg.devices.reward is None:
        raise ConfigError(
            f"task {task_name!r} declares mid_trial_reward = True, but the rig has no "
            f"reward dispenser (devices.reward). Add one to the rig config, or rehearse with "
            f"{_rehearsals(rig_cfg)}."
        )

    # A session clock that moves only when it is told to (FakeClock's
    # `advance`) is simulated time, and a session on it has exactly two
    # things that tell it to: the simulated display's flip and the runner's
    # waits. Found by its method rather than its type because the builder
    # may not import alhazen.testing (the layering contract), and any clock
    # an experiment writes with the same shape needs the same wiring.
    # None for every clock that moves by itself.
    advance: Callable[[float], None] | None = getattr(clock, "advance", None)
    # Refused here, before a run directory exists, for the same reason as the
    # reward check above: nothing but the simulated display advances such a
    # clock, so on a real window the first timed phase would never end, and
    # a session that hangs says nothing about why.
    if advance is not None and rig_cfg.display.backend != "simulated":
        raise ConfigError(
            f"build_session was given a clock that moves only when advanced "
            f"({type(clock).__name__}), on a rig whose display backend is "
            f"{rig_cfg.display.backend!r}. Only the simulated display advances such a clock; "
            f"use display.backend: simulated, or leave clock unset for a real one."
        )

    # The files the session was started with, read now for the run folder's
    # byte copies (session/identity.py): an unreadable one stops the session
    # before the run folder exists. The rig is the file this was handed, when
    # it was handed one — that is what was loaded, just above — and otherwise
    # the file the caller's sources name (the CLI loads the rig itself and
    # passes the config, with the file in sources). A layer that came from no
    # file ("<inline>", "<defaults>") has no copy.
    given_sources = sources or {}
    rig_file = source_file(rig, "rig") if not isinstance(rig, RigConfig) else None
    if rig_file is None:
        rig_file = source_file(given_sources.get("rig"), "rig")
    # The complete rig (rig.yaml) and, for a rig file that extends a shared
    # one, the two files merged (rig-merged.yaml), both made now for the same
    # reason the files are read now; and the command line, its program made
    # relative to the experiment's folder.
    #
    # And what each device of this session is — real, a stand-in, absent —
    # from the rig as it will be built and the objects handed in in its
    # place (devices/stand_ins.py). A mode that drives a real subject refuses
    # a stand-in the launch did not choose, here, before the run folder
    # exists or anything is connected; the devices actually constructed are
    # checked again below. Every session records the answer.
    handed_in: dict[str, object | None] = {
        "eyetracker": tracker,
        "reward": reward,
        "sync": sync,
        "spikes": spikes,
        "response": response,
    }
    unused_devices = ("reward",) if rig_cfg.devices.reward is not None and not line_open else ()
    device_ids = device_identities(
        rig_cfg, handed_in=handed_in, unused=unused_devices, substituted=substituted
    )
    named_rig_file = str(rig_file.path) if rig_file is not None else None
    refusal = stand_in_refusal(
        mode, device_ids, rig_file=named_rig_file, chosen=rehearsal or bool(simulated)
    )
    if refusal is not None:
        raise ConfigError(refusal)
    simulated_devices = simulated_record(device_ids, simulated)
    presentation_spec = task.presentations if task is not None else None
    exposure: ExposureView | None = None
    presentations_record: dict[str, Any] | None = None
    if task is not None and presentation_spec is not None:
        item_set = session_presentation_items(task)
        set_name = item_set.name if item_set is not None else ""
        # The ledger is written for real data only: a run or training
        # session, no stand-in device, not a rehearsal (data/exposure.py).
        # Every other session reads it. A ledger from a newer alhazen is
        # refused here, with nobody in the chair.
        exposure_ledger = ExposureLedger(ledger_root)
        exposure_ledger.check_schema()
        ledger_refusal = exposure_refusal({"mode": mode, "simulated": simulated_devices})
        if ledger_refusal is None and rehearsal:
            ledger_refusal = "it is a rehearsal: the exposure ledger records only real data"
        # Each item is looked up as itself: its own set and, where the
        # set gives one, its file's checksum (data/exposure.py ExposureView).
        exposure = exposure_ledger.view(
            subject,
            set_name,
            sets=item_set.sets if item_set is not None else None,
            checksums=item_set.checksums if item_set is not None else None,
        )
        if ledger_refusal is None and not exposure.available:
            # The session that starts the ledger: nothing seen before it.
            exposure = ExposureView(subject=subject, image_set=set_name, available=True)
        task.exposure = exposure
        presentations_record = {
            "onset": presentation_spec.onset,
            "offset": presentation_spec.offset,
            "image_set": set_name,
            # Whether the task declared its items: the codes below are then
            # the session's mapping, which every row is held to.
            "declared": item_set is not None,
            "codes": item_set.codes if item_set is not None else {},
            "checksums": dict(item_set.checksums) if item_set is not None else {},
            # Only a session of several sets says which set an item is in.
            **({"sets": dict(item_set.sets)} if item_set is not None and item_set.sets else {}),
            "ledger": {
                "root": str(ledger_root),
                "read": exposure.available,
                "write": ledger_refusal is None,
                "reason": ledger_refusal,
            },
        }
    identity = RunIdentity(
        experiment=experiment,
        mode=mode,
        presentations=presentations_record,
        rig_file=rig_file,
        params_file=source_file(given_sources.get("task"), "params"),
        rig_merged=merged_rig(rig_file),
        rig_complete=complete_rig(rig_file),
        command=recorded_command(command, experiment.root) if command is not None else None,
        experimenter=experimenter,
        demographics=demographics,
        training=dict(training_stage) if training_stage is not None else None,
        simulated=simulated_devices,
        devices=devices_record(device_ids),
        rig_origin=dict(rig_origin) if rig_origin is not None else None,
        site=site,
    )

    # A database from before 2.0's schema is moved aside now (kept, renamed
    # beside itself, and logged), and one from a newer alhazen refused —
    # with nobody in the chair, rather than at teardown after the session.
    # The mirror itself is written at teardown.
    if rig_cfg.database.enabled:
        ExperimentDatabase.for_data_root(rig_cfg.data_root, rig_cfg.database).check_schema()

    # The subject's initials against the registry at the (unversioned) data
    # root: a subject id already recorded with other initials is refused here,
    # before a run folder, a database row or any file exists — the likeliest
    # cause is a mistyped subject number, and a session filed under someone
    # else's id is not undone by deleting a folder. The runner registers the
    # subject (and fills in initials a pre-2.0 row lacks) once it starts.
    check_participant(rig_cfg.data_root, subject, info.initials)

    # Paths first: refusing to overwrite an existing run must fail before a
    # window ever opens or a device is touched. The run folder sits under
    # the experiment's version; data_root itself stays the unversioned root
    # the registry, the database and training state live in.
    paths = SessionPaths.create(
        rig_cfg.data_root,
        subject,
        session,
        run,
        task_name,
        date_yyyymmdd,
        experiment_version=experiment.version,
    )

    # Everything from here to the end of the build runs inside this guard, and
    # each thing the build acquires registers its release on `on_failure` as
    # soon as it is held: the live monitor's CHILD PROCESS, the window, the
    # tracker's link, the sync lines' NI-DAQ tasks, the reward dispenser and
    # any worker thread wrapped around it, the spike source's connection. A
    # tracker that will not connect, a refresh rate that disagrees with the
    # config, an event name the rig maps but the task never declares, a
    # scheduler that raises: each of those used to leave some of these behind,
    # and the next session found the port taken, the NI lines reserved or the
    # window still up.
    #
    # On a failure the releases run in reverse order, each one attempted even
    # when another fails, and the build's own error is the one that propagates
    # (_release_on_abort). A Ctrl-C mid-build releases them too. A build that
    # succeeds drops them unrun (`pop_all` at the end): from then on the
    # runner's teardown owns every one.
    with ExitStack() as on_failure:
        # The run folder is the first thing held, so its release runs last:
        # after the window is closed and every device released, nothing can
        # write into it any more. A session refused here — a window the
        # wrong size, a tracker that will not connect — used to leave its
        # empty folder behind and its run number spent. The folders `create`
        # made are removed again, only while they hold nothing it did not
        # make (SessionPaths.discard_unused), so the data root is left as it
        # was found. The build writes no file into the folder for this to
        # find: the recording pointer waits for the snapshot (runner).
        on_failure.callback(_release_on_abort, "remove the unused run folder", paths.discard_unused)
        live_monitor_controller = (
            LiveMonitorController(
                port=rig_cfg.live_monitor.port, auto_open=rig_cfg.live_monitor.auto_open
            )
            if rig_cfg.live_monitor.enabled
            else None
        )
        if live_monitor_controller is not None:
            # Registered before start(), which spawns the child: stop() does
            # nothing to a controller whose child never started, and a start()
            # that spawned it and then failed is covered without relying on
            # start() to clean up after itself.
            on_failure.callback(
                _release_on_abort, "stop the live monitor server", live_monitor_controller.stop
            )
            start_live_streams(live_monitor_controller, rig_cfg.live_monitor)
            live_monitor_controller.start()

        display: DisplayBackend
        commands: CommandSource
        custom_keymap = (
            compile_keymap(rig_cfg.command_keys) if rig_cfg.command_keys is not None else None
        )
        quit_keys = tuple(
            key for key, command in (custom_keymap or {}).items() if command is Command.QUIT
        )
        on_pause: Callable[[PauseMenu], str] | None
        # A quit key's second-ESC question (session/pause.py), for a rig with
        # somebody at the keyboard; None for an unattended run, which has no
        # quit key to ask about.
        quit_confirmation: QuitConfirmation | None = None
        high_bit_depth = rig_cfg.display.high_bit_depth
        if high_bit_depth is not None:
            # Refused rather than ignored: the mode is never simulated.
            require_real_window(high_bit_depth, rig_cfg.display.backend)
        if rig_cfg.display.backend == "simulated":
            display = SimulatedDisplay(
                rig_cfg.monitor.refresh_rate_hz,
                frame_period_s=simulated_frame_period_s,
                background_color=background_color,
                # On simulated time each flip moves the session clock on by
                # one frame instead of waiting on the host's clock
                # (display/simulated.py); None paces as before.
                advance=advance,
            )
            commands = NullCommands()
            on_pause = None  # unattended: a pause resolves by resuming
        else:
            # A high-bit-depth mode's shader rewrites the finished frame, so
            # its window draws into an offscreen framebuffer; without the
            # option the window is constructed exactly as before.
            display = PsychoPyDisplay(
                rig_cfg.monitor,
                windowed=windowed,
                high_bit_depth=high_bit_depth is not None,
                background_color=background_color,
            )
            commands = (
                KeyboardCommands()
                if custom_keymap is None
                else KeyboardCommands(keymap=custom_keymap)
            )
            if custom_keymap is not None:
                print(f"Experimenter command keys:\n{command_key_help(custom_keymap)}")
            quit_confirmation = QuitConfirmation(
                show=lambda title, body: display.show_menu(title, body, color=QUIT_CONFIRM_COLOR),
                raw_keys=commands.poll_raw_keys,
                quit_keys=quit_keys or ("escape",),
            )
            asks = quit_confirmation

            # The runner builds the menu (only it knows what is wired); the
            # builder supplies the two ends the runner has no business owning —
            # where the menu is drawn and where the keys come from.
            def on_pause(menu: PauseMenu) -> str:
                return run_pause_menu(
                    menu,
                    lambda m: display.show_menu(m.title, m.render(), color=m.color),
                    commands.poll_raw_keys,
                    time.sleep,
                    confirm_quit=lambda: asks.ask("the pause menu"),
                )

        # [workstream B] The live monitor's buttons reach a running trial
        # through the engine's own command source: the keyboard (or nobody,
        # unattended) merged with the page's queue, one command per frame
        # (core/commands.py MergedCommands). The same OperatorCommands goes to
        # the runner, which reads the page while paused and acknowledges
        # every command in one record (session/operator_commands.py).
        operator_commands = (
            OperatorCommands(live_monitor_controller, keymap=custom_keymap)
            if live_monitor_controller is not None
            else None
        )
        if operator_commands is not None:
            commands = MergedCommands(commands, operator_commands.take_for_trial)

        # Registered before open(): closing a display that never opened does
        # nothing, and PsychoPy's open() creates the window before it checks
        # the framebuffer against the rig config, so a refusal there leaves a
        # window up that only this release closes.
        on_failure.callback(_release_on_abort, "close the display", display.close)
        display.open()

        # The other half of `alhazen calibrate gamma`. The fit is stored beside
        # the rig config: the path the rig arrived as, or, when the caller
        # loaded the rig itself (every `alhazen run` does), the file its
        # sources name. A shared rig's fit is kept beside the experiment's
        # file of that name (``gamma_beside``, config.rigs.local_rig_file).
        # Only a RigConfig built in code with no file named has nowhere for one
        # to sit. Without this the measurement was written and never used, and
        # every "50% contrast" on a calibrated rig was 50% of code value rather
        # than of luminance. What was applied, and the file's hash, go to
        # session.json (display.gamma).
        gamma_rig = rig if not isinstance(rig, RigConfig) else given_sources.get("rig")
        display_record: dict[str, Any]
        if high_bit_depth is None:
            display_record = {
                "gamma": apply_stored_gamma(display, gamma_rig, gamma_beside),
                "bit_depth": not_requested_record(),
            }
        else:
            # An opt-in VIEWPixx video mode (M16 or C48): the identity ramp,
            # the device's mode and VPixx's shader, in that order, each
            # undone when the display closes. A step that fails stops the
            # launch; nothing falls back to the ordinary window
            # (session/high_bit_depth.py).
            gamma_record, bit_depth_record = enter_high_bit_depth(
                display, high_bit_depth, gamma_rig, gamma_beside
            )
            display_record = {"gamma": gamma_record, "bit_depth": bit_depth_record}

        # The contrasts the task says it shows (Task.shown_contrasts; none by
        # default, and then nothing is checked or added), each checked
        # against the bits this display encodes and written to session.json.
        # One that cannot be encoded as asked is warned about, not refused:
        # the experimenter decides.
        declare = getattr(task, "shown_contrasts", None)
        declared = list(declare()) if callable(declare) else []
        if declared:
            display_record["bit_depth"]["contrasts"] = declared_contrast_records(
                getattr(display, "precision", None) or OutputPrecision(), declared
            )

        # The image sets the task says it shows (Task.image_sets; none by
        # default, and then nothing is added): name, version, manifest
        # checksum, the items with their session codes, and whether the
        # sets' statistics are luminance through this window's gamma. On a
        # rig with no stored gamma they are not, which is logged here and
        # written to session.json (display.image_sets).
        declare_sets = getattr(task, "image_sets", None)
        declared_sets = list(declare_sets()) if callable(declare_sets) else []
        if declared_sets:
            display_record["image_sets"] = image_sets_record(declared_sets, display_record["gamma"])

        # Frame math runs on the MEASURED rate; a measured rate that disagrees
        # with the rig config's nominal one is a loud error (config.models).
        # The short check first, then the longer measurement whose period the
        # session uses and whose spread session.json keeps (display/frames.py).
        refresh_hz, display_timing = measure_display_timing(
            display,
            nominal_hz=rig_cfg.monitor.refresh_rate_hz,
            tolerance_hz=rig_cfg.display.refresh_tolerance_hz,
            check_flips=rig_cfg.display.warmup_flips,
            n_flips=rig_cfg.display.refresh_measurement_flips,
            resolve=resolve_refresh,
        )

        # What the window is, for session.json before trial 1: the measured
        # refresh and its spread, the framebuffer, fullscreen, the GL
        # renderer and depth, and whether a compositor or variable refresh
        # stands between a flip and the panel (display/record.py). Recorded
        # for every session; refused only for the states the rig names
        # (display.refuse, empty by default).
        display_record.update(
            describe_display(
                display,
                screen_index=rig_cfg.monitor.screen_index,
                timing=display_timing,
                declared_variable_refresh=rig_cfg.display.variable_refresh,
            )
        )
        refused = display_refusals(display_record, rig_cfg.display.refuse)
        if refused:
            raise ConfigError(
                "this rig refuses to run a session on the display as it is:\n"
                + "\n".join(f"  - {reason}" for reason in refused)
            )

        screen = Screen.from_monitor(rig_cfg.monitor)
        # How this run's degrees convert (display/screen.py), beside the
        # display it was shown on. The snapshot's monitor block holds the
        # option itself; this says it where the display is described.
        display_record["visual_angle"] = {
            "model": screen.model,
            "px_per_deg": screen.px_per_deg,
        }
        # The one session clock, and from here every consumer below takes
        # this object: the tracker the rig config builds and any tracker
        # handed in (configure), the eye-tracker monitor, the spike source,
        # a live analysis, the engine and the runner. A clock the builder
        # makes itself is made HERE, after the window is up and its refresh
        # measured, as it always was: MonotonicClock zeroes at construction,
        # so session times still start near zero at the first trial rather
        # than counting the seconds a window and a live monitor took to open.
        clock = clock if clock is not None else MonotonicClock()

        # Config that names events can only be checked against the *experiment's*
        # vocabulary, which is why this happens here and not in the models.
        analog_cfg = rig_cfg.devices.analog_events
        if analog_cfg is not None and analog_cfg.enabled and analog_pulses_wanted:
            validate_event_names(
                [pulse.event for pulse in analog_cfg.pulses.values()],
                event_schema,
                "the rig's analog_events.pulses",
            )
        sync_cfg = rig_cfg.devices.sync
        if sync_cfg is not None:
            validate_event_names(sync_cfg.event_lines, event_schema, "the rig's sync.event_lines")
            validate_event_names(
                list(sync_cfg.event_levels), event_schema, "the rig's sync.event_levels"
            )
            for level_event, level in sync_cfg.event_levels.items():
                validate_event_names(
                    level.clear_on,
                    event_schema,
                    f"the rig's sync.event_levels.{level_event}.clear_on",
                )
            if sync_cfg.code_word is not None:
                validate_event_names(
                    list(sync_cfg.code_word.events),
                    event_schema,
                    "the rig's sync.code_word.events",
                )
            if sync_cfg.visual_trigger is not None:
                trigger_events = sync_cfg.visual_trigger.event_bits
                validate_event_names(
                    list(trigger_events), event_schema, "the rig's sync.visual_trigger.event_bits"
                )
                reserved = sorted(set(trigger_events) & RESERVED_EVENTS)
                if reserved:
                    raise ConfigError(
                        f"the rig's sync.visual_trigger.event_bits names {reserved}, which "
                        f"alhazen emits itself and not always on a flip. The word marks "
                        f"events a task queues on a flip; map these in sync.event_lines"
                    )
        photodiode_cfg = rig_cfg.display.photodiode
        if photodiode_cfg is not None:
            validate_event_names(
                photodiode_cfg.events, event_schema, "the rig's display.photodiode.events"
            )
        spikes_cfg = rig_cfg.devices.spikes
        if spikes_cfg is not None and spikes_cfg.backend == "simulated":
            # The simulated spike source fires to a stimulus event; a name
            # this experiment never declares would mean a simulation that
            # silently never spikes above baseline.
            validate_event_names(
                [spikes_cfg.sim_respond_to], event_schema, "the rig's spikes.sim_respond_to"
            )

        # Devices come from the rig config unless the caller hands one in. The
        # override exists for sessions a rig config cannot describe: a scripted
        # gaze trace replaying through a full session, which is how an experiment
        # package tests its own task end to end with no tracker attached. The rig
        # config itself still refuses test-only backends — what is allowed here
        # is passing a real object, not naming a fake one in YAML.
        #
        # Each device's release is registered as soon as the build holds it,
        # whether the rig config built it or the caller handed it in: the
        # runner's teardown releases either, so a failed build does too. Each
        # registration follows its own construction at once, not the last
        # device's, because NidaqSync reserves its NI lines in its constructor
        # and the step after it can fail. The tracker's waits for connect()
        # (below).
        devices = rig_cfg.devices
        # Whether the tracker is the rig's own, built from its config here,
        # rather than one handed in (a scripted replay, simulate's autopilot):
        # only the rig's own real tracker is asked to calibrate before trial 1.
        tracker_from_rig = tracker is None and devices.eyetracker is not None
        rig_tracker = devices.eyetracker
        kind = subject_kind_of(task_params)
        subject_kind_name = kind.value if kind is not None else None
        if tracker is None and rig_tracker is not None:
            # Both before the tracker is made, so before anything is opened
            # or sent. An IR level above the human range is for a declared
            # monkey on a rig that says species: nhp and for nobody else:
            # the session is refused, the level never lowered. A species
            # mode that does not suit the subject is said now, and refuses
            # the session only on a rig that asked for that
            # (species_mismatch); the runner records it in session.json.
            refusal = ir_refusal(rig_tracker.species, subject_kind_name, rig_tracker.led_intensity)
            if refusal is not None:
                raise ConfigError(
                    f"eyetracker.led_intensity: {refusal} The session is not started. Set "
                    f"led_intensity to 8 or less for this subject."
                )
            mismatch = species_disagreement(rig_tracker, subject_kind_name)
            if mismatch is not None and rig_tracker.species_mismatch == "refuse":
                raise ConfigError(
                    f"{mismatch} The session is not started (eyetracker.species_mismatch: refuse)."
                )
            if mismatch is not None:
                log.warning("eye tracker settings: %s", mismatch)
        if tracker is None and devices.eyetracker is not None:
            tracker = make_tracker(
                devices.eyetracker,
                display,
                screen,
                clock,
                data_root=Path(rig_cfg.data_root),
                subject_kind=subject_kind_name,
            )
        # A random calibration picture order comes from the session seed's own
        # stream: recoverable from the seed, and never a draw taken from the
        # trial order (core/rng.py). An optional capability (protocol.py): a
        # tracker that draws no target — or one handed in — may not take it.
        set_calibration_rng = getattr(tracker, "set_calibration_rng", None)
        set_keyboard_pause_keys = getattr(tracker, "set_keyboard_pause_keys", None)
        if custom_keymap is not None and set_keyboard_pause_keys is not None:
            set_keyboard_pause_keys(
                tuple(key for key, command in custom_keymap.items() if command is Command.PAUSE),
                commands.poll_raw_keys,
                tuple(custom_keymap),
            )
        if set_calibration_rng is not None:
            set_calibration_rng(named_stream(resolved_seed, "calibration_target"))
        # Where this run's native recording is to go, said before connect():
        # an optional capability (the EyeLink's), so that an EDF a dead
        # session leaves on the Host PC is on record with its run.
        expect_recording = getattr(tracker, "expect_recording", None)
        if expect_recording is not None:
            expect_recording(paths.run_dir / f"{paths.base}.edf")
        if tracker is not None:
            # Connect at build time, alongside opening the display and measuring
            # the refresh rate: a rig fault must surface before the snapshot is
            # written and before a subject is sitting in the chair.
            #
            # And BEFORE the reward line and sync lines are built: a
            # DATAPixx3 reward gate or sync line opens the same DATAPixx3 as
            # a TRACKPixx3, and pypixxlib's TRACKPixx3() calls DPxOpen itself.
            # Tracker first, that is the one open, which the gate then joins
            # (devices/vpixx.py); the other way round it would open the
            # device a second time, which the tracker refuses.
            tracker.connect()
            # Registered once connect() has returned, not before: the protocol
            # does not promise shutdown() is safe on a tracker that never
            # connected, and a tracker handed in may be any implementation. A
            # connect() that fails is the backend's own to clean up.
            # configure() is covered: the TRACKPixx3 starts its recording and
            # reader thread there, and shutdown() stops both. None: a session
            # that never began has no recording to retrieve (the protocol's
            # "no recording wanted" call, as check-rig makes).
            on_failure.callback(
                _release_on_abort, "shut down the eye tracker", tracker.shutdown, None
            )
        if reward is None and devices.reward is not None and line_open:
            reward = make_reward(devices.reward)
        if reward is not None:

            def close_reward() -> None:
                # Whatever `reward` names when this runs, on purpose: a task
                # that asks for reward mid-trial rebinds it below to the
                # QueuedReward wrapped around this device, whose close() stops
                # the worker and then closes the device. Registering the
                # device and the wrapper apart would close the device twice.
                # (Never None by then; the check is for the type checker.)
                if reward is not None:
                    reward.close()

            on_failure.callback(_release_on_abort, "close the reward dispenser", close_reward)
        if sync is None and devices.sync is not None:
            sync = make_sync(devices.sync)
        if sync is not None:
            on_failure.callback(_release_on_abort, "close the sync output", sync.close)
        # Analog event pulses (devices.analog_events; off unless enabled).
        # An analog reward on the same device takes their gate, so the two
        # never run at once (AoGate); one that shares the device and cannot
        # take it refuses the session here, before either output is used.
        # A task can decline them (Task.analog_event_pulses): nothing is
        # opened, played or recorded for its sessions.
        analog_events = make_analog_events(devices.analog_events) if analog_pulses_wanted else None
        if not analog_pulses_wanted and devices.analog_events is not None:
            log.info(
                "analog events: task %r does not play them; the output stays closed", task_name
            )
        if analog_events is not None:
            on_failure.callback(
                _release_on_abort, "close the analog event output", analog_events.close
            )
            if reward is not None:
                share_analog_output(analog_events, reward, devices.reward)
        # The external recorder this run belongs to. Its pointer file is
        # written by the runner right after the snapshot, before trial 1, not
        # here: a file written now would outlive a build refused a moment
        # later, and keep its folder from being removed.
        recording = (
            make_recording(rig_cfg.devices.recording)
            if rig_cfg.devices.recording is not None
            else None
        )
        recording_summary: tuple[tuple[str, Callable[[], None]], ...] = ()
        if recording is not None and getattr(recording, "verifies", False):
            verified_recording: Any = recording
            # Under "require", asked once here as well, where a refusal
            # leaves no run folder behind. The run's own pass is taken by
            # the runner, at its start, and written into its pointer.
            if verified_recording.requires:
                verified_recording.refuse_unless_verified(
                    verified_recording.verify_now(), "before the session was built"
                )

            def write_recording_summary() -> None:
                summary = verified_recording.summary()
                verified_recording.close()
                if summary is not None:
                    record_recording(paths.session_json_path, summary)

            recording_summary = (("recording.summary", write_recording_summary),)
            on_failure.callback(
                _release_on_abort, "stop the recording monitor", verified_recording.close
            )
        if spikes is None and devices.spikes is not None:
            spikes = make_spikes(devices.spikes)
        spikes_summary: tuple[tuple[str, Callable[[], None]], ...] = ()
        if spikes is not None and callable(getattr(spikes, "summary", None)):
            summarised: Any = spikes

            def write_spikes_summary() -> None:
                record_spikes(paths.session_json_path, summarised.summary())

            spikes_summary = (("spikes.summary", write_spikes_summary),)
        if spikes is not None:
            # The source holds a connection and a background thread once
            # connect()/start() below have run. Registered before them because
            # the build's failure path has always closed it whether or not it
            # had connected, so every SpikeSource's close() already has to be
            # harmless on one that never did. (The tracker's has no such
            # history; its release waits for connect().)
            on_failure.callback(_release_on_abort, "close the spike source", spikes.close)
        # The subject's own keyboard and wheel exist only where there is a real
        # window to focus. A simulated session has nobody at the keys, and a
        # scripted test supplies its inputs directly.
        if response is None and display.kind != "simulated":
            response = make_response(devices.response, clock=clock, window=display.window)
        if isinstance(response, SubjectKeyboard):
            read_response_keys = getattr(commands, "read_response_keys", None)
            take_unmatched_keys = getattr(commands, "take_unmatched_keys", None)
            share_response_keys = getattr(commands, "share_response_keys", None)
            if (
                read_response_keys is not None
                and take_unmatched_keys is not None
                and share_response_keys is not None
                and getattr(commands, "keymap", None)
            ):
                response.share_command_queue(
                    read_response_keys, take_unmatched_keys, share_response_keys
                )
        # The second check, on the devices as constructed: a device the rig
        # file named with a real backend that came out as a stand-in is one,
        # and is refused like one the rig file named (the failure path above
        # releases what was built and removes the unused run folder). The
        # session's record is rewritten from the same answer, so session.json
        # names the classes that ran. Before the reward is wrapped for
        # mid-trial delivery below, so it is the device itself that is asked.
        device_ids = device_identities(
            rig_cfg,
            handed_in=handed_in,
            built={
                "display": display,
                "eyetracker": tracker,
                "reward": reward,
                "sync": sync,
                "recording": recording,
                "spikes": spikes,
                "response": response,
            },
            unused=unused_devices,
            substituted=substituted,
        )
        refusal = stand_in_refusal(
            mode, device_ids, rig_file=named_rig_file, chosen=rehearsal or bool(simulated)
        )
        if refusal is not None:
            raise ConfigError(refusal)
        identity = dataclasses.replace(
            identity,
            simulated=simulated_record(device_ids, simulated),
            devices=devices_record(device_ids),
        )
        if presentations_record is not None and presentations_record["ledger"]["write"]:
            # Asked again of the devices as they were built: one that turned
            # out a stand-in makes this a rehearsal, which records nothing.
            late_refusal = exposure_refusal({"mode": mode, "simulated": identity.simulated})
            if late_refusal is not None:
                presentations_record["ledger"].update(write=False, reason=late_refusal)
                identity = dataclasses.replace(identity, presentations=presentations_record)
        eyetracker: EyeTrackerMonitor | None = None
        if tracker is not None:
            # Connected above, before the reward and sync lines.
            tracker.configure(screen, clock)
            # Calibration is deliberately NOT automatic. It blocks on an
            # experimenter at the rig, so it stays an explicit action — the
            # calibrate key, the pause menu, or the live monitor — run through
            # the session's monitor, which also validates, drift-corrects and
            # shows the results. A caller-supplied tracker with no config of
            # its own gets the procedures' defaults. The procedures read their
            # keys from the same source as the pause menu.
            eyetracker = EyeTrackerMonitor(
                tracker,
                display,
                screen,
                clock,
                (
                    devices.eyetracker
                    if devices.eyetracker is not None
                    else EyeTrackerConfig(backend="scripted")
                ),
                poll_keys=commands.poll_raw_keys,
                subject_kind=subject_kind_name,
                calibrate_key_label=(
                    command_labels(custom_keymap).get(Command.CALIBRATE)
                    if custom_keymap is not None
                    else "C"
                ),
            )
            if task is not None:
                # Refused here, before the session starts, if the task's
                # points are not positions.
                eyetracker.task_validation_points_deg = task_validation_points(task)
        # The calibration request before trial 1, for the rig's own real
        # tracker with somebody at the keyboard (session/startup_calibration.py).
        # Every calibration it takes is recorded in the rig's ledger, under the
        # unversioned data root, whichever procedure ran it.
        startup_calibration: StartupCalibration | None = None
        tracker_cfg = devices.eyetracker
        if (
            eyetracker is not None
            and tracker_cfg is not None
            and asks_for_calibration(
                tracker_from_rig=tracker_from_rig, cfg=tracker_cfg, attended=on_pause is not None
            )
        ):
            ledger = CalibrationLedger(
                Path(rig_cfg.data_root) / "calibrations" / f"{rig_cfg.monitor.name}.jsonl"
            )

            def record_calibration(result: CalibrationResult) -> None:
                assert tracker_cfg is not None
                ledger.append(
                    ledger_entry(
                        result,
                        tracker_cfg,
                        rig_cfg.monitor,
                        subject=subject,
                        session=session,
                        run_dir=str(paths.run_dir),
                        tracker=tracker,
                    )
                )

            eyetracker.on_calibrated = record_calibration
            startup_calibration = StartupCalibration(
                monitor=eyetracker,
                tracker=tracker,
                cfg=tracker_cfg,
                screen_monitor=rig_cfg.monitor,
                ledger=ledger,
                subject=subject,
                session=session,
                show=lambda title, body: display.show_menu(title, body, color=STARTUP_TITLE_COLOR),
                poll_keys=commands.poll_raw_keys,
                quit_keys=quit_keys or ("escape", "q"),
                confirm_quit=(
                    (lambda: confirmation.ask("the calibration request"))
                    if (confirmation := quit_confirmation) is not None
                    else None
                ),
            )
        if spikes is not None:
            # Same rule as the tracker: a SpikeGLX host that is unreachable,
            # or reachable but not acquiring, must refuse the session now.
            # The clock arrives through configure() so the source stamps its
            # spikes on the ONE session clock, like every other device.
            spikes.connect()
            spikes.configure(clock)
            spikes.start()

        bus = EventBus()
        # What marks flips for an instrument (core.engine.FlipMarker).
        flip_markers: list[FlipMarker] = []
        messages: TrackerMessageSubscriber | None = None
        # Subscription order: tracker messages, then sync pulses, then the
        # recorder. Emission calls every subscriber for the same event and none
        # depends on another's side effects, so this ordering is not load-bearing
        # behaviorally — it is kept fixed so that the two hardware paths (which
        # can fail and abort the emit) run before the in-memory bookkeeping, and
        # so a reader diffing this against the design doc finds no unexplained
        # reordering.
        if tracker is not None:
            # The session clock, for each message's offset from the event it
            # reports; the rig says which messages get it. Built here, before the
            # first trial, so a message too long for the tracker is refused now.
            messages = TrackerMessageSubscriber(
                tracker,
                tracker_messages,
                clock=clock,
                # For the event that records a message the tracker cut
                # short; it reaches the recorder subscribed below.
                emit=bus.emit,
                tags=devices.eyetracker.message_tags if devices.eyetracker is not None else "auto",
                delivery=devices.eyetracker.message_delivery
                if devices.eyetracker is not None
                else "inline",
            )
            bus.subscribe(messages)
            # Registered after the tracker's own release, so it runs before
            # it: what is still queued goes out while the tracker is open.
            on_failure.callback(_release_on_abort, "send held tracker messages", messages.close)
            if messages.delivery != "inline":
                flip_markers.append(messages)
        if response is not None and hasattr(response, "on_event"):
            bus.subscribe(response.on_event)
        line_sync: LineSyncSubscriber | None = None
        if isinstance(sync, LineSync) and sync_cfg is not None:
            # Worker output (sync.output: worker): the events of a flip are
            # one word, written off this thread; what was written comes back
            # as SYNC_OUTPUT rows, which reach the recorder subscribed below.
            sync.use_clock(clock)
            line_sync = LineSyncSubscriber(sync, sync_cfg, clock=clock, emit=bus.emit)
            bus.subscribe(line_sync)
            flip_markers.append(line_sync)
        elif sync is not None and sync_cfg is not None:
            bus.subscribe(make_sync_subscriber(sync, sync_cfg.event_lines))
        analog_marks: AnalogEventSubscriber | None = None
        if analog_events is not None:
            analog_events.use_clock(clock)
            analog_marks = AnalogEventSubscriber(analog_events, clock=clock, emit=bus.emit)
            bus.subscribe(analog_marks)
        visual_trigger: VisualTrigger | None = None
        if sync is not None and sync_cfg is not None and sync_cfg.visual_trigger is not None:
            visual_trigger = VisualTrigger(
                cast(WordOutput, sync),
                sync_cfg.visual_trigger,
                clock,
                frame_period_s=1.0 / refresh_hz,
                # For VISUAL_TRIGGER_MISSING; it reaches the recorder
                # subscribed below.
                emit=bus.emit,
            )
            bus.subscribe(visual_trigger.on_event)
            flip_markers.append(visual_trigger)
        visual_trigger_summary: tuple[tuple[str, Callable[[], None]], ...] = ()
        if visual_trigger is not None:
            trigger = visual_trigger

            def write_visual_trigger_summary() -> None:
                record_visual_trigger(paths.session_json_path, trigger.summary())

            visual_trigger_summary = (("visual_trigger.summary", write_visual_trigger_summary),)
        if presentation_spec is not None:
            recorder = DataRecorder(
                paths.trials_path,
                paths.events_path,
                presentations=PresentationTable(
                    presentation_spec,
                    px_to_deg=screen.px2deg,
                    frame_period_s=1.0 / refresh_hz,
                    before=(
                        exposure.counts() if exposure is not None and exposure.available else None
                    ),
                    declared=(
                        presentations_record["codes"]
                        if presentations_record is not None and presentations_record["declared"]
                        else None
                    ),
                ),
                presentations_path=paths.presentations_path,
                tracked=tracker is not None,
            )
        else:
            recorder = DataRecorder(paths.trials_path, paths.events_path)
        bus.subscribe(recorder.on_event)
        # The beep that goes with trial feedback. A subscriber like the sync
        # lines, because the phase that shows feedback touches no hardware;
        # it emits FEEDBACK and this is what hears it.
        if rig_cfg.display.feedback_beeps:
            bus.subscribe(FeedbackSounder(display, clock=clock, emit=bus.emit))
        # After the recorder, deliberately: these two only take notes (the
        # simulated spike source reacting to a stimulus event, a live
        # analysis logging a flash), and the hardware paths and the record
        # must already have seen the event they annotate.
        if spikes is not None and hasattr(spikes, "on_event"):
            bus.subscribe(spikes.on_event)
        live: LiveAnalysis | None = (
            task.live_analysis(LiveWiring(spikes=spikes, screen=screen, clock=clock))
            if task is not None
            else None
        )
        if live is not None and hasattr(live, "on_event"):
            bus.subscribe(live.on_event)

        # Frame QA judges a panel, and a simulated display has no panel. Its
        # flip times measure how accurately the host can wait between them,
        # which on a loaded machine — a CI box, a laptop compiling something
        # else — is not the rate the rig file asks for. Judging that and then
        # marking, recycling or aborting trials for the answer stops a dry run
        # for a reason that has nothing to do with the experiment.
        #
        # Exactly the argument `SimulatedDisplay.measure_refresh_rate` makes
        # for reporting its paced rate rather than a stopwatch's
        # (display/simulated.py). The intervals are still recorded, and still
        # reach frames.csv and the live monitor's timing panel: the policy that
        # records and does not act is `log`.
        frame_qa = rig_cfg.display.frame_qa
        if display.kind == "simulated" and frame_qa.policy != "log":
            log.info(
                "frame QA policy %r is not applied on a simulated display (there is no panel "
                "to judge): the intervals are recorded, no trial is marked or recycled",
                frame_qa.policy,
            )
            frame_qa = frame_qa.model_copy(update={"policy": "log"})
        frame_monitor = FrameMonitor(frame_qa, refresh_hz)
        frame_inputs = FrameInputBuffer()
        # Every frame's inputs go to the frame-input buffer, and — when there
        # is a live monitor and a tracker to read — its gaze to the Trial
        # view too (live_monitor/gaze.py: decimated, batched, never blocking).
        # publish_gaze is looked up like the runner's publish_trial: a
        # stand-in controller without it gets no gaze stream. So is the
        # operator's switch (gaze_traces_on): while it is off, a frame costs
        # the feed one check.
        on_frame_input: FrameInputHook = frame_inputs.note
        # With a tracker, each frame's gaze input also goes to the run's
        # journal (session/recorder.py GazeInputLog), with the drift
        # correction in force when it was read.
        gaze_inputs: GazeInputLog | None = None
        if tracker is not None:
            gaze_inputs = GazeInputLog(eyetracker.correction if eyetracker is not None else None)
            on_frame_input = _also_feeding(on_frame_input, gaze_inputs)
        publish_gaze = getattr(live_monitor_controller, "publish_gaze", None)
        on_trial_end: Callable[[int, float], None] | None = None
        if publish_gaze is not None and tracker is not None:
            gaze_feed = GazeFeed(
                publish_gaze,
                screen.px_per_deg,
                enabled=getattr(live_monitor_controller, "gaze_traces_on", None),
                px2deg=None if screen.model == "linear" else screen.px2deg,
            )
            on_frame_input = _also_feeding(on_frame_input, gaze_feed)
            # The trial's last batch leaves at its end, not with the next
            # trial's first frame.
            on_trial_end = gaze_feed.end_trial

        if photodiode_cfg is not None:
            # The patch is told what the upcoming flip carries, so it marks
            # exactly the frame whose flip carries the event, and it is drawn
            # black on the blank that ends a trial (stimuli/photodiode.py).
            # First of the markers: it draws, the others write to devices.
            flip_markers.insert(0, make_photodiode(display, screen, photodiode_cfg))

        # Every session that opens a reward line gets its dispenser wrapped
        # in a worker thread, and from here on EVERY delivery goes through
        # that wrapper — a task's mid-trial requests, the manual key, the
        # end-of-trial pay — so no two ever overlap on the valve, and so one
        # fault latch covers them all: a delivery that fails after it may
        # have started (RewardUncertainError, from any backend) stops every
        # further reward until the operator resets it (QueuedReward.latched).
        # Only a task that asks for reward mid-trial has the wrapper wired as
        # the engine's request sink; every other delivery waits for the pump
        # on the session thread exactly as it did on the device itself.
        #
        # The worker needs no release of its own: rebinding `reward` makes the
        # dispenser's release above (close_reward) close this wrapper instead.
        queued_reward: QueuedReward | None = None
        if mid_trial_reward:
            assert reward is not None  # refused above when the rig has none
        if reward is not None:
            if not isinstance(reward, QueuedReward):
                reward = QueuedReward(reward)
            # Every delivery's times are read on the session clock, the one
            # its events are stamped on.
            reward.configure(clock)
            if mid_trial_reward:
                queued_reward = reward
        health_checks: list[Callable[[], HealthFault | None]] = []
        if tracker is not None:
            health_checks.append(make_tracker_health_check(tracker))
        if isinstance(reward, QueuedReward):
            health_checks.append(make_reward_health_check(reward))

        manual_pulses = reward_pulses if reward_pulses is not None else RewardPulses()
        # One hook for the engine's `r` key and the runner's pause menu.
        # Through the wrapper it cancels the queued drops and goes next,
        # while the runner's end-of-trial pay calls deliver(), is never
        # cancelled, and takes its turn (make_manual_reward).
        on_manual_reward = make_manual_reward(reward, manual_pulses)
        # The `r` key during a trial queues the manual reward and does not
        # wait for the pump: the frame it was pressed on is flipped on time
        # (QueuedReward.submit_manual). The pause menu's Reward, where no
        # frame is waiting, still delivers and waits (on_manual_reward).
        reward_worker = reward if isinstance(reward, QueuedReward) else None
        queue_manual_reward: Callable[[], Any] | None = None
        if reward_worker is not None:
            worker = reward_worker
            queue_manual_reward = lambda: worker.submit_manual(manual_pulses)  # noqa: E731

        engine = TrialEngine(
            display=display,
            clock=clock,
            bus=bus,
            schema=event_schema,
            commands=commands,
            frame_monitor=frame_monitor,
            input_provider=make_input_provider(
                screen,
                tracker=tracker,
                response=response,
                correction=eyetracker.correction if eyetracker is not None else None,
            ),
            health_checks=tuple(health_checks),
            on_manual_reward=on_manual_reward,
            queue_manual_reward=queue_manual_reward,
            reward_worker=reward_worker,
            timestamped_keyboard=isinstance(response, TimestampedKeyboard),
            manual_reward_payload={"pulses": manual_pulses.model_dump(mode="json")},
            flip_markers=flip_markers,
            # Commands the engine has no opinion about reach the runner, which
            # today means the training stage keys. A closure over `runner`, which
            # is built below: the engine only ever calls this while the runner is
            # running, by which time the name is bound.
            on_session_command=(lambda command: runner.on_session_command(command)),
            on_frame_input=on_frame_input,
            on_trial_end=on_trial_end,
            reward_requests=queued_reward,
        )

        presentation_steps: tuple[tuple[str, Callable[[], None]], ...] = ()
        if presentations_record is not None:
            presentation_steps = _presentation_steps(
                paths, recorder, write_ledger=presentations_record["ledger"]["write"]
            )
        streams = spawn_streams(resolved_seed)
        source = make_source(task_params, streams["scheduler"])
        # Params that ask for the eye tracker to be validated after every
        # break must get a scheduler that does it. Checked here, where both
        # the params and the scheduler the task built are in hand; the runner
        # below then refuses a session with no tracker to validate.
        _refuse_a_dropped_validation_request(task_params, source, task_name)

        # The VPixx device the session's reward, sync or tracker opened, by
        # part number, firmware and serial. Its video registers are the
        # DATAPixx3 interface's and are recorded as that; the panel's own
        # video mode and scanning backlight are not queried and say so
        # (devices/vpixx.py). None when none of the three holds a VPixx
        # link, which records nothing.
        hardware_record: dict[str, Any] | None = None
        vpixx = vpixx_records((reward, sync, tracker))
        if vpixx:
            hardware_record = {
                "vpixx": [{k: v for k, v in r.items() if k != "interface_video"} for r in vpixx]
            }
            display_record["vpixx"] = {
                "panel": panel_video_unknown(),
                "interface": [
                    {"device": r["device"], **r.get("interface_video", {})} for r in vpixx
                ],
            }

        runner = SessionRunner(
            cfg=cfg,
            paths=paths,
            display=display,
            screen=screen,
            clock=clock,
            bus=bus,
            engine=engine,
            source=source,
            build_trial=build_trial,
            recorder=recorder,
            frame_monitor=frame_monitor,
            commands=commands,
            refresh_rate_hz=refresh_hz,
            task_rng=streams["task"],
            iti_s=iti.seconds(refresh_hz) if iti is not None else 0.0,
            display_timing=display_timing,
            display_record=display_record,
            image_sets=declared_sets,
            hardware_record=hardware_record,
            device_identities=device_ids,
            # A params field typed loosely (a mapping) is read as an
            # ErrorTimeout here, and refused here if it is not one: before
            # the first trial, never during the session.
            **_iti_error_timeout(iti_error_timeout, refresh_hz),
            iti_timed_from=iti_timed_from,
            # How the runner lets time pass: the inter-trial interval, and the
            # key polls of a rest that resumes by itself, which loop until
            # the session clock reaches a deadline. On simulated time they
            # advance the clock, since a real sleep would leave it where it
            # was and such a rest would never end; None sleeps for real.
            wait=advance,
            # Read off the task's params by name, the way `iti` is by the
            # modes: a limit on failed trials in a row is the experiment's
            # number, and belongs in its task config next to the trial
            # counts, not in a rig file or in code.
            # How long a rest between blocks waits before it resumes by itself;
            # None waits for a person. Set by simulate mode (modes/session.py).
            rest_resume_after_s=rest_resume_after_s,
            # The class whose simulation() plays the subject, or None with a
            # person in the chair (session/streaks.py AutopilotStreak).
            autopilot=autopilot,
            max_consecutive_failures=(
                max_consecutive_failures
                if max_consecutive_failures is not None
                else getattr(task_params, "max_consecutive_failures", None)
            ),
            # The rig's number, unlike the one above: how often a tracker may
            # drop out in a row is about the tracker, not the task. A caller-
            # supplied tracker on a rig with no tracker config gets the default.
            max_consecutive_dropouts=(
                devices.eyetracker.max_consecutive_dropouts
                if devices.eyetracker is not None
                else DEFAULT_MAX_CONSECUTIVE_DROPOUTS
            ),
            score=score,
            on_pause=on_pause,
            eyetracker=eyetracker,
            tracker=tracker,
            reward=reward,
            sync=sync,
            # The last trial's pulses are recorded before the tables are
            # written (nothing in a trial waits for a pulse's row).
            before_write=(
                (("analog_events.settle", analog_marks.settle),) if analog_marks is not None else ()
            ),
            before_release=(
                *((("tracker_messages.close", messages.close),) if messages is not None else ()),
                *visual_trigger_summary,
                *presentation_steps,
                # While the lines are still open: what is queued is written
                # and recorded, and a write that failed is raised.
                *((("sync.flush", line_sync.flush),) if line_sync is not None else ()),
                # What is queued is played and recorded, then the channel
                # is written to 0 V and released. Neither step raises.
                *(
                    (
                        ("analog_events.flush", analog_marks.flush),
                        ("analog_events.close", analog_events.close),
                    )
                    if analog_marks is not None and analog_events is not None
                    else ()
                ),
                *recording_summary,
                *spikes_summary,
            ),
            reward_policy=reward_policy,
            training=training,
            # `database.enabled: false` turns the mirror off entirely; the
            # run files are the record either way.
            database=(
                ExperimentDatabase.for_data_root(rig_cfg.data_root, rig_cfg.database)
                if rig_cfg.database.enabled
                else None
            ),
            frame_inputs=frame_inputs,
            gaze_inputs=gaze_inputs,
            exposure=exposure,
            instructions=(
                f"{instructions}\n\nAUTOMATED DEMO — starting automatically..."
                if instructions and auto_start
                else instructions
            ),
            await_start=_bind_start_gate(
                _start_gate(instructions, display.kind, auto_start),
                read_keys=commands.poll_raw_keys if quit_keys else None,
                quit_keys=quit_keys,
                answers=operator_commands.take_offered if operator_commands is not None else None,
                confirm_quit=(
                    (
                        lambda: confirmation.ask(
                            "the instructions screen",
                            redraw=lambda: display.show_message(instructions or ""),
                        )
                    )
                    if (confirmation := quit_confirmation) is not None
                    else None
                ),
            ),
            live_monitor=live_monitor_controller,
            live_monitor_spec=live_monitor_spec,
            manual_reward=on_manual_reward,
            manual_reward_payload={"pulses": manual_pulses.model_dump(mode="json")},
            spikes=spikes,
            live=live,
            experiment_dir=_experiment_dir(task, build_trial),
            identity=identity,
            recording=recording,
            startup_calibration=startup_calibration,
            operator_commands=operator_commands,
            quit_confirmation=quit_confirmation,
        )
        # Built. Every release registered above now belongs to the runner's
        # teardown, so they are dropped here without running.
        on_failure.pop_all()
    return runner


def _refuse_a_dropped_validation_request(
    params: BaseModel, source: TrialSource, task_name: str
) -> None:
    """Refuse a scheduler that does not validate the eye tracker after its
    breaks when the params ask it to.

    The default ``Task.make_source`` hands ``BlockConfig.validate_after_break``
    to the BlockPlan it builds (``paradigms.config.make_scheduler``). A task
    that builds its own BlockPlan — to order its blocks itself — has to pass
    it on, and one that did not would take every break without the validation
    its params ask for, with nothing anywhere saying so: how the pilot's
    breaks went unvalidated. The request is found by type in the params
    (``validate_after_break_paths``), whatever the fields are called.
    """
    asked = validate_after_break_paths(params)
    if not asked or getattr(source, "validate_after_break", False) is True:
        return
    where = ", ".join(f"{path}.validate_after_break" for path in asked)
    raise ConfigError(
        f"task {task_name!r}'s params ask for the eye tracker's calibration to be validated "
        f"after every break between blocks ({where}: true), but the scheduler its make_source "
        f"built, {type(source).__name__}, does not do it. A task that builds its own BlockPlan "
        f"must pass the setting on — BlockPlan(..., breaks=blocks.breaks, "
        f"validate_after_break=blocks.validate_after_break) — as the default make_source does."
    )


def _experiment_dir(task: Task | None, build_trial: BuildTrial) -> Path | None:
    """The folder holding the experiment's code, for the snapshot to read the
    experiment's git revision from; None when there is no file to point at.

    The runner used to leave this unsaid, so the snapshot read the working
    directory: whatever folder the session happened to be started from,
    which is the experiment's checkout only by habit. The code is what ran,
    so the code's location is asked instead:

    - with ``task=``, the file its class is defined in. That is the
      experiment package (or the run.py that declares it), wherever the
      session was started from;
    - without one, the file the trial builder is written in — the part of a
      hand-wired session that is the experiment's own.

    A class or function with no source file (typed at a prompt, built by
    ``exec``) gives None, and the snapshot falls back to the working
    directory as before. An experiment installed as a wheel, outside any
    repository, is recorded as "not a source checkout" — true, where the
    working directory's revision would have been a guess.
    """
    if task is not None:
        try:
            return Path(inspect.getfile(type(task))).resolve().parent
        except (TypeError, OSError):
            # TypeError: a class with no module file (defined in a REPL);
            # OSError: a module whose file cannot be located.
            return None
    # Unwrap a bound method to its function; a callable object is described
    # by its class, like a task.
    function = getattr(build_trial, "__func__", build_trial)
    code = getattr(function, "__code__", None)
    if code is not None:
        # "<stdin>", "<string>": no file on disk to be in a repository.
        return None if code.co_filename.startswith("<") else Path(code.co_filename).resolve().parent
    try:
        return Path(inspect.getfile(type(build_trial))).resolve().parent
    except (TypeError, OSError):
        return None


def _start_gate(
    instructions: str | None, display_kind: str, auto_start: bool
) -> Callable[[], bool] | None:
    """What stands between the instruction screen and trial one.

    - Nothing, when there is no text to read, or when the display has no
      keyboard behind it (a simulated one): the runner shows the text, which
      the simulated display logs, and starts at once.
    - The two-second auto-start, on a real display in an unattended session
      (``auto_start``: simulate mode, an example's ``--auto``). It never waits
      for a key, because nobody is there to press one — which is why an
      instruction screen can be shown in simulate mode at all.
    - SPACE (start) or ESC (cancel), on a real display with somebody in the
      chair.

    A function of its own so the rule can be pinned without a renderer: the
    two gates it chooses between need PsychoPy, the choice does not.
    """
    if not instructions or display_kind != "psychopy":
        return None
    return _psychopy_auto_start if auto_start else _psychopy_await_start


def _bind_start_gate(
    gate: Callable[..., bool] | None,
    *,
    answers: Callable[[], list[str]] | None,
    confirm_quit: Callable[[], bool] | None,
    read_keys: Callable[[], list[str]] | None = None,
    quit_keys: tuple[str, ...] = (),
) -> Callable[[], bool] | None:
    """The instruction screen's wait, with what it reads besides the keys:
    the live monitor's answers while the runner has offered them, and the
    second-ESC question. Only the attended gate reads them; the auto-start
    and no gate at all are returned as they are."""
    if gate is not _psychopy_await_start:
        return gate
    return functools.partial(
        _psychopy_await_start,
        answers=answers,
        confirm_quit=confirm_quit,
        read_keys=read_keys,
        quit_keys=quit_keys,
    )


def _psychopy_await_start(
    answers: Callable[[], list[str]] | None = None,
    confirm_quit: Callable[[], bool] | None = None,
    read_keys: Callable[[], list[str]] | None = None,
    quit_keys: tuple[str, ...] = (),
) -> bool:
    """Wait at a subject instruction screen; False means cancel cleanly.

    SPACE starts. ESC cancels once ``confirm_quit`` (the second-ESC
    question) confirms it; not confirmed, the instructions are back and the
    wait goes on. ``answers`` is the live monitor's, read between the keys
    while the runner offers them (session/operator_commands.py
    ``take_offered``): Resume starts, Quit cancels at once (it was confirmed
    on the page).
    """
    from psychopy import event

    # A press from before the screen appeared is not an answer to it.
    event.clearEvents("keyboard")
    start_key = instructions_start_key(quit_keys)
    cancel_keys = quit_keys or ("escape",)
    while True:
        for name in answers() if answers is not None else []:
            if name == "resume":
                return True
            if name == "quit":
                return False
        keys = read_keys() if read_keys is not None else event.getKeys(keyList=["space", "escape"])
        for key in keys:
            if key not in cancel_keys:
                if key == start_key:
                    return True
                continue
            if confirm_quit is None or confirm_quit():
                return False
            break
        time.sleep(0.01)


def _psychopy_auto_start() -> bool:
    """Leave instructions visible briefly without requiring an operator."""
    time.sleep(2.0)
    return True
