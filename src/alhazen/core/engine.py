"""TrialEngine: the single per-frame loop that drives one trial end to end.

Once per displayed frame: poll experimenter commands, run health checks
(a device that stopped aborts the trial — unless it stopped during the
closing phase, after the measurement, when it is only flagged), snapshot
inputs into the context, let the current phase draw and decide, draw
the rig's overlay, flip, stamp the flip on the session clock, feed frame QA
(which, at the trial's end, may recycle a trial whose display dropped too many
frames), then emit whatever events that frame queued — stamped with the flip's own
time, because a visual event's timestamp must correspond to the frame that
actually showed it, not to the Python call that requested it. Those
timestamps are what let analysis line up behavior with device recordings
afterwards. A phase's mid-trial reward requests are handed to the dispenser
at that same moment, so their REWARD events carry the same flip.

Both system faults the engine can see — a failed health check and a frame-QA
recycle — are written onto the row as its ``fault`` (core/trial.py NO_FAULT),
and what a failed health check said about it as its ``fault_detail``.
What a fault then costs, pays and counts is the runner's business.

A phase of d seconds is on screen for d, to the nearest frame. A timed phase
asks ``ctx.time_up`` at the top of ``on_frame``, before drawing, and when its
time is up ends through ``ctx.end_undrawn``: the engine then does not flip
that frame — nothing new is on it — and the next phase is entered and draws
it, with the frame's commands, health checks and inputs already taken. An
Outcome ended that way hands the frame to the closing phase, or, with none,
is shown as an empty frame (the flip that takes the stimulus off) before the
usual blank. The engine hands phases the frame period they count in
(``ctx.frame_period_s``) at the start of every trial. docs/architecture.md
§2.3 has the rule, the rounding and why.

The engine is the only code that touches the display, the command source,
and the bus. Phases stay dumb (core/trial.py). Device-specific side effects
(tracker messages, reward hardware) attach through the bus and the injected
hooks, so this module needs no devices to run — which is why every test and
every simulated session can drive it as-is.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from alhazen.core.clock import Clock
from alhazen.core.commands import (
    LOCAL_SOURCE,
    Command,
    CommandSource,
    paused_only_refusal,
    refuse_command_keys,
)
from alhazen.core.events import Event, EventBus, EventSchema
from alhazen.core.trial import (
    ABORTED,
    CANCELLED_BY_LINE_FAULT,
    DROPPED_FRAMES,
    FAULT_DROPPED_FRAMES,
    NO_FAULT,
    PAUSED,
    HealthFault,
    InputFrame,
    Outcome,
    Phase,
    PhaseAction,
    RewardCompletion,
    RewardRequest,
    TrialContext,
    lost_to_fault,
)
from alhazen.display.backend import DisplayBackend
from alhazen.display.frames import FrameMonitor
from alhazen.errors import RewardLatchedError, RewardUncertainError

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class UpcomingFlip:
    """What the flip about to happen carries, for a :class:`FlipMarker`.

    ``events`` are the names stamped with this flip: what phases queued
    with ``emit_on_flip``, and REWARD for a mid-trial request. Always empty
    on a ``blank`` flip, which emits nothing. ``earlier``
    are names this trial emitted with no flip of their own since its last
    flip (TRIAL_START before the first frame): this flip is the first after
    them, not theirs. ``blank`` is the flip that takes the trial's last
    frame off.
    """

    trial_index: int
    events: tuple[str, ...] = ()
    earlier: tuple[str, ...] = ()
    blank: bool = False


class FlipMarker(Protocol):
    """Something that marks flips for an instrument: the photodiode patch,
    the hardware-latched event word. Rig-owned; a task never sees one."""

    def before_flip(self, flip: UpcomingFlip) -> None:
        """Draw or arm for the flip about to happen."""

    def after_flip(self, t: float) -> Iterable[tuple[str, dict]]:
        """Events to record for the flip that returned at ``t`` (the session
        clock read after ``flip()`` returned: not a hardware time)."""

    def flip_done(self) -> None:
        """That flip's own events have all been emitted."""


class QuitRequested(Exception):
    """Raised mid-trial on the QUIT command. The trial's cleanup has already
    run by the time this propagates; the session runner catches it to stop
    serving trials and fall through to teardown (data is saved)."""


@dataclass(frozen=True)
class TrialResult:
    outcome: Outcome
    record: dict[str, Any]
    # The outcome the subject's own response ended the trial as, when frame
    # QA then recycled it into DROPPED_FRAMES; None on every other trial. The
    # Outcome object rather than only its name (the record keeps the name as
    # `outcome_before_frame_qa`): the runner needs its `completed` flag to
    # decide NO_REWARD, and it has no outcome set to look a name up in.
    outcome_before_frame_qa: Outcome | None = None

    @property
    def response_outcome(self) -> Outcome:
        """What the subject's response earned, whatever the display did.

        Two questions share a trial and can get different answers. Whether
        the measurement is kept — and so whether the condition is served
        again — follows ``outcome``, which frame QA may have replaced with
        DROPPED_FRAMES. What the subject was told and what they are paid
        follow this: a display fault is not something the subject did, and
        must never cost them a reward they earned. Identical to ``outcome``
        on every trial frame QA left alone, including PAUSED and ABORTED.
        """
        if self.outcome_before_frame_qa is not None:
            return self.outcome_before_frame_qa
        return self.outcome

    @property
    def lost_to_fault(self) -> str | None:
        """The system fault this trial's measurement was lost to —
        ``"dropped_frames"`` or ``"tracker_stopped"`` — or None.

        Not always what the row's ``fault`` column says: a tracker that
        stopped during the closing phase is flagged there, but the trial kept
        its outcome, so nothing was lost and this is None. Derived from the
        outcome and the record by ``core.trial.lost_to_fault`` rather than
        stored, so the session and an analysis reading trials.csv apply one
        rule.
        """
        return lost_to_fault(self.outcome.name, self.record)


class RewardRequestSink(Protocol):
    """Where the engine hands mid-trial reward requests, and hears back how
    they ended.

    The engine sees only this, never a device — the same narrow-hook rule as
    ``on_manual_reward``. The session's implementation is
    ``devices.reward.QueuedReward``, which delivers on a worker thread, so
    nothing the engine calls on it inside a trial waits for the pump.
    """

    def submit(self, request: RewardRequest) -> int:
        """Queue a delivery and return at once, with how many deliveries were
        already ahead of it (running or queued)."""
        ...

    def completed(self) -> list[RewardCompletion]:
        """Every completion reported since the last call, oldest first.
        Never blocks."""
        ...

    def wait_idle(self) -> None:
        """Block until nothing is running or queued."""
        ...


class RewardCompletionSource(Protocol):
    """A reward worker's finished deliveries, for an engine that reports
    them: the part of ``RewardRequestSink`` that does not submit."""

    def completed(self) -> list[RewardCompletion]: ...

    def wait_idle(self) -> None: ...


def _note_request_id(record: dict[str, Any], request_id: str | None) -> None:
    """Add a delivery's id to the trial row's ``reward_request_ids``."""
    if not request_id:
        return
    known = record.get("reward_request_ids")
    ids = known.split(";") if isinstance(known, str) and known else []
    if request_id not in ids:
        record["reward_request_ids"] = ";".join([*ids, request_id])


def _null_inputs() -> InputFrame:
    return InputFrame()


def _is_interrupted(outcome: Outcome | None) -> bool:
    """Did the trial stop rather than end?

    PAUSED and ABORTED are not trial results — one is an experimenter
    stopping the session, the other the experimenter's skip or a device that
    stopped mid-trial — so nothing that closes a trial out runs on them.
    Showing a subject a red fixation point because somebody pressed P would
    be telling them they failed a trial they were still in the middle of.
    """
    # Compared by name against the reserved constants, as lost_to_fault does:
    # an Outcome is a value, so an equal one built elsewhere (read back from a
    # row, say) is the same outcome, and a typo in a literal would match none.
    return outcome is not None and outcome.name in (PAUSED.name, ABORTED.name)


def _write_fault(ctx: TrialContext, failed: HealthFault) -> None:
    """Put a failed health check on the row: its reason as ``fault``, and
    what the device said about it as ``fault_detail``.

    The detail is written only when there is one, like every column the
    engine writes only where it means something (``abort_reason``,
    ``frame_qa_reason``); ``fault`` itself is on every row already
    (run_trial), so this only ever overwrites it.
    """
    ctx.record["fault"] = failed.reason
    if failed.detail:
        ctx.record["fault_detail"] = failed.detail


class TrialEngine:
    def __init__(
        self,
        display: DisplayBackend,
        clock: Clock,
        bus: EventBus,
        schema: EventSchema,
        commands: CommandSource,
        frame_monitor: FrameMonitor | None = None,
        input_provider: Callable[[], InputFrame] | None = None,
        health_checks: tuple[Callable[[], HealthFault | None], ...] = (),
        on_manual_reward: Callable[[], None] | None = None,
        manual_reward_payload: dict[str, Any] | None = None,
        overlay: Callable[[TrialContext], None] | None = None,
        on_session_command: Callable[[Command], None] | None = None,
        on_frame_input: Callable[[int, int, float, InputFrame], None] | None = None,
        on_trial_end: Callable[[int, float], None] | None = None,
        reward_requests: RewardRequestSink | None = None,
        flip_markers: Sequence[FlipMarker] = (),
        queue_manual_reward: Callable[[], Any] | None = None,
        reward_worker: RewardCompletionSource | None = None,
        timestamped_keyboard: bool = False,
    ) -> None:
        self._display = display
        self._clock = clock
        self._bus = bus
        self._schema = schema
        self._commands = commands
        self._timestamped_keyboard = timestamped_keyboard
        self._frame_monitor = frame_monitor
        self._input_provider = input_provider or _null_inputs
        # Health checks run every frame, not once at trial start: a trial
        # that believes a device is still recording when it is not would
        # silently produce data with holes and no record of why. A check
        # returns None when healthy, and otherwise a HealthFault — the reason
        # and what the device said about it. (The 1.5.0 shape, a bare reason
        # string, is refused since 2.0; see _failed_health_check.)
        # A check that fails is a system fault — a device
        # stopped, which is never the subject's doing — so its reason is also
        # the row's `fault`, and its detail the row's `fault_detail`; during
        # the closing phase it flags the row without ending the trial
        # (_run_phase). Every frame means cheap: a check that asked its
        # device something on every call would cost a round trip per frame.
        self._health_checks = tuple(health_checks)
        self._on_manual_reward = on_manual_reward
        self._manual_reward_payload = dict(manual_reward_payload or {})
        # A rig-owned drawable the task knows nothing about (today: the
        # photodiode patch). It draws after the phase and before the flip, so
        # it can see what this frame queued — which is what lets the patch
        # mark the exact flip an event's timestamp refers to.
        self._overlay = overlay
        # What marks a flip outside the task's own drawing: the photodiode
        # patch, the hardware-latched event word (FlipMarker). Told what each
        # flip is about to carry before it, and asked for what to record
        # after it. The blank flip that ends a trial is theirs too.
        self._flip_markers = tuple(flip_markers)
        # Event names this trial emitted with no flip of their own since its
        # last flip (TRIAL_START): the next flip is the first after them.
        self._since_last_flip: list[str] = []
        # Commands the engine has no opinion about — today, the training
        # stage keys. Passed straight through so the engine stays ignorant
        # of what a curriculum is; the runner decides what they mean and
        # when they take effect.
        self._on_session_command = on_session_command
        # Told of every command a poll produced, as it is taken
        # (``observe_commands``); None until somebody asks.
        self._command_observer: Callable[[Command, str, bool], None] | None = None
        self._on_frame_input = on_frame_input
        # Told once per trial, (trial_index, t), right after the flip that
        # takes the trial's last frame off: whoever batches what
        # on_frame_input gave it (the live monitor's gaze) hands the rest on
        # here instead of holding it through the inter-trial interval.
        self._on_trial_end = on_trial_end
        # Where ctx.request_reward's requests go. None unless the task
        # declared mid_trial_reward (the builder refuses such a task on a rig
        # with no dispenser); with None, a request is a loud error at the call.
        self._reward_requests = reward_requests
        # The manual key without the wait: queues one manual reward on the
        # session's reward worker and returns (QueuedReward.submit_manual).
        # Its end comes back through `reward_worker`'s completions, as a
        # drop's does. With None the key calls `on_manual_reward` and waits
        # for the pump, as an engine built without a worker always has.
        self._queue_manual_reward = queue_manual_reward
        # Whose completions this engine reports: the request sink's for a
        # mid-trial task, and the same worker for any session whose manual
        # key queues.
        self._reward_worker: RewardCompletionSource | None = (
            reward_worker if reward_worker is not None else reward_requests
        )
        # Manual rewards that failed at the pump during the trial now
        # running, for the runner's pump-failure pause. Reset per trial.
        self.manual_reward_failures = 0
        self._frame_index = 0
        # The frame period timed phases count in (ctx.frame_period_s). The
        # frame monitor's is the session's measured refresh rate — the rate
        # every Duration was resolved against and frame QA judges by — so it
        # wins. An engine built without one (a test, an experiment's own
        # harness) takes the display's, when the display reports one:
        # FakeDisplay and SimulatedDisplay do; the attribute is optional on
        # the DisplayBackend protocol, read like a phase's `must_be_last`,
        # so a backend written before it existed still satisfies the
        # protocol. With neither, a timed phase's TrialContext.time_up
        # refuses to count (3.0; 2.5 to 2.x fell back to ctx.dt and warned).
        self._frame_period_s: float | None = (
            frame_monitor.expected_s
            if frame_monitor is not None
            else getattr(display, "frame_period_s", None)
        )

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    def run_trial(self, ctx: TrialContext, phases: list[Phase]) -> TrialResult:
        # A phase that declares it must be last — trial feedback, which must
        # never be on screen while something is still being measured — is
        # refused anywhere else, before a frame is drawn. A programming error
        # in the task, met while writing it rather than with a subject in
        # the chair and a coloured fixation point over the measurement.
        #
        # Checked before anything else is touched: in particular before frame
        # QA is told a trial has started, which would leave it mid-trial for
        # a trial that never ran a frame.
        #
        # Read with getattr, not through the Phase protocol: `must_be_last` is
        # optional, and a protocol attribute is one every phase — downstream
        # ones included — would have to declare.
        for index, phase in enumerate(phases):
            if getattr(phase, "must_be_last", False) and index != len(phases) - 1:
                raise RuntimeError(
                    f"phase {getattr(phase, 'name', phase)!r} must be the trial's last phase, "
                    f"but {len(phases) - 1 - index} phase(s) follow it. Feedback is shown "
                    f"only after everything has been measured."
                )
        # A response key that is also an experimenter command key is refused
        # here too, before a frame: the command poll would take the press.
        refuse_command_keys(self._commands, phases, timestamped_keyboard=self._timestamped_keyboard)

        self._frame_index = 0
        # "none" from the start, overwritten only when a fault happens: every
        # row carries the column, and a clean trial says so with a value, not
        # an empty cell (core/trial.py NO_FAULT).
        ctx.record["fault"] = NO_FAULT
        if self._frame_monitor is not None:
            self._frame_monitor.start_trial(ctx.trial_index)
            if self._frame_monitor.marks_trials:
                # Zero from the start, not created on the first drop: a clean
                # trial must write 0, because an empty cell reads back as
                # NaN, and NaN is what made a column mean overstate drops by
                # a third and `astype(int)` raise on the rig's own data.
                ctx.record["n_dropped_frames"] = 0
                ctx.record["n_missed_refreshes"] = 0
                ctx.record["longest_frame_interval_s"] = 0.0
        ctx._frames_flipped = 0
        ctx._first_flip_t = None
        ctx._last_flip_t = None
        ctx._stimulus_frame.clear()
        ctx.accepts_reward_requests = self._reward_requests is not None
        self.manual_reward_failures = 0
        # The unit every timed phase counts in. Overwrites a value the caller
        # put on the context: the engine knows the display it flips, and a
        # phase timed against another rate would end on the wrong frame. Left
        # alone when the engine knows none (see __init__).
        if self._frame_period_s is not None:
            ctx.frame_period_s = self._frame_period_s
        if self._reward_requests is not None:
            # Zero from the start, like n_dropped_frames and for the same
            # reason: a trial that asked for no drops must write 0, not leave
            # an empty cell that reads back as NaN.
            ctx.record["n_mid_trial_rewards"] = 0
            ctx.record["n_mid_trial_reward_failures"] = 0
            ctx.record["n_mid_trial_rewards_cancelled"] = 0

        # TRIAL_START is emitted immediately — not on a flip — because it is
        # not a visual event: nothing has been drawn yet, and downstream
        # alignment needs a trial-start mark that precedes every other event
        # in the trial without exception.
        self._since_last_flip.clear()
        self._emit(ctx, "TRIAL_START", dict(ctx.params))

        # A phase that must be last is the trial's CLOSING phase, and a
        # closing phase runs whatever the trial ended as. Held out of the
        # loop below for that reason: the loop stops at the first phase that
        # returns an Outcome, so a trial that ended early — a fixation break,
        # a saccade that never came — would otherwise never reach it.
        #
        # That is exactly the trial a subject most needs to hear about, and
        # it was unreachable: feedback fired on every completed trial and on
        # none of the failures. There is no way for a task to work around it
        # either, because the only way to keep a procedural phase from ending
        # the trial is to have it ADVANCE, which lets a broken fixation fall
        # through into the phase that measures the response.
        closing = phases[-1] if phases and getattr(phases[-1], "must_be_last", False) else None
        body = phases[:-1] if closing is not None else phases

        outcome: Outcome | None = None
        # True while a frame is open that no phase has drawn: the last phase
        # ended through ctx.end_undrawn, so the frame it found its time up on
        # was not flipped, and whatever runs next draws it (§2.3).
        undrawn = False
        for phase in body:
            # QuitRequested propagates straight out (its message/cleanup
            # happened at the raise site); any other exception propagates
            # too — a bug or hardware fault mid-trial must surface, not be
            # masked by cleanup that makes the trial look normal.
            outcome, undrawn = self._run_phase(phase, ctx, same_frame=undrawn)
            if outcome is not None:
                break

        if closing is not None and not _is_interrupted(outcome):
            # What the trial ended as, readable by the closing phase; None
            # when the body ran to its end and the closing phase is the one
            # that decides.
            #
            # Always the subject's own outcome, never frame QA's: the closing
            # phase runs before the frame-QA verdict below, on purpose.
            # Feedback tells the subject what THEY did, and a display that
            # dropped frames is not something they did — a correct trial the
            # display then recycles is still shown as a success, and the
            # runner pays it the same way (TrialResult.response_outcome).
            # The verdict cannot come first anyway: the closing phase's own
            # frames are part of the trial frame QA judges.
            ctx.outcome = outcome
            # closing=True: a device that stops during it is flagged, not
            # allowed to end the trial — see _run_phase. When the body's last
            # phase ran out of time before its frame (a response timeout,
            # say), the closing phase draws that frame: feedback follows the
            # stimulus with no blank frame between.
            closing_outcome, undrawn = self._run_phase(
                closing, ctx, closing=True, same_frame=undrawn
            )
            # A closing phase decides the outcome only when nothing else
            # has. Feedback is shown for a fixation break; it does not turn
            # one into a completed trial.
            if outcome is None:
                outcome = closing_outcome
        if outcome is None:
            # ADVANCE-ing off the end of the phase list is a programming
            # error in the task, not a runtime trial outcome.
            raise RuntimeError(
                "the last phase must end the trial with an Outcome, not ADVANCE "
                "(nor ctx.end_undrawn(PhaseAction.ADVANCE))"
            )

        if undrawn:
            # The trial's last phase ran out of time before this frame and
            # drew nothing on it. The frame is still shown, empty: its flip
            # is the moment the stimulus goes off, so it is stamped, logged
            # by frame QA and the frame log like every other, and it carries
            # whatever the frame queued (a LANDED, an end-of-phase reward)
            # with the photodiode marking it. The blank below then follows,
            # as on every trial. dt is measured from now: nothing reads it
            # after the last phase.
            blank_t = self._show_frame(ctx, last_t=self._clock.now())
            # That empty frame is the one that took the stimulus off. The
            # blank below changes nothing on the screen and is not stamped.
            self._mark_upcoming_flip(ctx, blank=True)
            self._display.flip()
            self._record_flip_marks(ctx, blank_t)
            self._flip_marks_done()
        else:
            # Blank the display before finishing: without this flip, the last
            # drawn frame would stay on screen through the ITI and the next
            # trial's setup — while the record claims the trial ended. For a
            # trial that ended on a drawn frame (a response, a fixation
            # break) this is the flip that takes the stimulus off, so it is
            # stamped: read once, right after flip() returns, like every
            # other. It closes the last drawn frame's interval for frame QA,
            # which otherwise never measured how long that frame was shown.
            self._mark_upcoming_flip(ctx, blank=True)
            self._display.flip()
            blank_t = self._clock.now()
            self._note_flip(ctx, blank_t)
            self._run_flip_callbacks(ctx, blank_t)
            self._record_flip_marks(ctx, blank_t)
            self._flip_marks_done()
        # When flip() returned for the first frame without the trial's last
        # stimulus frame: session clock, not panel onset.
        ctx.record["t_display_blank"] = blank_t
        if self._on_trial_end is not None:
            self._on_trial_end(ctx.trial_index, blank_t)

        before_frame_qa: Outcome | None = None
        if self._frame_monitor is not None:
            # The monitor is told whether the trial completed, because that
            # decides whether a recycle is even on the table — and the
            # monitor counts consecutive recycles, so it cannot be left to
            # guess. Asking it for a verdict the engine then ignores is how
            # a run of fixation breaks used to trip the "N trials in a row
            # recycled" abort on a display that was fine.
            frames = self._frame_monitor.end_trial(completed=outcome.completed)
            if frames.recycle:
                # The trial ran to its end, but the display did not show what
                # the config describes. Its measurement is discarded the way a
                # fixation break's is — a non-completed outcome, which the
                # scheduler re-serves — and what it would have been is kept
                # on the row. Only a COMPLETED outcome can get here: one that
                # was already non-completed is already being re-served, and
                # PAUSED in particular drives the runner's pause flow, so the
                # monitor returns no verdict for either.
                #
                # The verdict governs data quality only. The Outcome it
                # replaces travels on the result as well as on the row, so
                # the runner can still pay what the response earned.
                before_frame_qa = outcome
                ctx.record["outcome_before_frame_qa"] = outcome.name
                ctx.record["frame_qa_reason"] = frames.reason
                # A display fault, not the subject's, and the one the trial
                # is served again for — so it is what the row's single fault
                # column names. It replaces a tracker stop the closing phase
                # may have flagged on this trial: that one cost nothing, and
                # was logged at WARNING, with its detail, when it happened.
                # The detail goes with it: `fault_detail` describes the fault
                # `fault` names, and this one's account is `frame_qa_reason`.
                ctx.record["fault"] = FAULT_DROPPED_FRAMES
                ctx.record.pop("fault_detail", None)
                outcome = DROPPED_FRAMES

        self._finalize(ctx, outcome)
        return TrialResult(
            outcome=outcome, record=ctx.record, outcome_before_frame_qa=before_frame_qa
        )

    # ------------------------------------------------------------------
    # Per-phase frame loop
    # ------------------------------------------------------------------

    def _run_phase(
        self, phase: Phase, ctx: TrialContext, *, closing: bool = False, same_frame: bool = False
    ) -> tuple[Outcome | None, bool]:
        """Run one phase frame by frame until it ADVANCEs or ends the trial.

        Returns the Outcome it ended the trial with (None for ADVANCE), and
        whether it ended through ``ctx.end_undrawn`` — leaving the frame it
        found its time up on unflipped, for whatever runs next to draw.

        ``closing`` marks the trial's closing phase (the one declaring
        ``must_be_last``), the only place a failed health check does not end
        the trial. ``same_frame`` says the previous phase ended undrawn: this
        phase's first frame is that same frame, whose commands, health checks
        and inputs were already taken (§2.3).
        """
        phase.on_enter(ctx)
        # dt reference resets per phase so a phase's first dt means "since
        # this phase started", not whatever the previous phase's last frame
        # happened to take.
        #
        # This loop reads the time from the engine's own clock — the one
        # _emit stamps events with — never from ctx.clock. The runner hands
        # the context that same clock, so in a session the two are one
        # object; reading the engine's here is what keeps a context built on
        # another clock from putting a flip and its events on two timelines
        # (CONTRIBUTING, invariant 2: one clock).
        last_t = self._clock.now()
        # Set once a health check has failed during the closing phase. The
        # fault is on the row by then, and asking again every frame would
        # only find the same device stopped.
        fault_flagged = False
        while True:
            if same_frame:
                # The previous phase ended undrawn: this is still the frame it
                # found its time up on. Its commands were polled, its health
                # checked and its inputs read once, for that frame; taking
                # them again would poll the keyboard twice in one frame — the
                # keys read for the frame that ended the last phase would
                # never reach this one, nor the database's frame log.
                same_frame = False
            else:
                outcome = self._handle_commands(ctx)  # may raise QuitRequested
                if outcome is not None:
                    return outcome, False

                failed = None if fault_flagged else self._failed_health_check()
                if failed is not None:
                    if not closing:
                        # The measurement is still being made, and it cannot
                        # be made without the device, so the trial is aborted
                        # and its condition served again. `abort_reason` and
                        # `fault` carry the same reason: that pairing is how
                        # core.trial.lost_to_fault tells this abort from the
                        # experimenter's skip, which is ABORTED too.
                        ctx.record["abort_reason"] = failed.reason
                        _write_fault(ctx, failed)
                        return ABORTED, False
                    self._flag_closing_phase_fault(ctx, phase, failed)
                    fault_flagged = True

                ctx.inputs = self._input_provider()

            # Cleared before every call, so only an end_undrawn made during
            # THIS on_frame says the frame is not to be flipped.
            ctx._undrawn_then = None
            step = phase.on_frame(ctx)
            if ctx._undrawn_then is not None:
                # The phase's time was up before this frame and it drew
                # nothing: no flip. The frame goes to whatever runs next.
                return self._ended_undrawn(phase, ctx, step), True

            last_t = self._show_frame(ctx, last_t)

            if step == PhaseAction.CONTINUE:
                continue
            if step == PhaseAction.ADVANCE:
                return None, False
            if isinstance(step, Outcome):
                return step, False
            raise TypeError(
                f"phase {getattr(phase, 'name', phase)!r} returned {step!r}; expected "
                f"PhaseAction.CONTINUE, PhaseAction.ADVANCE, or an Outcome"
            )

    def _ended_undrawn(self, phase: Phase, ctx: TrialContext, step: Any) -> Outcome | None:
        """What a phase that ended through ``ctx.end_undrawn`` ended with:
        None for ADVANCE, else its Outcome.

        ``end_undrawn`` already refused anything but those two, so the only
        thing left to check is that the phase returned what it handed it. A
        phase that marked its frame undrawn and then returned something
        else — CONTINUE above all — has no frame left to show, and guessing
        which of the two it meant would end a trial on the wrong outcome or
        skip a frame it meant to draw.
        """
        then = ctx._undrawn_then
        ctx._undrawn_then = None
        if step is not then and step != then:
            raise TypeError(
                f"phase {getattr(phase, 'name', phase)!r} called ctx.end_undrawn({then!r}) and "
                f"then returned {step!r}; a phase that ends undrawn must return what "
                f"end_undrawn returned"
            )
        return None if then == PhaseAction.ADVANCE else then

    def _show_frame(self, ctx: TrialContext, last_t: float) -> float:
        """Flip the frame the current phase drew (or an empty one), and
        record that flip everywhere it is recorded. Returns the flip's time,
        the next frame's ``last_t``.

        ``last_t`` is the previous flip's time, or the moment the phase
        began, which is what ``ctx.dt`` is measured from.
        """
        if self._overlay is not None:
            self._overlay(ctx)
        self._mark_upcoming_flip(ctx, blank=False)

        # The flip is the only moment the photons change. Nothing this
        # frame queued is real until this call returns.
        self._display.flip()
        # The flip's time: read once, here, right after flip() returns,
        # and handed to everything below that records this flip — dt,
        # frame QA (frames.csv), the per-frame inputs (the database's
        # frames), and every event this frame queued.
        now = self._clock.now()
        # dt = how long the frame before this one was shown, flip to flip,
        # available to the NEXT on_frame call to advance motion by the right
        # amount. The trial's first flip has no flip before it: the time
        # since the phase began is the wait for a refresh, not a frame, so dt
        # is one frame period there (when the engine knows it).
        # Floored as a divide-by-zero guard against a zero-duration flip.
        if ctx._last_flip_t is not None:
            ctx.dt = max(now - ctx._last_flip_t, 1e-4)
        elif ctx.frame_period_s is not None and ctx._frames_flipped is not None:
            ctx.dt = ctx.frame_period_s
        else:
            ctx.dt = max(now - last_t, 1e-4)
        ctx._last_flip_t = now

        if ctx._first_flip_t is None:
            # The flip the trial's first timed phase counts from (time_up).
            ctx._first_flip_t = now
            ctx.record["t_first_flip"] = now
        if ctx._frames_flipped is not None:
            ctx._frames_flipped += 1
        self._note_flip(ctx, now)
        self._run_flip_callbacks(ctx, now)

        if self._on_frame_input is not None:
            self._on_frame_input(ctx.trial_index, self._frame_index, now, ctx.inputs)
        self._frame_index += 1

        # Only after the flip do queued events emit, each stamped with
        # `now` — the flip's time, the one that must line up with sync
        # pulses in device recordings. Not with the clock read again as
        # each is emitted: that read comes after the frame QA and input
        # bookkeeping above, and, for every event but the first, after
        # the bus's subscribers have handled the one before it (a tracker
        # message, a sync pulse), which take real time. Events that
        # appeared on one flip would carry different, later times.
        self._record_flip_marks(ctx, now)
        self._flush_flip_events(ctx, t=now)
        # This frame's reward requests go to the dispenser now, stamped
        # with the flip that just followed them — `now` again, for the
        # same reason — and then whatever the dispenser finished since
        # the last frame is reported. Neither waits for the pump.
        self._hand_over_reward_requests(ctx, frame=self._frame_index - 1, t=now)
        self._flip_marks_done()
        self._report_reward_completions(ctx)
        return now

    def _mark_upcoming_flip(self, ctx: TrialContext, *, blank: bool) -> None:
        """Tell every flip marker what the flip about to happen carries."""
        if not self._flip_markers:
            return
        names: list[str] = []
        if not blank:
            # Only a frame's flip (_show_frame) emits what was queued and
            # hands over reward requests. The blank that ends a trial does
            # neither: whatever is still queued then (a phase queued it and
            # the trial ended before its flip) was never shown and is never
            # emitted or delivered, so no marker is told of it.
            names = [name for name, _ in ctx.pending_flip_events]
            if ctx.pending_reward_requests:
                # A mid-trial REWARD is stamped with this flip too.
                names.append("REWARD")
        flip = UpcomingFlip(
            trial_index=ctx.trial_index,
            events=tuple(names),
            earlier=tuple(self._since_last_flip),
            blank=blank,
        )
        self._since_last_flip.clear()
        for marker in self._flip_markers:
            marker.before_flip(flip)

    def _flip_marks_done(self) -> None:
        for marker in self._flip_markers:
            marker.flip_done()

    def _record_flip_marks(self, ctx: TrialContext, t: float) -> None:
        """Emit what the markers have to say about the flip that returned at
        ``t``, stamped ``t`` like the flip's own events, and ahead of them."""
        for marker in self._flip_markers:
            for name, payload in marker.after_flip(t):
                self._emit(ctx, name, payload, t=t)

    def _run_flip_callbacks(self, ctx: TrialContext, t: float) -> None:
        """Hand ``t`` to everything waiting on the next flip
        (``ctx.on_next_flip``). These record a time; one that fails is
        logged and counted on the row, and the trial carries on: a subject is
        in place, and a missing timing column is not a reason to stop."""
        if not ctx._flip_callbacks:
            return
        callbacks, ctx._flip_callbacks = ctx._flip_callbacks, []
        for callback in callbacks:
            try:
                callback(t)
            except Exception:
                ctx.record["n_timing_record_errors"] = (
                    ctx.record.get("n_timing_record_errors", 0) + 1
                )
                log.exception(
                    "trial %d: recording a flip time failed; the trial carries on",
                    ctx.trial_index,
                )

    def _note_flip(self, ctx: TrialContext, t: float) -> None:
        """Give frame QA one flip's time, and keep the row's counts current:
        late flips, refreshes missed, and the longest interval so far."""
        monitor = self._frame_monitor
        if monitor is None:
            return
        before = monitor.n_dropped
        try:
            # May raise FrameQAError (abort_run), after counting the flip.
            monitor.note_flip(t)
        finally:
            if monitor.marks_trials:
                ctx.record["n_dropped_frames"] = (
                    ctx.record.get("n_dropped_frames", 0) + monitor.n_dropped - before
                )
                ctx.record["n_missed_refreshes"] = monitor.missed_this_trial
                ctx.record["longest_frame_interval_s"] = monitor.worst_this_trial_s

    # ------------------------------------------------------------------
    # Health checks
    # ------------------------------------------------------------------

    def _failed_health_check(self) -> HealthFault | None:
        """The first health check that fails this frame, or None when every
        device reports itself healthy.

        A check answers None or a HealthFault, and anything else is a
        TypeError naming the check and the HealthFault to return. A bare
        reason string — the shape every check had in 1.5.0, before a device
        could say more — was read as a HealthFault with no detail, with a
        DeprecationWarning, from 1.6 until 2.0 removed it (docs/versioning.md
        §4). Refused rather than still read: a string is also what a check
        that means something else entirely might return, and a device fault
        is recorded in the data (`fault`), so what a check says has to be
        exactly what it meant. Found on the frame it fails rather than at
        construction, because only its answer shows which shape a check has.
        """
        for check in self._health_checks:
            failed = check()
            if failed is None:
                continue
            if isinstance(failed, HealthFault):
                return failed
            name = getattr(check, "__qualname__", repr(check))
            fix = (
                f"return HealthFault(reason={failed!r}) (alhazen.core) instead; a bare reason "
                f"string was read as one only until alhazen 2.0"
                if isinstance(failed, str)
                else "return HealthFault(reason, detail) (alhazen.core) when its device has failed"
            )
            raise TypeError(
                f"health check {name} returned {failed!r}; a health check returns None while "
                f"its device is healthy, and a HealthFault when it is not — {fix}"
            )
        return None

    def _flag_closing_phase_fault(
        self, ctx: TrialContext, phase: Phase, failed: HealthFault
    ) -> None:
        """A device failed its health check during the closing phase: flag the
        row, say so, and let the phase run to its end.

        Everything was measured before the closing phase began — that is what
        ``must_be_last`` promises (feedback is never on screen while
        something is being measured) — so a tracker that stops now has cost
        the trial only the eye data of its feedback. Aborting, as every other
        phase does, did real damage here: it discarded a finished measurement
        (a closing phase that decides the outcome, as after a ``LandingCheck``
        that ADVANCEs, ended ABORTED and was served again), cut the subject's
        feedback off before it was drawn, and wrote an ``abort_reason`` on a
        trial that was not aborted. The trial keeps the outcome its own
        phases give it; the row's ``fault`` (and ``fault_detail``) is the only
        trace, beside this line.
        """
        _write_fault(ctx, failed)
        log.warning(
            "trial %d: a device health check failed (%s) during the closing phase %r, after "
            "the measurement: the trial is not aborted — its outcome stands and the phase "
            "runs to its end — and the row is flagged fault=%s%s",
            ctx.trial_index,
            failed.reason,
            getattr(phase, "name", phase),
            failed.reason,
            # What the device said, when it said anything: the half of the
            # line that tells a pulled cable from a Host PC abort.
            f". The device said: {failed.detail}" if failed.detail else "",
        )

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------

    def observe_commands(self, observer: Callable[[Command, str, bool], None] | None) -> None:
        """Tell ``observer(command, source, acted)`` of every command a poll
        produces: just before the engine acts on it (``acted`` True), or, for
        one that shared a poll with an earlier command that ended the trial,
        as it is dropped (False). ``source`` is where the poll came from
        (``MergedCommands.last_source``; the keyboard for a source that does
        not say). The session's record of the rig's keys hangs here; the
        engine acts exactly as it does with no observer."""
        self._command_observer = observer

    def _observe(self, commands: list[Command], *, acted: bool) -> None:
        if self._command_observer is None:
            return
        source = getattr(self._commands, "last_source", LOCAL_SOURCE)
        for command in commands:
            self._command_observer(command, source, acted)

    def _handle_commands(self, ctx: TrialContext) -> Outcome | None:
        """Act on every command this frame produced. The first trial-ending
        command wins; MANUAL_REWARD doesn't end anything and falls through."""
        commands = self._commands.poll()
        for index, cmd in enumerate(commands):
            self._observe([cmd], acted=True)
            if cmd in (Command.SKIP_TRIAL, Command.PAUSE, Command.QUIT):
                # The trial ends on this one: the rest of the poll is dropped.
                self._observe(commands[index + 1 :], acted=False)
            if cmd is Command.SKIP_TRIAL:
                ctx.record["abort_reason"] = "skipped_by_user"
                return ABORTED
            if cmd is Command.PAUSE:
                self._emit(ctx, "PAUSED", {})
                return PAUSED
            if cmd is Command.CALIBRATE:
                # Not during a trial: an eye-tracker procedure runs only while
                # the task is paused, on every rig and from every source (the
                # live monitor's button refuses it too, live_monitor/
                # controls.py). The trial goes on untouched. The refusal is
                # the runner's to log and record (on_session_command), so the
                # key never looks like one that did not register.
                if self._on_session_command is not None:
                    self._on_session_command(cmd)
                else:
                    log.warning(
                        "%s (the calibrate key, during a trial)", paused_only_refusal("Calibrate")
                    )
                continue
            if cmd is Command.QUIT:
                raise QuitRequested()
            if cmd is Command.MANUAL_REWARD:
                # Emitted immediately — an experimenter action has no flip to
                # time-lock to. The hook reaches the rig's reward dispenser
                # (session/builder.py); the event is the permanent record.
                # Hardware first, then the event: an event claiming a reward
                # the pump never delivered is the one ordering that lies.
                # So this frame waits for the pump. For a task with mid-trial
                # reward the hook overrides the queue: it cancels every drop
                # still waiting and is delivered once, after the train
                # already on the valve — so the wait is at most that train
                # plus its own (devices/reward.py, QueuedReward.deliver_manual).
                if self._queue_manual_reward is not None:
                    # Queued, not waited for: the frame the key was pressed
                    # on is flipped on time, and the pump runs on the reward
                    # worker. The drops it cancelled are reported now; its
                    # own REWARD (or REWARD_FAILED / REWARD_CANCELLED) is
                    # emitted when the worker reports how it ended
                    # (_report_manual_reward), so no event claims a reward
                    # the pump has not delivered.
                    try:
                        _note_request_id(ctx.record, self._queue_manual_reward())
                    except RewardLatchedError as refused:
                        log.error("manual reward refused: %s", refused)
                        self._report_reward_completions(ctx)
                        self._emit(
                            ctx,
                            "REWARD_CANCELLED",
                            {
                                "manual": True,
                                **self._manual_reward_payload,
                                "cancelled_by": CANCELLED_BY_LINE_FAULT,
                            },
                        )
                        continue
                    self._report_reward_completions(ctx)
                    continue
                if self._on_manual_reward is not None:
                    try:
                        self._on_manual_reward()
                    except RewardLatchedError as refused:
                        # The reward queue is latched by an uncertain fault:
                        # nothing was delivered and the hardware was not
                        # asked. Recorded as cancelled, and the trial goes on
                        # to this frame's health check, which ends it.
                        log.error("manual reward refused: %s", refused)
                        self._report_reward_completions(ctx)
                        self._emit(
                            ctx,
                            "REWARD_CANCELLED",
                            {
                                "manual": True,
                                **self._manual_reward_payload,
                                "cancelled_by": CANCELLED_BY_LINE_FAULT,
                            },
                        )
                        continue
                    except BaseException as uncertain:
                        if isinstance(uncertain, Exception) and not isinstance(
                            uncertain, RewardUncertainError
                        ):
                            raise  # nothing was played: as it always has
                        # The train may have reached the valve, in part or
                        # whole — it failed after it may have started, or an
                        # interrupt (Ctrl-C) left it with the reward worker:
                        # on record with what was commanded before the
                        # failure goes on up as it always has, so the fluid
                        # totals never read as if nothing had flowed.
                        self._report_reward_completions(ctx)
                        self._emit(
                            ctx,
                            "REWARD_FAILED",
                            {
                                "manual": True,
                                **self._manual_reward_payload,
                                "error": str(uncertain) or type(uncertain).__name__,
                                "uncertain": True,
                            },
                        )
                        raise
                # Those cancellations, and a drop that finished on the valve
                # while the key waited, are reported now, before the manual
                # REWARD: events.csv then reads in the order things happened
                # at the valve — the REWARD_CANCELLED events, that drop's
                # REWARD_DELIVERED, then the manual REWARD that caused them.
                # A no-op without mid-trial reward.
                self._report_reward_completions(ctx)
                self._emit(ctx, "REWARD", {"manual": True, **self._manual_reward_payload})
            elif self._on_session_command is not None:
                # Not this loop's business. Handed on rather than ignored: a
                # key an experimenter pressed and nothing acted on is
                # indistinguishable, from the rig, from a key that did not
                # register.
                self._on_session_command(cmd)
        return None

    # ------------------------------------------------------------------
    # Event emission
    # ------------------------------------------------------------------

    def _emit(self, ctx: TrialContext, name: str, payload: dict, *, t: float | None = None) -> None:
        """The only place an Event is constructed in the engine: validate the
        name against the schema, stamp it, mirror the time into the trial
        record (``t_<name>``), publish.

        ``t`` is the flip's time for an event tied to a flip — what a phase
        queued with ``emit_on_flip``, and a mid-trial REWARD — which the
        frame loop read once, right after the flip. Left None for every
        other event (TRIAL_START, TRIAL_END, PAUSED, a manual REWARD, a
        drop's end): none of them has a flip to carry, so each is stamped
        with the clock read as it is emitted.
        """
        self._schema.validate(name)
        if t is None:
            t = self._clock.now()
            if self._flip_markers:
                self._since_last_flip.append(name)
        ctx.record[f"t_{name.lower()}"] = t
        self._bus.emit(Event(name=name, t=t, trial_index=ctx.trial_index, payload=payload))

    def _flush_flip_events(self, ctx: TrialContext, *, t: float) -> None:
        """Emit everything the frame queued, every one stamped ``t``, the
        time of the flip that showed it — however long the subscribers of
        the ones before it took."""
        # Snapshot-then-clear so a subscriber that re-entered trial code
        # could never observe a partially-drained queue.
        queued, ctx.pending_flip_events = ctx.pending_flip_events, []
        for name, payload in queued:
            self._emit(ctx, name, payload, t=t)

    # ------------------------------------------------------------------
    # Mid-trial reward
    # ------------------------------------------------------------------

    def _hand_over_reward_requests(self, ctx: TrialContext, frame: int, *, t: float) -> None:
        """Submit this frame's requests and emit a REWARD for each.

        Runs right after the flip, and each REWARD is stamped ``t``, the time
        of the flip that followed the request — the frame the drop was
        commanded on, which is what events.csv and the tracker's messages
        must say, since an analysis masks vergence and pupil transients
        around it. Submitted before the event is emitted (the manual key's
        hardware-then-event order), but submit only queues: the pump runs on
        the dispenser's own thread, and its end is reported later as
        REWARD_DELIVERED or REWARD_FAILED — or as REWARD_CANCELLED, when a
        manual reward overrode the queue before it reached the valve.
        """
        if not ctx.pending_reward_requests:
            return
        # request_reward only queues when accepts_reward_requests is True,
        # and run_trial sets that only when a sink is wired.
        assert self._reward_requests is not None
        queued, ctx.pending_reward_requests = ctx.pending_reward_requests, []
        for request in queued:
            stamped = RewardRequest(
                pulses=request.pulses,
                reason=request.reason,
                frame=frame,
                requested_t=request.requested_t,
            )
            ahead = self._reward_requests.submit(stamped)
            payload: dict[str, Any] = {"manual": False, **stamped.payload()}
            # The id every later event about this drop carries, from a sink
            # that gives one (QueuedReward).
            request_id = getattr(self._reward_requests, "last_request_id", None)
            if request_id:
                payload["request_id"] = request_id
                _note_request_id(ctx.record, request_id)
            if ahead:
                # Only when something is ahead of it: a rig whose pulse train
                # is longer than the task's drop interval shows here that its
                # drops are delivered late, and behind how many deliveries.
                payload["queued_behind"] = ahead
            # The flip's time, not the clock read now: this frame's visual
            # events have been through the bus by here, and so has submit().
            self._emit(ctx, "REWARD", payload, t=t)

    def _report_reward_completions(self, ctx: TrialContext) -> None:
        """Emit an event for every mid-trial drop that has ended — delivered,
        failed or cancelled — and count it on the trial's record.

        Called on the session thread only. The dispenser's worker thread never
        touches the bus or the record — it leaves completions in a queue that
        this drains. The events are stamped when drained, within a frame of
        the pump finishing: they are not visual events, and the REWARD they
        complete already carries the frame the drop was commanded on.

        A failure does not stop the trial. The measurement is still being
        made and a pump fault is no reason to discard it; the runner hands
        the failure to the pause flow once the trial is over, exactly as it
        does an end-of-trial failure. A cancellation is not a failure, and
        does not take that pause — though a drop cancelled because the reward
        line faulted comes with the latch that does (the session's reward
        health check ends the trial on the next frame).
        """
        if self._reward_worker is None:
            return
        for done in self._reward_worker.completed():
            if done.manual:
                self._report_manual_reward(ctx, done)
                continue
            if done.cancelled_by is not None:
                # Commanded — its REWARD is already in the record — and never
                # delivered: a manual reward overrode the queue before it
                # reached the valve. Its own end event, never REWARD_FAILED:
                # the pump did not fail, and a REWARD_FAILED would send the
                # session to the pump-failure pause. `rewarded` is left alone,
                # since no delivery of it was attempted; the manual reward's
                # own REWARD says what the subject got instead.
                ctx.record["n_mid_trial_rewards_cancelled"] = (
                    ctx.record.get("n_mid_trial_rewards_cancelled", 0) + 1
                )
                self._emit(
                    ctx,
                    "REWARD_CANCELLED",
                    {
                        **done.request.payload(),
                        "cancelled_by": done.cancelled_by,
                        **done.trace(),
                    },
                )
            elif done.error is None:
                ctx.record["n_mid_trial_rewards"] = ctx.record.get("n_mid_trial_rewards", 0) + 1
                # Any pulse delivered this trial makes it a rewarded trial.
                ctx.record["rewarded"] = True
                self._emit(ctx, "REWARD_DELIVERED", {**done.request.payload(), **done.trace()})
            else:
                ctx.record["n_mid_trial_reward_failures"] = (
                    ctx.record.get("n_mid_trial_reward_failures", 0) + 1
                )
                # False only if nothing else paid: a drop that did arrive
                # earlier in the trial still makes it a rewarded trial. An
                # uncertain failure may have reached the pump, so it is never
                # recorded as nothing delivered. Explicit None keeps that
                # uncertainty through other failed drops in either order;
                # a successful drop still makes the trial rewarded.
                if done.uncertain:
                    if ctx.record.get("rewarded") is not True:
                        ctx.record["rewarded"] = None
                else:
                    ctx.record.setdefault("rewarded", False)
                log.error(
                    "mid-trial reward %r failed on trial %d%s: %s",
                    done.request.reason,
                    ctx.trial_index,
                    " (UNCERTAIN: it may have reached the pump)" if done.uncertain else "",
                    done.error,
                )
                self._emit(
                    ctx,
                    "REWARD_FAILED",
                    {
                        **done.request.payload(),
                        "error": done.error,
                        "uncertain": done.uncertain,
                        **done.trace(),
                    },
                )

    def _report_manual_reward(self, ctx: TrialContext, done: RewardCompletion) -> None:
        """The end of a manual reward the key queued: its one event.

        Delivered: REWARD, as the manual key always wrote, now after the
        pump and with the delivery's id and times. Refused by the latch
        while it waited: REWARD_CANCELLED. A zero-width reward: nothing was
        delivered, said as REWARD_CANCELLED with ``cancelled_by:
        "zero_width"``, never REWARD. Failed: REWARD_FAILED, counted for the
        runner's pump-failure pause; an uncertain failure has also latched
        the queue, and the reward health check ends the trial.
        """
        payload = {"manual": True, **self._manual_reward_payload, **done.trace()}
        _note_request_id(ctx.record, done.request_id)
        if done.cancelled_by is not None:
            self._emit(ctx, "REWARD_CANCELLED", {**payload, "cancelled_by": done.cancelled_by})
        elif done.delivered_nothing:
            log.warning(
                "manual reward %s delivers nothing (zero width or count): nothing was "
                "delivered, and none is recorded",
                done.request.pulses,
            )
            self._emit(ctx, "REWARD_CANCELLED", {**payload, "cancelled_by": "zero_width"})
        elif done.error is None:
            self._emit(ctx, "REWARD", payload)
        else:
            self.manual_reward_failures += 1
            log.error(
                "manual reward failed on trial %d%s: %s",
                ctx.trial_index,
                " (UNCERTAIN: it may have reached the pump)" if done.uncertain else "",
                done.error,
            )
            self._emit(
                ctx,
                "REWARD_FAILED",
                {**payload, "error": done.error, "uncertain": done.uncertain},
            )

    def settle_rewards(self, ctx: TrialContext) -> None:
        """Wait for every mid-trial delivery to finish, and report them all.

        The runner calls this between trials — after ``run_trial`` returns and
        before it pays the outcome's reward — so the end-of-trial pulse train
        never overlaps a mid-trial one on the same valve, and every drop of
        the trial is counted on its record before the row is written. It is
        also called at teardown, for a trial that a quit or a fault cut
        short. A no-op for a session with no mid-trial reward.
        """
        if self._reward_worker is None:
            return
        if ctx.pending_reward_requests:
            # Queued in a phase's on_enter, and then the trial ended before
            # the next flip (a skip, a pause, a failed health check). With no
            # flip to stamp them they were never commanded — said in the log,
            # never dropped without a word.
            log.warning(
                "trial %d ended before the flip that would have commanded %d mid-trial "
                "reward request(s) (%s); they were not delivered",
                ctx.trial_index,
                len(ctx.pending_reward_requests),
                ", ".join(request.reason for request in ctx.pending_reward_requests),
            )
            ctx.pending_reward_requests = []
        self._reward_worker.wait_idle()
        self._report_reward_completions(ctx)

    # ------------------------------------------------------------------
    # Finalize
    # ------------------------------------------------------------------

    def _finalize(self, ctx: TrialContext, outcome: Outcome) -> None:
        ctx.record["outcome"] = outcome.name
        # On the ROW, not only in the TRIAL_END payload. Incomplete outcomes
        # write rows too, and without this column every reader downstream has
        # to guess completion from the outcome *name* — which it cannot do,
        # because outcome names belong to the experiment.
        ctx.record["completed"] = outcome.completed
        if outcome.success is not None:
            ctx.record["success"] = outcome.success
        self._emit(
            ctx,
            "TRIAL_END",
            {"outcome": outcome.name, "completed": outcome.completed},
        )
