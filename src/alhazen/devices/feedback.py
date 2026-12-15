"""Non-blocking online UDP feedback with no carry-forward of old states.

The session thread owns the receiver and decisions. Polling does at most
one configured batch of non-blocking reads, and buffers audit records in
memory: the caller flushes the log outside the frame loop. Like sorter
delay, sample freshness requires a reference independent of UDP arrivals.
"""

from __future__ import annotations

import json
import math
import socket
import struct
from collections import deque
from dataclasses import asdict, dataclass
from enum import IntEnum
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path
    from types import TracebackType

    from alhazen.config.models import FeedbackConfig
    from alhazen.core.clock import Clock

_PRESTIM = struct.Struct("<bfQ")
_FS_RS = struct.Struct("<iiQ")
_MAX_DATAGRAM_BYTES = 65535


class FeedbackError(RuntimeError):
    """A receiver or feedback wire-format failure."""


@dataclass(frozen=True)
class PrestimClassifierV1:
    class_id: int
    confidence: float
    neural_sample: int


@dataclass(frozen=True)
class FSRSStatesV1:
    fs: int
    rs: int
    neural_sample: int


def decode_prestim_classifier_v1(payload: bytes) -> PrestimClassifierV1:
    if len(payload) != _PRESTIM.size:
        raise FeedbackError("prestim_classifier_v1 requires exactly 13 bytes")
    class_id, confidence, neural_sample = _PRESTIM.unpack(payload)
    if not math.isfinite(confidence):
        raise FeedbackError("classifier confidence must be finite")
    return PrestimClassifierV1(class_id, confidence, neural_sample)


def decode_fs_rs_states_v1(payload: bytes) -> FSRSStatesV1:
    if len(payload) != _FS_RS.size:
        raise FeedbackError("fs_rs_states_v1 requires exactly 16 bytes")
    fs, rs, neural_sample = _FS_RS.unpack(payload)
    if fs not in (-1, 0, 1) or rs not in (-1, 0, 1):
        raise FeedbackError("FS and RS states must be -1, 0, or +1")
    return FSRSStatesV1(fs, rs, neural_sample)


@dataclass(frozen=True)
class FeedbackPacket:
    packet_id: int
    received_s: float
    data: PrestimClassifierV1 | FSRSStatesV1


@dataclass
class FeedbackStats:
    received: int = 0
    malformed: int = 0
    duplicate: int = 0
    out_of_order: int = 0
    gaps: int = 0
    restarts: int = 0
    suspected_restart: int = 0
    poll_overruns: int = 0


class FeedbackLog:
    """Versioned JSONL in the run directory; flush only outside frame timing."""

    def __init__(self, path: Path) -> None:
        self._file = path.open("x", encoding="utf-8")
        self._pending: deque[dict[str, Any]] = deque()
        self.record("format", version=1)

    def record(self, kind: str, **fields: Any) -> None:
        if self._file.closed:
            raise FeedbackError("feedback log is closed")
        self._pending.append({"kind": kind, **fields})

    def flush(self) -> None:
        while self._pending:
            self._file.write(json.dumps(self._pending[0], allow_nan=False) + "\n")
            self._pending.popleft()
        self._file.flush()

    def __enter__(self) -> FeedbackLog:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        try:
            self.flush()
        finally:
            self._file.close()


@runtime_checkable
class FeedbackSource(Protocol):
    @property
    def config(self) -> FeedbackConfig: ...

    @property
    def clock(self) -> Clock: ...

    @property
    def packet_log(self) -> FeedbackLog: ...

    @property
    def stats(self) -> FeedbackStats: ...

    def connect(self) -> None: ...

    def poll_latest(self) -> FeedbackPacket | None:
        """Return only a newly read packet, or None (never a cached state)."""
        ...

    def close(self) -> None: ...


class _Receiver:
    def __init__(self, cfg: FeedbackConfig, clock: Clock, packet_log: FeedbackLog) -> None:
        self.config = cfg
        self.clock = clock
        self.packet_log = packet_log
        self._stats = FeedbackStats()
        self._highest: int | None = None
        self._seen: set[int] = set()
        self._out_of_order_run = 0
        self._available = False
        self._connect_attempted = False
        self._decode: Callable[[bytes], PrestimClassifierV1 | FSRSStatesV1]
        if cfg.packet_schema == "prestim_classifier_v1":
            self._decode = decode_prestim_classifier_v1
        else:
            self._decode = decode_fs_rs_states_v1
        self.packet_log.record("config", **cfg.model_dump())

    @property
    def stats(self) -> FeedbackStats:
        return FeedbackStats(**asdict(self._stats))

    def _connect(self) -> None:
        raise NotImplementedError

    def _read(self) -> tuple[bytes, float] | None:
        raise NotImplementedError

    def connect(self) -> None:
        if self._connect_attempted:
            if self.config.required and not self._available:
                raise FeedbackError("required online feedback is unavailable")
            return
        self._connect_attempted = True
        try:
            self._connect()
        except OSError as exc:
            self.packet_log.record("bind_failed", at_s=self.clock.now(), errno=exc.errno)
            if self.config.required:
                raise FeedbackError("could not bind required online feedback") from exc
        else:
            self._available = True

    def close(self) -> None:
        self._available = False

    def _track(self, sample: int) -> tuple[str, int]:
        previous = self._highest
        stride = self.config.expected_bin_samples
        if previous is not None and previous - sample > stride * self.config.restart_backjump_bins:
            self._stats.restarts += 1
            self._seen = {sample}
            self._highest = sample
            self._out_of_order_run = 0
            return "restart", 0
        if sample in self._seen:
            self._stats.duplicate += 1
            return "duplicate", 0
        self._seen.add(sample)
        if previous is not None and sample < previous:
            self._stats.out_of_order += 1
            self._out_of_order_run += 1
            return "out_of_order", 0
        missing = 0 if previous is None else (sample - previous - 1) // stride
        self._stats.gaps += missing
        self._highest = sample
        self._out_of_order_run = 0
        return "accepted", missing

    def _packet(self, payload: bytes, received_s: float) -> tuple[str, FeedbackPacket | None]:
        self._stats.received += 1
        packet_id = self._stats.received
        row = {"packet_id": packet_id, "received_s": received_s, "payload_hex": payload.hex()}
        try:
            data = self._decode(payload)
        except FeedbackError as exc:
            self._stats.malformed += 1
            self.packet_log.record("packet", **row, status="malformed", error=str(exc))
            return "malformed", None
        status, missing = self._track(data.neural_sample)
        self.packet_log.record("packet", **row, status=status, gaps=missing, data=asdict(data))
        if (
            status == "out_of_order"
            and self._out_of_order_run == self.config.suspected_restart_count
        ):
            self._stats.suspected_restart += 1
            self.packet_log.record(
                "suspected_restart",
                at_s=received_s,
                packet_id=packet_id,
                out_of_order_count=self._out_of_order_run,
            )
        return status, FeedbackPacket(packet_id, received_s, data)

    def poll_latest(self) -> FeedbackPacket | None:
        if not self._available:
            return None
        latest = None
        for _ in range(self.config.poll_limit):
            try:
                datagram = self._read()
            except OSError as exc:
                self.close()
                self.packet_log.record("read_failed", at_s=self.clock.now(), errno=exc.errno)
                raise FeedbackError("online feedback receive failed") from exc
            if datagram is None:
                return latest
            status, packet = self._packet(*datagram)
            if status == "accepted":
                latest = packet
            elif status == "restart":
                latest = None
        self._stats.poll_overruns += 1
        self.packet_log.record("poll_budget_exhausted", at_s=self.clock.now())
        return None


class UDPFeedbackSource(_Receiver):
    """Bind a single non-blocking IPv4 UDP socket for the run."""

    _socket: socket.socket | None = None

    def _connect(self) -> None:
        port = self.config.port
        if port is None:
            raise FeedbackError("UDP feedback needs an explicit port")
        host = ""
        if self.config.bind_scope == "loopback":
            host = socket.inet_ntoa(struct.pack("!I", socket.INADDR_LOOPBACK))
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setblocking(False)
            sock.bind((host, port))
        except OSError:
            sock.close()
            raise
        self._socket = sock

    def _read(self) -> tuple[bytes, float] | None:
        assert self._socket is not None
        try:
            payload, _address = self._socket.recvfrom(_MAX_DATAGRAM_BYTES)
        except BlockingIOError:
            return None
        return payload, self.clock.now()

    def close(self) -> None:
        super().close()
        sock, self._socket = self._socket, None
        if sock is not None:
            sock.close()


class SimulatedFeedbackSource(_Receiver):
    """Same receive path with scheduled host arrivals instead of a socket."""

    def __init__(self, cfg: FeedbackConfig, clock: Clock, packet_log: FeedbackLog) -> None:
        super().__init__(cfg, clock, packet_log)
        self._queue: deque[tuple[bytes, float]] = deque()

    def _connect(self) -> None:
        pass

    def send(self, payload: bytes, *, received_s: float) -> None:
        if not math.isfinite(received_s) or (self._queue and received_s < self._queue[-1][1]):
            raise ValueError("simulated arrivals must be finite and in arrival order")
        self._queue.append((payload, received_s))

    def _read(self) -> tuple[bytes, float] | None:
        if self._queue and self._queue[0][1] <= self.clock.now():
            return self._queue.popleft()
        return None


def make_feedback(
    cfg: FeedbackConfig, clock: Clock, packet_log: FeedbackLog
) -> UDPFeedbackSource | SimulatedFeedbackSource:
    if cfg.backend == "udp":
        return UDPFeedbackSource(cfg, clock, packet_log)
    return SimulatedFeedbackSource(cfg, clock, packet_log)


class ReleaseCondition(IntEnum):
    TRAIN = 0
    FS_HIGH_RS_LOW = 1
    FS_LOW_RS_HIGH = 2
    CONTROL = 3


@dataclass(frozen=True)
class DecisionWindow:
    """The delay opener and its upper sample bound in the sorter's epoch."""

    opened_s: float
    opened_sample: int | None
    min_delay_s: float
    delay_s: float

    def __post_init__(self) -> None:
        if not math.isfinite(self.opened_s) or not (
            0 <= self.min_delay_s < self.delay_s < math.inf
        ):
            raise ValueError("expected finite window start and 0 <= min_delay_s < delay_s")


@dataclass(frozen=True)
class ReleaseDecision:
    reason: str
    packet: FeedbackPacket | None

    @property
    def release(self) -> bool:
        return self.reason == "release"


def _valid_sample(sample: int | None) -> bool:
    return type(sample) is int and 0 <= sample < 2**64


def evaluate_early_release(
    source: FeedbackSource,
    window: DecisionWindow,
    condition: ReleaseCondition,
    *,
    current_sample: int | None,
) -> ReleaseDecision:
    """Poll once and audit the decision; never retry with a cached packet.

    Provide an independent upper bound on the current sample in the same
    sorter epoch as the window, or None if the alignment is unknown. This
    also bounds neural age for packets delayed before the host read them.
    """
    packet = source.poll_latest()
    now = source.clock.now()
    data = None if packet is None else packet.data
    opened_sample = window.opened_sample
    cfg = source.config
    stats = source.stats
    if condition not in (ReleaseCondition.FS_HIGH_RS_LOW, ReleaseCondition.FS_LOW_RS_HIGH):
        reason = "condition_disabled"
    elif not window.opened_s + window.min_delay_s <= now < window.opened_s + window.delay_s:
        reason = "outside_release_interval"
    elif stats.restarts:
        reason = "stream_restarted"
    elif stats.suspected_restart:
        reason = "suspected_restart"
    elif packet is None:
        reason = "no_new_packet"
    elif not isinstance(data, FSRSStatesV1):
        reason = "not_fs_rs"
    elif (
        opened_sample is None
        or current_sample is None
        or not _valid_sample(opened_sample)
        or not _valid_sample(current_sample)
        or current_sample < opened_sample
    ):
        reason = "unmapped_sample_clock"
    elif data.neural_sample <= opened_sample or packet.received_s < window.opened_s:
        reason = "pre_window_packet"
    elif not packet.received_s <= now < packet.received_s + cfg.max_age_ms / 1000:
        reason = "stale_receive_time"
    elif data.neural_sample > current_sample:
        reason = "sample_ahead_of_reference"
    elif (current_sample - data.neural_sample) * 1000 >= cfg.max_age_ms * cfg.sample_rate_hz:
        reason = "stale_neural_sample"
    elif (data.fs, data.rs) == (
        (1, -1) if condition == ReleaseCondition.FS_HIGH_RS_LOW else (-1, 1)
    ):
        reason = "release"
    else:
        reason = "state_mismatch"

    source.packet_log.record(
        "decision",
        at_s=now,
        condition=int(condition),
        **asdict(window),
        current_sample=current_sample,
        reason=reason,
        release=reason == "release",
        packet_id=None if packet is None else packet.packet_id,
    )
    return ReleaseDecision(reason, packet)
