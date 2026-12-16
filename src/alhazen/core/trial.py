"""The trial vocabulary: outcomes, phases, regions, inputs, and the context
threaded through every frame.

This is the generalization at the heart of alhazen. Rather than the engine
hard-coding one experiment's phases and outcomes, the *experiment* declares
its outcomes and composes its phases, and the engine relies only on the
small contracts defined in this module.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

import numpy as np

from alhazen.config.models import RewardPulses, whole_frames
from alhazen.core.clock import Clock
from alhazen.display.screen import Screen, within_radius
from alhazen.errors import RewardRequestError

# ---------------------------------------------------------------------------
# Outcomes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Outcome:
    """A terminal trial result, as the experiment defines it.

    ``completed`` is the one flag the framework itself interprets: a
    completed trial produced its measurement and consumes a scheduled
    repetition; a non-completed one must be re-served by the scheduler
    (paradigms/base.py). ``success`` drives feedback/reward policy and is
    None for outcomes where the notion doesn't apply.
    """

    name: str
    completed: bool
    success: bool | None = None


# Framework-reserved outcomes, produced by the engine (never by a phase):
# all are non-completed by definition. PAUSED and ABORTED ended the trial
# before its measurement existed; PAUSED additionally writes no trials row
# (the runner enforces that split; see session/runner.py). ABORTED has two
# causes, told apart by the row's ``abort_reason``: the experimenter's skip
# key (``skipped_by_user``), or a device health check that failed mid-trial
# (the check's own reason — ``tracker_stopped`` when the eye tracker stopped
# recording). DROPPED_FRAMES is different in kind: the trial ran to its own
# end, but the display dropped more frames than the rig's frame QA allows
# (display/frames.py, policy ``recycle_trial``), so what the subject saw was
# not the stimulus the config describes and the measurement is discarded. The
# trial's own outcome is kept on the record as ``outcome_before_frame_qa``.
#
# A health-check abort and DROPPED_FRAMES are SYSTEM FAULTS: the rig failed,
# not the subject. See NO_FAULT below for how a row says so.
PAUSED = Outcome("PAUSED", completed=False)
ABORTED = Outcome("ABORTED", completed=False)
DROPPED_FRAMES = Outcome("DROPPED_FRAMES", completed=False)
_RESERVED_OUTCOMES = {"PAUSED": PAUSED, "ABORTED": ABORTED, "DROPPED_FRAMES": DROPPED_FRAMES}


# The values of the ``fault`` column: which system fault — the rig failing,
# never the subject — hit a trial. The engine writes it on EVERY row, NO_FAULT
# on a trial nothing happened to, for the reason ``n_dropped_frames`` is 0
# rather than absent on a clean trial: an empty cell reads back as NaN, and
# "no fault" has to be a value a reader can select on, never the absence of
# one. The string "none" rather than an empty one for the same reason.
#
# Three faults are recognised — the failures that are the rig's, never
# the subject's. What the session does about a trial lost to one is
# session/runner.py's business.
#
# - FAULT_DROPPED_FRAMES: frame QA recycled the trial into DROPPED_FRAMES.
# - FAULT_TRACKER_STOPPED: the eye tracker stopped recording. It is the
#   reason the session's tracker health check reports
#   (session/builder.py); the engine writes whatever reason a failed health
#   check gives.
# - FAULT_REWARD_LINE: the reward queue is latched after an uncertain
#   delivery. The session's reward health check reports it mid-trial, and
#   the runner flags the row of a trial whose end-of-trial pay set it.
#
# Which fault a row names and whether it cost the trial its measurement are
# two questions — see lost_to_fault.
NO_FAULT = "none"
FAULT_DROPPED_FRAMES = "dropped_frames"
FAULT_TRACKER_STOPPED = "tracker_stopped"
# The reward line was left in an uncertain state by a delivery that faulted
# after it may have started, and the reward queue is latched until the
# operator resets it (devices/reward.py, QueuedReward.latched).
FAULT_REWARD_LINE = "reward_line_faulted"
# The ``cancelled_by`` of a reward the latched queue cancelled or refused
# (RewardCompletion, and the REWARD_CANCELLED event's payload).
CANCELLED_BY_LINE_FAULT = "reward line faulted"


@dataclass(frozen=True)
class HealthFault:
    """What a device health check reports when it fails.

    Two fields for two readers. ``reason`` is the fault itself, from a fixed
    vocabulary — ``FAULT_TRACKER_STOPPED`` for the eye tracker — and is what
    the row's ``fault`` (and, when the trial is aborted, ``abort_reason``)
    says: the value an analysis selects on. ``detail`` is the device's own
    account in words — which signal fired, how long the samples had been
    stale, what the device answered when asked — and goes to the row's
    ``fault_detail`` and to the session log, for the person telling a pulled
    cable from a Host PC abort. Free text, never a value to select on: the
    wording is the backend's and may change.

    A health check returns None or one of these. The 1.5.0 shape, a bare
    reason string, was read as a HealthFault with nothing more said until
    2.0; since 2.0 the engine refuses it with a TypeError naming the check
    (core/engine.py).
    """

    reason: str
    detail: str | None = None


def lost_to_fault(outcome_name: str, record: Mapping[str, Any]) -> str | None:
    """The system fault that cost a trial its measurement, or None.

    A trial is lost to a fault in exactly two ways, and its row says which:

    - frame QA recycled it: the outcome is ``DROPPED_FRAMES`` (and the row's
      ``fault`` is ``"dropped_frames"``);
    - a device health check aborted it before its outcome was decided — the
      eye tracker stopped recording: the outcome is ``ABORTED`` and the row's
      ``abort_reason`` is the same reason its ``fault`` names
      (``"tracker_stopped"``). The engine writes both from the one failed
      check, which is what ties the abort to the fault.

    Everything else is None, including two rows that do name a fault:

    - the experimenter's skip is ``ABORTED`` for its own reason
      (``skipped_by_user``), even on a trial whose tracker had already
      stopped during its closing phase;
    - a trial whose tracker stopped only during its closing phase — after its
      measurement, while feedback was on screen — keeps its own outcome: the
      fault is flagged on the row, but it cost the trial nothing.

    It reads only what a trials.csv row holds, so an analysis can apply the
    same rule offline: ``lost_to_fault(row["outcome"], row)``. A row written
    before the ``fault`` column existed can only be recognised as a
    dropped-frames loss.
    """
    if outcome_name == DROPPED_FRAMES.name:
        return FAULT_DROPPED_FRAMES
    fault = record.get("fault")
    if (
        outcome_name == ABORTED.name
        and fault not in (None, "", NO_FAULT)
        and record.get("abort_reason") == fault
    ):
        return str(fault)
    return None


# The columns the framework itself writes into a trial record, as against the
# ones an experiment's own build_trial and score put there.
#
# Named here because they are a *cross-repo* contract. An analysis in another
# package reads them out of trials.csv, and when it types the name itself
# nothing tells it that it asked for `dropped_frames` while alhazen writes
# `n_dropped_frames`. That happened, in an experiment whose dropped-frame
# exclusion therefore matched no trial for its whole life, with a fixture
# written in the same wrong name keeping its suite green. Importing this is
# how a reader stops guessing.
#
# Not every column is on every row: `abort_reason` only on an abort,
# `rewarded` only where a pump is wired and a delivery was attempted, the three
# `n_mid_trial_*` counts only for a task that declares mid-trial reward, the
# two frame-QA columns only on a recycled trial, `fault_detail` only where a
# health check said what failed, `success` only where the
# outcome defines one. `fault` IS on every row, and so is `experiment_version`
# on every row a session writes (a bare engine, driven by a test, has no
# experiment to stamp). Every emitted event also
# mirrors its time as `t_<event name lowercased>`, which is a pattern rather
# than a fixed name and so is not listed.
#
# tests/unit/test_contracts.py drives real trials through the engine and the
# runner and checks the names they produce against this tuple, so a rename at
# a write site that misses this list fails there rather than downstream.
# Columns a scheduler writes for the trial it served, beside `plan_attempt`
# (TrialSource.row_state): the adaptive state BEFORE the trial, so each row
# says what the method knew when it chose the trial's value. Only on rows of
# a session run by that kind of scheduler, and `reward_withheld` only on a
# trial RewardPolicy.pay_recycled_once left unpaid, which is why they are
# not in TRIAL_RECORD_COLUMNS (every name there is on some row of any
# session).
SCHEDULER_RECORD_COLUMNS: tuple[str, ...] = (
    "item_distance",
    "item_distance_shortfall",
    "item_retry_best_effort",
    # Up-down staircase: which completed trial of its staircase this will be,
    # the reversals so far, the direction of the last step (-1 harder, 1
    # easier, 0 none yet), and the current runs of successes and failures.
    "staircase_trial",
    "staircase_n_reversals",
    "staircase_direction",
    "staircase_successes",
    "staircase_failures",
    # QUEST+: which completed trial of its level this will be, and the
    # posterior before it: mean and SD of the threshold, and its entropy.
    "quest_trial",
    "quest_threshold_mean",
    "quest_threshold_sd",
    "quest_entropy",
)
# Why a completed trial that earned a reward was not paid at its end.
REWARD_WITHHELD_COLUMN = "reward_withheld"

TRIAL_RECORD_COLUMNS: tuple[str, ...] = (
    "trial_index",
    # How many times this condition has been served so far, this serving
    # included: it counts a condition's planned repeats as well as its
    # retries.
    "attempt",
    # Which PLANNED trial the row is an attempt at, and which attempt: the
    # trial's number in the scheduler's plan (in a block's plan, under
    # blocks; the next completed trial of its staircase or QUEST+ level,
    # for an adaptive kind), and 1 for its first presentation, one more for
    # each retry of a trial that did not complete. Written by the scheduler
    # (TrialSource.row_state); absent under a scheduler that does not say.
    "plan_trial",
    "plan_attempt",
    "outcome",
    "completed",
    "success",
    "abort_reason",
    "n_dropped_frames",
    # Beside n_dropped_frames (flips later than the tolerance), under the
    # same policies: the refreshes that passed with no new frame, and the
    # longest flip-to-flip interval of the trial in seconds. One stall of
    # five frames is one dropped frame and four missed refreshes.
    "n_missed_refreshes",
    "longest_frame_interval_s",
    # Session-clock times read right after flip() returned (never panel
    # onset): the trial's first flip, and the first flip that no longer drew
    # the trial's last stimulus frame.
    # Not listed, like every event's t_<event> mirror: t_first_flip and
    # t_display_blank, the session clock when flip() returned for the trial's
    # first frame and for the first frame without its last stimulus frame.
    # The inter-trial interval, written by the runner. iti_s: what was to be
    # waited after this trial, counted from its TRIAL_END, the error timeout
    # (iti_error_timeout_s, 0 when none applied) included. iti_before_s: the
    # gap that came before this trial as the session clock measured it,
    # TRIAL_END to TRIAL_START; absent on a trial no interval preceded (the
    # first, one after a pause or a rest).
    "iti_s",
    "iti_error_timeout_s",
    "iti_before_s",
    # Present only when recording one of the times above failed during the
    # trial: how many did. The trial ran on; the log has the traceback.
    "n_timing_record_errors",
    # The eye-tracker validation in force as the trial started, written by
    # the runner on every trial of a session with an eye tracker (absent
    # otherwise): "passed", "failed", "aborted" (stopped with ESC, no
    # verdict), "fault" (a tracker fault stopped it), "none" (no validation
    # of the calibration in use has run) or "unknown" (it could not be read;
    # the log says why). validation_t is when it finished on the session
    # clock; the errors are its mean and worst target, in degrees.
    "validation_status",
    "validation_t",
    "validation_mean_error_deg",
    "validation_max_error_deg",
    "outcome_before_frame_qa",
    "frame_qa_reason",
    "rewarded",
    # The request id of every reward delivery attempted during the trial
    # (the end-of-trial pay, mid-trial drops, manual rewards), in the order
    # they were asked for, joined by ";". Each id is on that delivery's
    # events, with its times. Absent on a trial with none.
    "reward_request_ids",
    # Mid-trial reward (TrialContext.request_reward): of the drops a phase
    # asked for during this trial, how many the pump delivered, how many it
    # failed, and how many a manual reward cancelled before they started.
    # Together they are every drop commanded — each one's REWARD is in the
    # event record. Written — as 0 on a trial that asked for none — on every
    # trial of a task declaring ``mid_trial_reward``, and absent otherwise, so
    # a zero is "none this trial" and never "not a mid-trial task".
    "n_mid_trial_rewards",
    "n_mid_trial_reward_failures",
    "n_mid_trial_rewards_cancelled",
    # "success" or "failure": what the subject was told at the end of the
    # trial (task/phases TrialFeedback). Beside the outcome, never derived
    # from it, because the two are different questions — a saccade that
    # missed is still a completed, scored measurement.
    "feedback",
    # The system fault that hit the trial — "dropped_frames" or
    # "tracker_stopped" — or "none", on every row (see NO_FAULT). The one
    # column that says a trial failed, or was flagged, because the rig did;
    # whether that cost the trial its measurement is `lost_to_fault`.
    "fault",
    # What the failed health check said about the fault `fault` names, in
    # the device's words (HealthFault.detail): "no new sample from the
    # EyeLink for 57 ms (limit 50 ms); the Host PC reports recording ended
    # (isRecording 3, ABORT_EXPT) ...". Only on a row whose fault a health
    # check reported with a detail — a dropped-frames row carries its account
    # in `frame_qa_reason` instead. Read by a person, never selected on.
    "fault_detail",
    # The version of the experiment whose protocol ran this trial — the
    # `v<version>` folder its run sits in (alhazen 2.0). On every row the
    # session writes, so trials tables concatenated across runs, or read
    # out of the database, still say which protocol each row came from once
    # the folder is out of sight. Stamped by the runner, not the engine.
    "experiment_version",
    # Who the subject was, as the session's params declare it: "human" or
    # "monkey" (task/subject_kind.py). Stamped by the runner on every row of
    # a session whose params declare it, beside the version and for the same
    # reason: a human run and a monkey run of one task must stay apart once
    # their rows are pooled. Absent for params that declare neither.
    "subject_kind",
)


_OUTCOME_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")


class OutcomeSet:
    """An experiment's declared outcomes plus the reserved ones, with
    attribute access (``outcomes.CORRECT``) for phase code."""

    def __init__(self, declared: dict[str, Outcome]) -> None:
        for name in declared:
            if name in _RESERVED_OUTCOMES:
                raise ValueError(f"outcome name {name!r} is reserved by alhazen")
            if not _OUTCOME_NAME_RE.match(name):
                raise ValueError(
                    f"outcome name {name!r} must be UPPER_SNAKE_CASE (it becomes a "
                    f"trials.csv value and an attribute on this set)"
                )
        self._by_name = {**declared, **_RESERVED_OUTCOMES}
        for name, outcome in self._by_name.items():
            setattr(self, name, outcome)

    def __getattr__(self, name: str) -> Outcome:
        # Only reached for names __init__ never set — declared outcomes are
        # real attributes. Exists so static checkers accept OUTCOMES.CORRECT.
        raise AttributeError(name)

    def __getitem__(self, name: str) -> Outcome:
        return self._by_name[name]

    def __iter__(self):
        return iter(self._by_name.values())

    @property
    def names(self) -> frozenset[str]:
        return frozenset(self._by_name)


def outcomes(**declared: dict[str, Any]) -> OutcomeSet:
    """Declare an experiment's outcomes:

    OUTCOMES = outcomes(
        CORRECT=dict(completed=True, success=True),
        FIX_BREAK=dict(completed=False),
        MISSED_TARGET=dict(completed=True, success=False),
    )
    """
    built = {}
    for name, spec in declared.items():
        unknown = set(spec) - {"completed", "success"}
        if unknown:
            raise ValueError(f"outcome {name!r}: unknown keys {sorted(unknown)}")
        if "completed" not in spec:
            raise ValueError(f"outcome {name!r} must declare completed=True/False")
        built[name] = Outcome(name=name, **spec)
    return OutcomeSet(built)


# ---------------------------------------------------------------------------
# Regions and per-frame inputs
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CircleRegion:
    """A named screen region in centered px. The None rule is the blink rule:
    an unverifiable position (track loss, blink) is *outside every region* —
    fixation is only credited when it can actually be verified."""

    center: tuple[float, float]
    radius: float

    def contains(self, point: tuple[float, float] | None) -> bool:
        if point is None:
            return False
        return within_radius(point, self.center, self.radius)


@dataclass(frozen=True)
class InputFrame:
    """This frame's input snapshot, fetched once per frame by the engine so
    phases never touch a device.

    ``gaze`` is centered px (y-up) or None (unverifiable — the blink rule).
    ``keys`` are the subject's key presses since the last frame, and
    ``wheel`` the scroll-wheel movement over that frame (an adjustment
    task's knob). Fields only ever get appended, with defaults, so a phase
    or a test that cares about one of them is unaffected by the others.

    ``gaze_t`` is when the tracker took the sample behind ``gaze``, on the
    session clock — None whenever ``gaze`` is None. Display frames and
    tracker samples do not arrive in step: a frame that brings no new sample
    repeats the previous one, *with the same* ``gaze_t``. That is how a phase
    tells a new sample from a repeat (a speed computed across a repeat is a
    false zero), and the spacing between two new samples is the real time
    between them, not the nominal frame period.

    ``gaze_time_base`` says what ``gaze_t`` is the time of, in the tracker
    backend's words (``devices.eyetracker.protocol`` ``TIME_BASE_*``):
    ``device_sample`` is the tracker's own timestamp for the sample mapped
    to the session clock, ``first_read`` and ``read`` are when the backend
    read it, which is later than the sample by an amount it does not know.
    ``gaze_read_t`` is when the backend read the sample, where it keeps
    that beside the sample's time. Both None where the backend does not
    say; neither takes part in comparing two frames.

    ``presses`` are the presses in ``keys``, in the same order, each with
    what the device knows about when the key went down
    (``devices.response.KeyPress``). Empty when the device reports key names
    only; a phase then has the frame's time and nothing else.
    """

    gaze: tuple[float, float] | None = None
    keys: tuple[str, ...] = ()
    wheel: float = 0.0
    gaze_t: float | None = None
    presses: tuple[Any, ...] = ()
    gaze_time_base: str | None = field(default=None, compare=False)
    gaze_read_t: float | None = field(default=None, compare=False)


# ---------------------------------------------------------------------------
# Phases
# ---------------------------------------------------------------------------


class PhaseAction:
    """Per-frame instruction back to the engine. A phase's ``on_frame``
    returns CONTINUE, ADVANCE, or an Outcome that ends the whole trial.

    ADVANCE and an Outcome both mean "show this frame, then move on" — unless
    the phase ended through ``TrialContext.end_undrawn``, before drawing,
    which is how a timed phase ends on time (docs/architecture.md §2.3)."""

    CONTINUE = "CONTINUE"
    ADVANCE = "ADVANCE"


@runtime_checkable
class Phase(Protocol):
    """One step of a trial's state machine. Deliberately "dumb": a phase only
    reads/mutates the TrialContext and queues events via
    ``ctx.emit_on_flip`` — it never sees hardware, the bus, or the window.
    That separation is what makes phase logic testable with a fake clock and
    no display.

    A phase that lasts a duration asks ``ctx.time_up`` at the top of
    ``on_frame``, before drawing, and ends through ``ctx.end_undrawn`` when
    it is: that is what keeps a phase of d seconds on screen for d and not
    one frame longer (docs/architecture.md §2.3)."""

    name: str

    def on_enter(self, ctx: TrialContext) -> None: ...

    def on_frame(self, ctx: TrialContext) -> str | Outcome: ...


# ---------------------------------------------------------------------------
# Mid-trial reward
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RewardRequest:
    """One juice drop a phase asked for while the trial runs.

    Built by ``TrialContext.request_reward`` with ``frame`` unset; the engine
    fills ``frame`` in when it hands the request to the dispenser, right
    after the flip that follows the request — the frame the drop was
    commanded on, which is what the REWARD event and the completion that
    follows it both carry.
    """

    pulses: RewardPulses
    reason: str
    frame: int | None = None
    # Session-clock time the phase (or the operator) asked, read when it
    # asked. Not in ``payload``: it is reported in each event's ``timing``.
    requested_t: float | None = None

    def payload(self) -> dict[str, Any]:
        """The fields every event about this request carries, so a REWARD and
        the REWARD_DELIVERED, REWARD_FAILED or REWARD_CANCELLED that follows
        it can be matched up in events.csv by ``frame`` and ``reason``."""
        return {
            "pulses": self.pulses.model_dump(mode="json"),
            "reason": self.reason,
            "frame": self.frame,
        }


@dataclass(frozen=True)
class RewardCompletion:
    """How one handed-over request ended — one of three ways:

    - delivered: ``error`` and ``cancelled_by`` are both None;
    - failed: ``error`` is the failure's message;
    - cancelled: ``cancelled_by`` names what cancelled it before it reached
      the valve: ``"manual"``, a manual reward overrode the queue
      (devices/reward.py, ``QueuedReward.deliver_manual``), or ``"reward
      line faulted"``, the queue was latched by an uncertain delivery
      (``QueuedReward.latched``). It was never delivered, and it is not a
      failure of its own — the pump was never asked.

    Crosses to the session thread from the reward worker (or, for a
    cancellation, from the thread that asked for the manual reward), so it is
    immutable and carries only plain data — never the exception object, whose
    traceback the worker has already logged."""

    request: RewardRequest
    error: str | None = None
    cancelled_by: str | None = None
    # A failure whose outcome on the line is unknown (RewardUncertainError):
    # the train may have reached the pump in part or whole.
    uncertain: bool = False
    # The delivery's id for the session and its times on the session clock
    # (devices/reward.py, RewardTrace): None from a sink that keeps neither.
    request_id: str | None = None
    timing: dict[str, Any] | None = None
    # The experimenter's manual reward, queued without waiting for the pump
    # (QueuedReward.submit_manual), and not a drop a phase asked for.
    manual: bool = False
    # A zero-width or zero-count train: nothing was sent to the device and
    # nothing was delivered. Never reported as delivered.
    delivered_nothing: bool = False

    def trace(self) -> dict[str, Any]:
        """The keys every event about this delivery adds: its id and times."""
        if self.request_id is None:
            return {}
        return {"request_id": self.request_id, "timing": self.timing}


# ---------------------------------------------------------------------------
# The context
# ---------------------------------------------------------------------------


@dataclass
class TrialContext:
    """Everything a phase may touch, built fresh per trial by the runner.

    ``record`` accumulates the trial's row for trials.csv; ``stimuli`` and
    ``regions`` are the task's named drawables and named windows; ``extras``
    is task-private scratch that never reaches the data files.
    """

    clock: Clock
    screen: Screen
    rng: np.random.Generator
    trial_index: int
    params: dict[str, Any]
    stimuli: dict[str, Any] = field(default_factory=dict)
    regions: dict[str, CircleRegion] = field(default_factory=dict)
    record: dict[str, Any] = field(default_factory=dict)
    extras: dict[str, Any] = field(default_factory=dict)
    inputs: InputFrame = field(default_factory=InputFrame)
    dt: float = 1 / 60  # duration of the previously-shown frame; set by the engine
    pending_flip_events: list[tuple[str, dict]] = field(default_factory=list)
    # How the trial ended, set by the engine before it runs a closing phase
    # (one declaring ``must_be_last``) and None everywhere else. A closing
    # phase runs whatever the trial ended as — trial feedback has to be able
    # to say "that one did not count" on a fixation break — so it needs to
    # see what happened, and the record does not carry the outcome until the
    # trial is finalized, which is after every phase has run.
    outcome: Outcome | None = None
    # Mid-trial reward requests queued this frame, handed to the dispenser by
    # the engine after the next flip — the same queue-then-drain shape as
    # pending_flip_events, and for the same reason: a phase never touches
    # hardware.
    pending_reward_requests: list[RewardRequest] = field(default_factory=list)
    # Set by the engine at the start of every trial: True only when the
    # session's task declared ``mid_trial_reward`` and a dispenser is wired to
    # take the requests. False makes request_reward raise.
    accepts_reward_requests: bool = False
    # One display frame, in seconds, at the session's measured refresh rate:
    # the unit time_up counts in. Set by the engine at the start of every
    # trial, from its frame monitor (which every session wires) or, in an
    # engine built without one, from the display's own ``frame_period_s``
    # (FakeDisplay and SimulatedDisplay report one). None only on a context
    # nothing has set it on — a phase stepped by hand in a test, with no
    # engine — where time_up refuses to count (3.0; 2.5 to 2.x fell back to
    # ``dt`` with a DeprecationWarning). Set it yourself when stepping by hand.
    frame_period_s: float | None = None
    # What end_undrawn was handed during the current on_frame call, or None.
    # The engine clears it before every on_frame and reads it after: it is
    # how a phase says "this frame is not mine, do not flip it" without
    # changing what on_frame returns. Not part of the constructor, and not
    # for phases to touch except through end_undrawn.
    _undrawn_then: Any = field(default=None, init=False, repr=False, compare=False)
    # Set by the engine, never by a phase. ``_frames_flipped`` is how many of
    # this trial's frames have been flipped, None on a context no engine is
    # running (a phase stepped by hand). ``_first_flip_t`` is the time the
    # trial's first flip returned, None until it has. time_up counts the
    # trial's first timed phase from that flip; frame_dt gives a stimulus
    # zero on the first frame it is drawn on.
    _frames_flipped: int | None = field(default=None, init=False, repr=False, compare=False)
    _first_flip_t: float | None = field(default=None, init=False, repr=False, compare=False)
    _last_flip_t: float | None = field(default=None, init=False, repr=False, compare=False)
    _flip_callbacks: list[Callable[[float], None]] = field(
        default_factory=list, init=False, repr=False, compare=False
    )
    _stimulus_frame: dict[str, int] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )

    def frame_dt(self, key: str) -> float:
        """How far to advance stimulus ``key`` before drawing it on this
        frame: 0 on the first frame it is drawn on, so what the first flip
        shows is its starting state, and ``dt`` (the measured length of the
        frame before) on each frame that directly follows one it was drawn on.

        A stimulus that was off the screen for a frame or more is not advanced
        across the gap. Call it once per frame per stimulus, just before
        ``update``; ``task.phases._draw.draw_stimuli`` does. On a context no
        engine is running it returns ``dt``, as phases stepped by hand always
        got.
        """
        frame = self._frames_flipped
        if frame is None:
            return self.dt
        last = self._stimulus_frame.get(key)
        self._stimulus_frame[key] = frame
        return self.dt if last is not None and last == frame - 1 else 0.0

    # Where ctx.publish_value sends a live value: set by the session runner
    # when a live monitor takes them (live_monitor/trial_state.py), None
    # otherwise, and then publish_value does nothing. A plain callable, so the
    # core layer knows nothing of the monitor.
    value_sink: Callable[[str, float], None] | None = field(default=None, repr=False, compare=False)

    def publish_value(self, name: str, value: float) -> None:
        """Show a live value on the live monitor's Trial view: the readout a
        subject is adjusting (``TrialPlan.readout``, by its ``name``) or a
        count a phase keeps (flicker alternations). Call it whenever the value
        changes, even on every frame: it costs a dictionary write, the page is
        sent at most ten values a second and the last one at the trial's end.
        Never blocks, never raises for the monitor, and does nothing in a
        session without a live monitor. Not recorded: put the value on
        ``ctx.record`` too if it is a measurement."""
        sink = self.value_sink
        if sink is not None:
            sink(name, value)

    def time_up(self, since: float, duration_s: float) -> bool:
        """Has a duration that started at ``since`` run out — counted in
        whole frames, to the nearest one? Ask it at the top of ``on_frame``,
        **before drawing anything**, and when it says True end the phase with
        ``return ctx.end_undrawn(then)``: the phase is then on screen for
        exactly ``duration_s``, rounded to the nearest frame (half a frame
        up), and not one frame longer.

        A duration that starts before the trial's first flip (the first
        timed phase of a trial) is counted from that flip, not from ``since``:
        the trial begins at an arbitrary moment in the refresh cycle, and the
        wait for the first refresh is not time on screen.

        ``since`` is a time on this context's clock: the moment the timed
        thing could first be drawn. For a phase timing itself, that is
        ``ctx.clock.now()`` read in ``on_enter`` — which the engine calls
        right after the flip before the phase's first frame. For a duration
        timed from an earlier flip, it is that flip's stamped event time,
        ``ctx.record["t_<event>"]`` (LandingSample times its dwell from
        RESPONSE_ONSET, the flip just before its own first frame).

        The frames since ``since`` are counted by the clock, not by calls:
        the time since it in frame periods, rounded to a whole frame. So a
        flip more than half a frame late — a dropped frame — counts as the
        frames it took, and the phase still ends on time, one frame shorter.
        The duration in frames is ``config.models.whole_frames``, the
        rounding ``Duration.n_frames`` uses. docs/architecture.md §2.3 has
        the rule and the reasoning.

        Raises ValueError for a duration that is not a finite number of
        seconds >= 0, a ``since`` later than now (a time that has not
        happened cannot be what a duration started from), and a
        ``frame_period_s`` that is not a positive number, and a context whose
        ``frame_period_s`` is None: the engine sets it on every trial, so None
        means a phase stepped by hand, which must set it to the frame period
        itself. From 2.5 until 3.0 it fell back to ``dt`` — the length of the
        last frame — with a DeprecationWarning; 3.0 removed the fallback.
        """
        period = self.frame_period_s
        if period is None:
            raise ValueError(
                "time_up counts in frames, and this context has no frame_period_s: the engine "
                "sets it on every trial it runs, so this is a phase stepped by hand. Set "
                "ctx.frame_period_s to the frame period in seconds (1 / refresh rate) before "
                "stepping it. alhazen 3.0 removed the fallback to ctx.dt, the length of the "
                "last frame"
            )
        if not (math.isfinite(period) and period > 0):
            raise ValueError(
                f"time_up counts in frames, and this context's frame_period_s is {period!r}; "
                f"it must be a frame period in seconds > 0 (the engine sets it from the "
                f"measured refresh rate)"
            )
        if not (math.isfinite(duration_s) and duration_s >= 0):
            raise ValueError(
                f"time_up was asked about a duration of {duration_s!r} s; a duration is a "
                f"finite number of seconds >= 0"
            )
        now = self.clock.now()
        elapsed = now - since
        if elapsed < 0:
            raise ValueError(
                f"time_up was given since={since!r}, which is {-elapsed:.6f} s after now on this "
                f"context's clock; pass the time the duration started (ctx.clock.now() read in "
                f"on_enter, or a flip-stamped event's time from ctx.record)"
            )
        # Whole frames since `since`: rounded, so a stamp a little early or
        # late — a real clock's jitter, a measured rate a hair off nominal —
        # still counts as the frame it is, and only a flip more than half a
        # frame late counts as two.
        if self._frames_flipped is not None and (
            self._first_flip_t is None or since < self._first_flip_t
        ):
            # A duration that started before the trial's first flip: the
            # first timed phase, whose on_enter ran at whatever moment in the
            # refresh cycle the trial began. The time from then to the first
            # flip is anything from nothing to a whole frame (longer, when
            # the first frame is slow to draw), so counting from ``since``
            # showed the phase N frames on some trials and N+1 on others. Its
            # frames are counted from the first flip instead: none before it,
            # and one more for every frame period after it.
            if self._first_flip_t is None:
                frames_shown = 0
            else:
                frames_shown = 1 + math.floor((now - self._first_flip_t) / period + 0.5)
        else:
            frames_shown = math.floor(elapsed / period + 0.5)
        return frames_shown >= whole_frames(duration_s, period)

    def end_undrawn(self, then: str | Outcome) -> str | Outcome:
        """End the phase now, without showing this frame: ``return
        ctx.end_undrawn(then)`` from ``on_frame``, before drawing anything,
        when ``time_up`` says the phase's time is up.

        ``then`` is what the phase would have returned — ``PhaseAction.ADVANCE``
        or an Outcome — and comes back unchanged, so what ``on_frame``
        returns is what it always returned; the context is what tells the
        engine not to flip. The engine then hands this same frame, with its
        inputs, to the next phase (or, for an Outcome, to the closing phase;
        with none, shows it empty — the flip on which the stimulus goes off —
        and blanks the display). Anything the phase queued on this frame
        (events, reward requests) goes out on that next flip.

        Raises TypeError for anything but ADVANCE or an Outcome: CONTINUE
        would not end anything, and the engine would have no frame to flip.
        The engine raises TypeError too when ``on_frame`` then returns
        something other than what this returned.
        """
        if not (then == PhaseAction.ADVANCE or isinstance(then, Outcome)):
            raise TypeError(
                f"end_undrawn ends the phase, so it takes PhaseAction.ADVANCE or an Outcome; got "
                f"{then!r}"
            )
        self._undrawn_then = then
        return then

    def on_next_flip(self, callback: Callable[[float], None]) -> None:
        """Have ``callback(t)`` called once, right after the next flip, with
        that flip's time: the session clock read when ``flip()`` returned,
        the stamp every event of that flip carries. For a phase that records
        a time rather than emitting an event, such as how long it was on
        screen (first flip to the flip that replaced it). A frame that ends
        undrawn is not flipped, so the callback waits for the flip of
        whatever is drawn on it next. Called after frame QA and before the
        frame's events are emitted; it must only compute and write to
        ``ctx.record``."""
        self._flip_callbacks.append(callback)

    def emit_on_flip(self, name: str, payload: dict | None = None) -> None:
        """Queue an event to be emitted right after the next flip, stamped
        with the flip's time — the photon-honest timestamp for anything
        visual. The engine drains this queue; phases never emit directly."""
        self.pending_flip_events.append((name, payload or {}))

    def request_reward(self, pulses: RewardPulses, reason: str) -> None:
        """Ask for a juice drop now, mid-trial — from a phase's ``on_frame``
        (or ``on_enter``).

        Only queues. After the next flip the engine hands the request to the
        session's reward dispenser, whose worker thread delivers it without
        blocking the frame loop, and emits REWARD stamped with that flip and
        carrying ``{pulses, reason, frame}``. REWARD_DELIVERED or
        REWARD_FAILED follows when the pump is done — or REWARD_CANCELLED,
        when the experimenter's manual reward overrode the queue before the
        drop reached the valve. ``reason`` is the task's own label
        ("pursuit_hold", "end_bonus") and comes back on every one of those
        events.

        Raises RewardRequestError when the task never declared
        ``mid_trial_reward = True`` — never ignored, because a task that
        believes it is paying and a subject who is not is a silent training
        failure — and for a request that could not open the valve.
        """
        if not self.accepts_reward_requests:
            raise RewardRequestError(
                f"a phase requested a mid-trial reward ({reason!r}), but this session's task "
                f"does not declare `mid_trial_reward = True`. Declare it on the Task class "
                f"(next to `reward`) so the session is built with a reward worker — and "
                f"refused on a rig that has no dispenser."
            )
        if not isinstance(pulses, RewardPulses):
            raise RewardRequestError(
                f"request_reward takes a RewardPulses, got {type(pulses).__name__} ({pulses!r})"
            )
        if pulses.n_pulses < 1 or pulses.pulse_ms < 1:
            # A zero-pulse request would be logged as a drop the valve never
            # opened for. Refused here, where the task's arithmetic went
            # wrong, rather than recorded as a REWARD that delivered nothing.
            raise RewardRequestError(
                f"request_reward({pulses!r}) delivers nothing: n_pulses and pulse_ms must be >= 1"
            )
        if not isinstance(reason, str) or not reason:
            raise RewardRequestError(
                f"request_reward needs a non-empty reason string, got {reason!r}: it is "
                f"what tells the drops apart in events.csv"
            )
        self.pending_reward_requests.append(
            RewardRequest(pulses=pulses, reason=reason, requested_t=self.clock.now())
        )
