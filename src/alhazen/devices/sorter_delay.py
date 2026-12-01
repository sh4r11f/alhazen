"""How far behind the acquisition a live sorter's output is, measured.

A sorter publishes ``covered_until_sample``: its output is complete up to
that sample of the stream. The delay that matters to a session is how long
after that sample was *acquired* the statement reached this machine. Two
numbers that look like it are not it:

- when the message arrived, against earlier arrivals (transport age): the
  live timebase places the sorter's samples by the arrival of its own
  messages, so a sorter that is always 300 ms behind reads as 0 ms behind;
- a time the sorter stamps on its message: the sorter's word about itself,
  on the sorter's clock.

What it takes is the acquisition's own position, asked of the acquisition.
:class:`DelayReference` asks SpikeGLX's command server for the stream's
sample count and reads the session clock on either side of the query. Each
query is one reading of the stream's sample clock against the session
clock, late by at most its own round trip; the reading with the smallest
offset in a sliding window is the least late one (the estimator
``neural/timebase.py`` uses, here fed by the recorder and not the sorter).
Then, for a message that arrived at session time ``a`` and covers sample
``c``::

    acquired(c) = c / rate + offset       (within the best query's round trip)
    delay       = a - acquired(c)

The result is a :class:`SorterDelay`. It is ``known`` only when all of this
held; otherwise it is unknown and says why. Unknown is never replaced by
another number.
"""

from __future__ import annotations

import contextlib
import logging
import threading
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

    from alhazen.config.models import SorterDelayReferenceConfig
    from alhazen.core.clock import Clock

log = logging.getLogger(__name__)

# How many queries the offset's minimum reaches back over.
WINDOW_QUERIES = 32
# A reference not renewed for this many poll periods (and at least the
# grace) no longer says where the acquisition is.
STALE_AFTER_POLLS = 3.0
STALE_GRACE_S = 2.0
# The reference's rate and the rate the sorter announced may differ by a
# calibration (30000 against 30000.07), not by a stream (30000 against 2500).
RATE_TOLERANCE = 1e-3
# A sorter cannot cover a sample that has not been acquired. Past this much
# beyond the measurement's own uncertainty, the two sample counts are not
# of one clock.
AHEAD_TOLERANCE_S = 0.001

NO_REFERENCE = (
    "no independent reference is configured (devices.spikes.delay_reference); the "
    "arrival of the sorter's own messages cannot measure its delay"
)


@dataclass(frozen=True)
class SorterDelay:
    """The sorter's delay as of one drain.

    ``delay_ms`` is for the newest timed message: arrival minus the
    acquisition of the sample it covers, the midpoint of an interval
    ``uncertainty_ms`` either side. ``worst_ms`` is the largest among the
    ``messages`` measured since the previous drain; ``unmeasured`` counts
    those that could not be. ``known`` is False when the newest could not
    be measured, and then ``reason`` says why and ``delay_ms`` is None.
    """

    known: bool
    delay_ms: float | None = None
    uncertainty_ms: float | None = None
    worst_ms: float | None = None
    messages: int = 0
    unmeasured: int = 0
    reason: str | None = None
    provenance: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "known": self.known,
            "delay_ms": self.delay_ms,
            "uncertainty_ms": self.uncertainty_ms,
            "worst_ms": self.worst_ms,
            "messages": self.messages,
            "unmeasured": self.unmeasured,
            "reason": self.reason,
            "provenance": self.provenance,
        }

    def describe(self) -> str:
        if not self.known or self.delay_ms is None:
            return f"sorter delay unknown ({self.reason})"
        return f"sorter delay {self.delay_ms:.0f} ± {self.uncertainty_ms or 0.0:.0f} ms"


def unknown_delay(reason: str, messages: int = 0, unmeasured: int = 0) -> SorterDelay:
    return SorterDelay(False, reason=reason, messages=messages, unmeasured=unmeasured)


class Unmeasurable(Exception):
    """One message's delay could not be measured; carries why."""


@dataclass(frozen=True)
class _Reading:
    """One query: the stream's sample clock against the session clock."""

    offset_s: float  # session time of sample 0, late by at most round_trip_s
    round_trip_s: float
    at_s: float


class DelayReference:
    """The acquisition's sample clock on the session clock, from SpikeGLX.

    Owns its own connection and, once ``start()`` is called, its own
    thread: a recorder that is slow to answer delays this and nothing else.
    Nothing here raises to the caller. A query that fails, a recorder that
    is not acquiring, bindings that are missing: each leaves a reason, and
    the delay is unknown until a query succeeds again.
    """

    def __init__(
        self,
        cfg: SorterDelayReferenceConfig,
        connection_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._cfg = cfg
        if connection_factory is None:

            def connection_factory() -> Any:
                from alhazen.devices.spikes import _SglxConnection

                return _SglxConnection(cfg.host, cfg.port)

        self._factory = connection_factory
        self._clock: Clock | None = None
        self._connection: Any = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        # Guarded by _lock:
        self._readings: deque[_Reading] = deque(maxlen=WINDOW_QUERIES)
        self._rate: float | None = None
        self._last_count: int | None = None
        self._reason: str | None = "the reference has not been asked yet"
        self._queries = 0
        self._failed = 0

    @property
    def stream(self) -> str:
        return self._cfg.stream

    def configure(self, clock: Clock) -> None:
        self._clock = clock

    # -- asking ----------------------------------------------------------

    def poll_once(self) -> None:
        """One query. Public for check-rig and the tests, which poll by
        hand and start no thread."""
        clock = self._clock
        if clock is None:
            self._fail("the reference was asked before it had the session clock")
            return
        try:
            from alhazen.devices.spikes import parse_stream

            js, ip = parse_stream(self._cfg.stream)
            if self._connection is None:
                self._connection = self._factory()
            connection = self._connection
            if connection.is_running() is not True:
                raise Unmeasurable("SpikeGLX is not acquiring")
            rate = connection.sample_rate(js, ip)
            before = clock.now()
            count = connection.sample_count(js, ip)
            after = clock.now()
            if isinstance(rate, bool) or not isinstance(rate, (int, float)) or not rate > 0:
                raise Unmeasurable(f"getStreamSampleRate answered {rate!r}")
            if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
                raise Unmeasurable(
                    f"getStreamSampleCount answered {count!r} for {self._cfg.stream}: "
                    f"no samples, so the stream is not acquiring in this run"
                )
        except Exception as error:  # the vendor boundary: nothing escapes
            self._drop_connection()
            self._fail(str(error) or type(error).__name__)
            return
        with self._lock:
            self._queries += 1
            if (self._last_count is not None and count < self._last_count) or (
                self._rate is not None and float(rate) != self._rate
            ):
                # Another acquisition: every earlier reading is of a clock
                # that no longer runs.
                log.warning(
                    "sorter delay reference: %s restarted (sample count %s -> %s); "
                    "starting its clock again",
                    self._cfg.stream,
                    self._last_count,
                    count,
                )
                self._readings.clear()
            self._last_count = count
            self._rate = float(rate)
            self._readings.append(_Reading(after - count / float(rate), after - before, after))
            self._reason = None

    def _fail(self, reason: str) -> None:
        with self._lock:
            self._queries += 1
            self._failed += 1
            if self._reason != reason:
                log.warning("sorter delay reference unavailable: %s", reason)
            self._reason = reason

    def _drop_connection(self) -> None:
        connection, self._connection = self._connection, None
        if connection is not None:
            # Already failing; nothing more to learn from a close that fails.
            with contextlib.suppress(Exception):
                connection.close()

    # -- measuring -------------------------------------------------------

    def measure(
        self, covered_sample: int, arrived_s: float, sorter_rate: float
    ) -> tuple[float, float]:
        """The delay of a message that arrived at ``arrived_s`` and covers
        ``covered_sample``: (midpoint, half-width), in seconds. Raises
        :class:`Unmeasurable` with the reason when it cannot be measured."""
        with self._lock:
            reason, rate = self._reason, self._rate
            readings = tuple(self._readings)
        if not readings or rate is None:
            raise Unmeasurable(f"the reference gave no reading: {reason}")
        newest = readings[-1]
        stale_s = max(STALE_AFTER_POLLS * self._cfg.poll_ms / 1000.0, STALE_GRACE_S)
        if arrived_s - newest.at_s > stale_s:
            why = f": {reason}" if reason else ""
            raise Unmeasurable(
                f"the reference's last reading is {arrived_s - newest.at_s:.1f} s older than "
                f"the message (limit {stale_s:g} s){why}"
            )
        if abs(rate - sorter_rate) > RATE_TOLERANCE * rate:
            raise Unmeasurable(
                f"the sorter announced {sorter_rate:g} Hz and {self._cfg.stream} runs at "
                f"{rate:g} Hz: not the same sample clock"
            )
        best = min(readings, key=lambda reading: reading.offset_s)
        # The true offset lies in [best.offset - round trip, best.offset].
        least = arrived_s - (covered_sample / rate + best.offset_s)
        most = least + best.round_trip_s
        if most < -AHEAD_TOLERANCE_S:
            raise Unmeasurable(
                f"the sorter covers sample {covered_sample}, {-most * 1000.0:.0f} ms ahead of "
                f"what {self._cfg.stream} had acquired: not the same sample count"
            )
        return (least + most) / 2.0, best.round_trip_s / 2.0

    def provenance(self) -> dict[str, Any]:
        with self._lock:
            rate, queries, failed = self._rate, self._queries, self._failed
        return {
            "clock": f"the sample clock of SpikeGLX stream {self._cfg.stream}, placed on the "
            f"session clock",
            "reference": "SpikeGLX command server, getStreamSampleCount, with the session "
            "clock read on either side of each query",
            "server": f"{self._cfg.host}:{self._cfg.port}",
            "stream": self._cfg.stream,
            "stream_rate_hz": rate,
            "sorter_gave": "covered_until_sample only; neither its send time nor the "
            "arrival of its messages enters",
            "delay_is": "message arrival minus acquisition of the covered sample, on the "
            "session clock",
            "queries": queries,
            "failed_queries": failed,
        }

    # -- the thread ------------------------------------------------------

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="alhazen-sorter-delay", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        interval_s = self._cfg.poll_ms / 1000.0
        while not self._stop.is_set():
            self.poll_once()
            self._stop.wait(interval_s)

    def close(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=2.0)
            if thread.is_alive():  # pragma: no cover - a hung socket
                log.error("sorter delay reference did not stop within 2 s; abandoning it")
                return
        self._drop_connection()


__all__ = ["NO_REFERENCE", "DelayReference", "SorterDelay", "Unmeasurable", "unknown_delay"]
