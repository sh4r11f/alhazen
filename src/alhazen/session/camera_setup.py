"""The session's side of the live monitor's Camera setup: which request is
still worth executing, what became of it, and whether the fit survived it.

The page shows the capabilities a tracker declares
(devices/eyetracker/camera_setup.py) and sends named requests. Between the
click and the device there is a queue, so a request is not a setting::

    page click ──▶ /api/tracker ──▶ queue ──▶ CameraSetup.handle()
                                                │  seen this id?      → nothing
                                                │  generation moved?  → rejected
                                                │  phase moved?       → rejected
                                                │  greyed, wrong eye,
                                                │  bad value?         → rejected
                                                ▼
                                    execute once (never retried)
                                                │
                    confirmed · unverified · rejected · timed out
                                                │
                      a tracking change that may have reached the device
                      makes the fit stale (EyeTrackerMonitor)

Every request that may have reached the device is recorded with what was
asked for, what the device then held, who asked and when, and the calibration
generation it belongs to: as a ``TRACKER_SETTING`` event, and in
session.json's ``eyetracker.camera_setup`` at teardown.

This module owns no device and no procedure. It never starts a calibration,
never sends a key and never retries.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import Any

from alhazen.core.clock import Clock
from alhazen.devices.eyetracker.camera_setup import (
    SLOTS,
    CameraActionTimeout,
    CameraOutcome,
    CameraRequest,
    Capability,
    check_value,
    rejected,
    slots,
)
from alhazen.errors import TrackerError

log = logging.getLogger(__name__)

# The places whose buttons are steps and toggles, labelled for where they stand.
TERSE_PLACES = frozenset({"illuminator", "pupil_threshold", "cr_threshold", "search_limits"})


def _named(capability: Capability) -> str:
    """What to call a control in a line read away from its place on the panel:
    a button labelled ``+`` or ``Auto`` says nothing without the place it is in."""
    place = dict(SLOTS)[capability.slot]
    label = capability.label
    if capability.kind != "action" or capability.slot not in TERSE_PLACES:
        return label
    return f"{place} {label}"


# How many handled request ids are remembered, so a click delivered twice is
# executed once. A page sends a handful a minute.
REMEMBERED_REQUESTS = 256
# How many outcomes the panel is sent: the page shows the newest and matches
# the rest to the clicks it is still waiting on.
OUTCOMES_SHOWN = 8

STALE_FIT = (
    "The camera's tracking was changed after the last calibration, so that fit is stale: "
    "calibrate again before trials."
)

Executor = Callable[[Capability, CameraRequest], CameraOutcome]


class CameraSetup:
    """One session's camera-setup bookkeeping.

    ``capabilities(phase)`` is the tracker's list, already carrying each
    one's value and reason; ``execute`` performs one. ``on_tracking_change``
    is told, with the capability's label, each time a tracking change may
    have reached the device.
    """

    def __init__(
        self,
        clock: Clock,
        *,
        capabilities: Callable[[str], Sequence[Capability]],
        execute: Executor,
        on_tracking_change: Callable[[str], None],
        emit: Callable[[str, dict[str, Any]], None],
    ) -> None:
        self._clock = clock
        self._capabilities = capabilities
        self._execute = execute
        self._on_tracking_change = on_tracking_change
        self._emit = emit
        # Counts the fits and the tracking changes: a request made under one
        # generation is discarded once another began.
        self.generation = 0
        self._handled: dict[str, None] = {}
        self._outcomes: list[dict[str, Any]] = []
        # Everything that may have reached the device, for session.json.
        self.changes: list[dict[str, Any]] = []

    def advance(self) -> int:
        """Begin a new generation: the fit changed, or the tracking did."""
        self.generation += 1
        return self.generation

    # ------------------------------------------------------------------
    # Requests
    # ------------------------------------------------------------------

    def handle(self, request: CameraRequest, phase: str) -> str | None:
        """Execute ``request`` if it still applies; the line to show, or None
        for a request already handled (a click delivered twice)."""
        if request.request_id in self._handled:
            log.info("camera setup: request %s was already handled", request.request_id)
            return None
        self._handled[request.request_id] = None
        while len(self._handled) > REMEMBERED_REQUESTS:
            del self._handled[next(iter(self._handled))]

        capability = self._find(request.action, phase)
        label = _named(capability) if capability is not None else request.action
        generation = self.generation
        outcome = self._decide(request, capability, phase)
        previous = capability.value if capability is not None else None
        if outcome is None:
            assert capability is not None  # _decide rejects a missing one
            outcome = self._run(capability, request)
        fit_invalidated = False
        changed = outcome.status != "confirmed" or outcome.observed != previous
        if capability is not None and capability.effect == "tracking" and outcome.sent and changed:
            fit_invalidated = True
            self._on_tracking_change(label)
        record = {
            "request_id": request.request_id,
            "action": request.action,
            "label": label,
            "status": outcome.status,
            "detail": outcome.detail,
            "requested": request.value,
            "observed": outcome.observed,
            "previous": previous,
            "source": request.source,
            "t": self._clock.now(),
            "generation": generation,
            "phase": phase,
            "eye": request.eye,
            "effect": capability.effect if capability is not None else None,
            "fit_invalidated": fit_invalidated,
        }
        self._outcomes = [*self._outcomes, record][-OUTCOMES_SHOWN:]
        level = logging.INFO if outcome.status == "confirmed" else logging.WARNING
        log.log(level, "camera setup: %s", self._line(record))
        if outcome.sent:
            self.changes.append(record)
            self._emit(
                "TRACKER_SETTING",
                {"setting": request.action, "value": outcome.observed, **record},
            )
        return self._line(record)

    def _find(self, name: str, phase: str) -> Capability | None:
        for capability in self._capabilities(phase):
            if capability.name == name:
                return capability
        return None

    def _decide(
        self, request: CameraRequest, capability: Capability | None, phase: str
    ) -> CameraOutcome | None:
        """Why this request is not executed; None when it is."""
        if capability is None:
            return rejected("this tracker has no such camera action")
        if request.generation is not None and request.generation != self.generation:
            return rejected("late: the camera setup changed after this was clicked")
        if request.phase is not None and request.phase != phase:
            return rejected(f"late: clicked during {request.phase}, arrived during {phase}")
        reason = capability.refusal(phase)
        if reason is not None:
            return rejected(reason)
        if capability.eye is not None and request.eye != capability.eye:
            return rejected(
                f"{capability.label} belongs to the {capability.eye} eye, and the "
                f"{request.eye or 'no'} eye was selected"
            )
        problem = check_value(capability, request.value)
        if problem is not None:
            return rejected(problem)
        return None

    def _run(self, capability: Capability, request: CameraRequest) -> CameraOutcome:
        """Once. An error after the request left says nothing certain about
        the device, so it is never reported as a clean refusal."""
        try:
            return self._execute(capability, request)
        except CameraActionTimeout as error:
            return CameraOutcome("timed out", str(error))
        except (TrackerError, ValueError) as error:
            return CameraOutcome("unverified", f"the tracker raised: {error}")

    @staticmethod
    def _line(record: dict[str, Any]) -> str:
        words = {
            "confirmed": "confirmed",
            "unverified": "sent, not verified",
            "rejected": "not sent",
            "timed out": "sent, no reply: state unknown",
        }[record["status"]]
        detail = f" ({record['detail']})" if record["detail"] else ""
        return f"{record['label']}: {words}{detail}."

    # ------------------------------------------------------------------
    # What the page and the record are sent
    # ------------------------------------------------------------------

    def state(
        self, phase: str, *, stale_fit: str | None, reasons: dict[str, str]
    ) -> dict[str, Any]:
        """The Camera panel's ``setup``: every place in order, the generation
        and phase a request must quote, and the newest outcomes."""
        return {
            "generation": self.generation,
            "phase": phase,
            "slots": [
                {
                    "slot": slot,
                    "label": label,
                    "entries": [entry.as_state(phase) for entry in entries],
                }
                for slot, label, entries in slots(self._capabilities(phase), reasons)
            ],
            "stale_fit": stale_fit,
            "outcomes": [
                {key: record[key] for key in ("request_id", "action", "status", "detail")}
                | {"line": self._line(record)}
                for record in self._outcomes
            ],
        }

    def record(self, stale_fit: str | None) -> dict[str, Any]:
        """session.json's ``eyetracker.camera_setup``."""
        return {"generation": self.generation, "stale_fit": stale_fit, "changes": self.changes}
