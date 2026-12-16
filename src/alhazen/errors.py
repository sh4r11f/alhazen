"""Exception vocabulary shared by every layer.

This module sits outside the layering contract (see pyproject's importlinter
config) precisely so that any layer can raise these without creating an
upward import. Every error is expected to carry an actionable message: what
failed and what the experimenter should do about it.
"""

from __future__ import annotations


class AlhazenError(Exception):
    """Base class for every error this package raises deliberately."""


class ConfigError(AlhazenError):
    """A configuration file or value is invalid. Raised at load/build time,
    naming the offending file and field — never deferred to mid-session."""


class DisplayError(AlhazenError):
    """The display backend could not open, flip, or close — including a
    missing optional renderer dependency (the message names the extra)."""


class DataError(AlhazenError):
    """A data-layer invariant would be violated — most importantly, refusing
    to overwrite an existing run's recorded data."""


class FrameQAError(AlhazenError):
    """Dropped-frame budget exceeded under the ``abort_run`` policy."""


class SessionError(AlhazenError):
    """The session runner could not be built or driven to completion."""


class TrackerError(AlhazenError):
    """An eye-tracker backend could not connect, configure, record, or hand
    back its recording — with an actionable message: what failed and what the
    experimenter should do (check a cable, fix an IP, switch backends)."""


class NoCameraImageYet(TrackerError):
    """A tracker's ``camera_frame()`` has no image to give yet, which is not a
    fault: the EyeLink sends its camera image only on its setup screen, so
    until the experimenter has opened it there is nothing to show. The live
    monitor's camera panel says the message; the session log does not warn."""


class RewardError(AlhazenError):
    """Reward hardware could not be initialized or a delivery failed. Loud by
    design: a session that silently stops rewarding starves the subject and
    produces unusable behavior."""


class RewardUncertainError(RewardError):
    """A reward delivery whose outcome on the line is unknown: a train was
    started (or the gate could not be confirmed at rest) and then something
    failed, so some, all or none of it may have reached the pump. Never
    retried; recorded as uncertain, never as "nothing delivered".

    ``safe_write_succeeded`` says what became of the backend's attempt to
    force the line inactive afterwards: True or False when one was made
    (NidaqReward's 0 V write), None when the backend made none or reports its
    own readback in the message."""

    def __init__(self, *args: object, safe_write_succeeded: bool | None = None) -> None:
        super().__init__(*args)
        self.safe_write_succeeded = safe_write_succeeded


class RewardLatchedError(RewardError):
    """A reward was refused without touching the hardware, because an earlier
    delivery left the line in an uncertain state and the reward queue is
    latched (devices/reward.py, ``QueuedReward``) until the operator resets
    it. Definitely not delivered: recorded as cancelled, never as a pump
    failure."""


class AnalogOutputFaultError(RewardError):
    """A reward was refused before anything was written, because the analog
    output it shares with the analog event pulses is in a state alhazen
    cannot vouch for: a marker's driver call has not returned, or a marker
    task could not be closed (devices/analog_events.py, ``AoGate``).
    Definitely not delivered, and not retried: starting it could collide
    with the marker task on the device. Every later reward on that output
    is refused the same way."""


class RewardRequestError(AlhazenError):
    """A phase asked for a mid-trial reward (``ctx.request_reward``) that this
    session cannot give: the task never declared ``mid_trial_reward = True``,
    or the request itself is malformed. A programming error in the task,
    raised at the call so the traceback points at the phase — never an
    ignored request, because a subject not paid for behavior the task
    believes it paid for is a training problem nobody sees until too late."""


class SyncError(AlhazenError):
    """A sync (TTL) line could not be opened or pulsed. Loud by design: sync
    pulses are the only thing aligning behavior to an external recording, and
    a missing pulse cannot be recovered after the session."""


class AnalogEventError(AlhazenError):
    """The analog event output (devices.analog_events) could not be opened,
    or a pulse failed. Raised at session build only: once a session runs, a
    failed pulse is logged and recorded, never raised."""


class SpikeSourceError(AlhazenError):
    """A live spike stream could not be opened, read, or kept up with — a
    SpikeGLX host that is not running, a missing SDK (the message names where
    it ships), or a fetch thread that died. Loud by design: a live map fed by
    a silently dead stream would flatten out and read as "no receptive
    field", which is a scientific claim, not a connection status."""
