"""Typed task events and the synchronous event bus.

Events are *names*, not a closed enum: the framework
reserves lifecycle names, and an experiment declares its own in an
`EventSchema`. Declaration — rather than free strings at emit time — is what
lets a rig config's sync-line map and an analysis pipeline be validated
against the full event vocabulary before a session ever runs, and what turns
an emit-time typo into a loud error instead of a silently absent TTL pulse.

Subscriber errors deliberately propagate out of ``emit``: a broken sync line
or a failing recorder must abort loudly, never drop marks silently.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

# Lifecycle events the framework itself emits. PAUSED/RESUMED are session
# control marks; REWARD covers both task-earned and manual deliveries
# (payload distinguishes them); REWARD_FAILED marks a delivery the hardware
# refused — its own event, not a REWARD with a flag, because the two mean
# opposite things to anything reading the record afterwards.
RESERVED_EVENTS = frozenset(
    {
        "TRIAL_START",
        "TRIAL_END",
        "REWARD",
        "REWARD_FAILED",
        # A mid-trial reward (TrialContext.request_reward) finished delivering.
        # Its REWARD was emitted when the drop was commanded, because that is
        # the frame an analysis masks around; the pulse train runs on a worker
        # thread and ends frames later, so its end is its own event, carrying
        # the same {pulses, reason, frame} as the REWARD it completes.
        # End-of-trial and manual deliveries have no such event: they run on
        # the session thread and their REWARD is emitted after the pump is done.
        "REWARD_DELIVERED",
        # A mid-trial reward that was commanded — its REWARD is in the record —
        # and then never delivered, because a manual reward overrode the queue
        # before it reached the valve (devices/reward.py). Carries the REWARD's
        # {pulses, reason, frame} and cancelled_by: "manual". Its own end
        # event, never a REWARD_FAILED: the pump did not fail, and
        # REWARD_FAILED sends the session to the pump-failure pause.
        # Also any reward the latched queue refused or cancelled after an
        # uncertain fault (cancelled_by: "reward line faulted"): a mid-trial
        # drop, an end-of-trial pay, a manual or calibration-target reward.
        # The hardware was never asked for it.
        # Also a reward that was asked for and delivers nothing
        # (cancelled_by: "zero_width"): the pump was never asked.
        "REWARD_CANCELLED",
        # The reward queue latched: a delivery failed after it may have
        # started, so the line's state is unknown and every further reward is
        # refused (devices/reward.py, QueuedReward.latched). Emitted once per
        # latch, when the session first sees it, with the fault in words.
        "REWARD_FAULT_LATCHED",
        # The operator reset that latch from the pause menu, after inspecting
        # the valve and the line. Carries the fault that had set it.
        "REWARD_FAULT_RESET",
        "PAUSED",
        "RESUMED",
        # What a sync output worker wrote to the lines (sync.output: worker,
        # devices/sync.py): one row per output, with the session-clock time
        # of its rise and fall. Emitted after the write, so its own ``t`` is
        # when the row was made, not when the line changed.
        "SYNC_OUTPUT",
        # What the analog event output did with a pulse it was asked for
        # (devices/analog_events.py): one row per request, played or not,
        # with its status and the session-clock times of the request, the
        # write and its end. Its own ``t`` is when the row was made.
        "ANALOG_EVENT_OUTPUT",
        # A curriculum moved the subject between stages. Reserved rather than
        # experiment-declared because the framework emits it, and because an
        # analysis of training data needs one name for it across every task.
        "STAGE_CHANGED",
        # A completed trial that earned nothing, on a session that has a
        # reward policy. Its own event rather than the absence of REWARD:
        # "no juice" is a fact about the trial that a subject experienced and
        # an analysis wants to count, and inferring it from a missing event is
        # indistinguishable from an event that failed to be written.
        "NO_REWARD",
        # The eye tracker's procedures, between trials: a calibration, a
        # validation of it against a target grid, a drift correction. Their
        # payloads carry the outcome (session/eyetracker.py), so an analysis
        # can tell which trials sit between which calibration and how good it
        # was — the error figures are otherwise only in the log.
        "CALIBRATION",
        # What was decided at the calibration request before trial 1
        # (session/startup_calibration.py): calibrated, reused previous,
        # accepted with unknown outcome, or cancelled — with what was known
        # about the previous calibration when the choice was made.
        "CALIBRATION_CHOICE",
        "VALIDATION",
        "DRIFT_CORRECTION",
        # Trial feedback was shown (task/phases TrialFeedback): the flip that
        # recoloured the fixation point, with ``success`` in the payload. On
        # the record so an analysis can see what the subject was told, and on
        # the bus so the session — never the phase, which touches no hardware
        # — can sound the beep that goes with it.
        "FEEDBACK",
        # The feedback tone was asked for (session/feedback.py). ``t`` is the
        # session clock just before the sound backend's play() was called:
        # a software request time, said so in the payload (``onset``), not
        # when the sound left the speaker. Only on a session that played one.
        "FEEDBACK_TONE",
        # An eye-tracker setting changed during the session, from the
        # live monitor (session/eyetracker.py), with ``setting``, ``value`` and
        # ``previous`` in the payload. On the record because a setting such as
        # the TRACKPixx3's expected iris size changes what the tracker measures
        # from that moment on, and an analysis has to be able to see where.
        # Settings: iris_size_px, led_intensity, pupil_threshold (0 = automatic).
        "TRACKER_SETTING",
        # The calibration routine the operator chose on the live monitor
        # (session/eyetracker.py): ``advance`` ("manual" or "auto") and
        # ``previous``. From here on targets are accepted the other way.
        "CALIBRATION_ROUTINE",
        # A command from the live monitor's buttons, as the session took it
        # off the queue (session/operator_commands.py): ``name``,
        # ``request_id``, ``source`` ("live_monitor"), ``result`` (applied,
        # refused, failed or discarded) and a ``note``. On the record because
        # a pause, a skipped trial or a reward that came from the browser must
        # be told apart afterwards from one nobody asked for, and a click the
        # session discarded from one it acted on. A command key read at the
        # rig (``source`` "keyboard") and a pause a fault opened ("fault")
        # are recorded the same way, with ``timing: software_record``: their
        # ``t`` is when the session recorded them, not when a key went down.
        "OPERATOR_COMMAND",
        # A quit key asked first (session/pause.py QuitConfirmation): ``where``
        # it was pressed, whether a second ESC confirmed it (``quit``), and the
        # ``key`` that answered. On the record so a session that ended on a
        # quit shows it was confirmed, and one that went on shows the quit was
        # taken back.
        "QUIT_CONFIRMATION",
        # A tracker message was longer than the tracker takes and was cut
        # short in the recording (devices/eyetracker/messages.py): ``event``
        # (the event the message reported), ``length`` and ``limit`` in
        # characters. Only a message a task's callable made while the
        # session ran gets here; a fixed string too long is refused when the
        # session is built. On the record because the recording's own text
        # for that event is not the text the task wrote.
        "TRACKER_MESSAGE_TRUNCATED",
        # The hardware-latched event word of one flip (devices/visual_trigger
        # .py): ``word``, the ``events`` in it, ``trial_mod`` (the trial index
        # as the word carries it) and ``latch``. ``t`` is the session clock
        # read after flip() returned, like the events it marks; the word's own
        # time is in the recording that sampled the lines. ``lead_ms`` is how
        # long before that the word was handed to the device, and ``suspect``
        # is set when a whole frame may have passed in between.
        "VISUAL_TRIGGER",
        # A mapped event that got no valid word, mid-session: ``event``,
        # ``trial`` and ``why`` (emitted off a flip, or announced in a word
        # and then not emitted). The session carries on; session.json's
        # ``visual_trigger.missing`` counts them.
        "VISUAL_TRIGGER_MISSING",
        # The photodiode patch flashed for an armed event that has no flip of
        # its own (TRIAL_START): ``events``, and ``marks``, which says the
        # flash is the first flip after them. A flash for an event queued on
        # a flip needs no such row: the event is the row.
        "PHOTODIODE_FLASH",
        # What the external recorder reported, read between trials, when it
        # differs from what it reported before (devices/recording.py): it
        # stopped saving, it is writing another run or file, or it stopped
        # answering. Carries the status: ``state``, ``verified``, ``run_name``,
        # ``gate``, ``trigger``, ``reason``. Only on a rig that set
        # ``recording.verify``; the session carries on.
        "RECORDING_STATUS",
    }
)

_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")


class EventSchema:
    """The full event vocabulary of one experiment: reserved + declared."""

    def __init__(self, declared: tuple[str, ...] | list[str] = ()) -> None:
        for name in declared:
            if not _NAME_RE.match(name):
                raise ValueError(
                    f"event name {name!r} must be UPPER_SNAKE_CASE (it becomes a column "
                    f"value, a tracker message, and a sync-line key)"
                )
            if name in RESERVED_EVENTS:
                raise ValueError(f"event name {name!r} is reserved by alhazen")
        if len(set(declared)) != len(tuple(declared)):
            raise ValueError("duplicate event names declared")
        self.declared = frozenset(declared)
        self.all_names = self.declared | RESERVED_EVENTS

    def validate(self, name: str) -> str:
        if name not in self.all_names:
            raise ValueError(
                f"event {name!r} was never declared — declare it in the task's EventSchema "
                f"(declared: {sorted(self.declared)})"
            )
        return name


@dataclass(frozen=True)
class Event:
    name: str
    t: float  # seconds on the session clock
    trial_index: int
    payload: dict = field(default_factory=dict)


class EventBus:
    def __init__(self) -> None:
        self._subscribers: list[Callable[[Event], None]] = []

    def subscribe(self, fn: Callable[[Event], None]) -> None:
        self._subscribers.append(fn)

    def emit(self, event: Event) -> None:
        # No try/except: a subscriber that raises aborts the trial loudly.
        for fn in self._subscribers:
            fn(event)
