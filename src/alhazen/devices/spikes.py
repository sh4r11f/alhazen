"""Live spike sources: a neural stream read *during* the session.

``devices/recording.py`` answers "where will the recording's files be
afterwards"; this module answers "what is the probe seeing right now". One
protocol, one real backend, one simulated sibling, a factory — the same
shape as every other device seam (architecture §4, §11):

- :class:`SpikeGLXLiveSource` connects to SpikeGLX's remote command server
  through the official SpikeGLX-CPP-SDK Python bindings, fetches the raw
  stream in a background thread, and turns it into threshold-crossing
  spikes with :mod:`alhazen.neural.detect`. The SDK is imported lazily
  inside ``connect()`` — it ships with the SDK, not on PyPI — so ``import
  alhazen`` and the whole test suite work without it.
- :class:`SimulatedSpikeSource` invents spikes from configured ground-truth
  receptive fields. It is a bus subscriber (like the automated response
  device): a stimulus event carrying ``x_dva``/``y_dva`` in its payload
  makes each simulated channel fire by its distance from that channel's RF
  centre. That is what lets the whole live pipeline — detector aside — run
  end to end, and be *asserted on* (known RF in, same RF out), with no
  hardware anywhere.

The consumer's contract is ``drain()``: everything detected since the last
drain, with times already on the **session clock** (the device owns the
stream→session mapping, ``neural/timebase.py``, exactly as the eye trackers
own theirs), plus ``covered_until`` — the session time up to which detection
is *complete*. A consumer counting spikes in a window must wait until
``covered_until`` passes the window's end; counting earlier would silently
undercount the newest flashes, which is the quiet kind of wrong this
framework exists to refuse.

Threading: the fetch thread touches shared state only under one lock, and
never touches the display, the bus, or the engine. A fault in the thread is
stored and re-raised from the next ``drain()`` call — on the session's own
thread, loudly — because a dead stream must end up in front of the
experimenter, not in a log nobody is watching.
"""

from __future__ import annotations

import json
import logging
import threading
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

import numpy as np

from alhazen.config.models import SpikeSourceConfig
from alhazen.core.clock import Clock
from alhazen.core.events import Event
from alhazen.devices.sorter_delay import (
    NO_REFERENCE,
    DelayReference,
    SorterDelay,
    Unmeasurable,
    unknown_delay,
)
from alhazen.errors import SpikeSourceError
from alhazen.neural.detect import CAR_MIN_CHANNELS, SpikeDetector
from alhazen.neural.timebase import StreamTimebase

if TYPE_CHECKING:  # pragma: no cover - typing only
    from collections.abc import Callable

log = logging.getLogger(__name__)

# SpikeGLX stream-type codes for the remote API's (js, ip) addressing:
# js 0 = the NI-DAQ stream, 1 = a OneBox, 2 = an imec probe; ip counts
# substreams within the type (probe 0, probe 1, ...).
_JS_NI, _JS_OBX, _JS_IMEC = 0, 1, 2

# Never ask the server for more than a second of samples in one fetch: a
# session that fell behind catches up in bounded bites instead of one
# giant allocation.
_MAX_FETCH_S = 1.0

# How often a conformant sorted-spike publisher must re-announce 'units'
# (docs/live-spikes.md). Every subscriber to a PUB socket is a late joiner —
# check-rig always is — so the sample rate cannot ride on a single message at
# startup and still be recoverable. One second is short against the 2 s
# default heartbeat timeout (so a joiner sees an announcement inside one
# silence budget) and long against the 200 ms heartbeat period (so
# re-announcing costs one message in five).
UNITS_REANNOUNCE_PERIOD_MS = 1000.0

# How long a consumer tolerates timed messages before the first 'units':
# two periods, so a single announcement dropped by the PUB socket is not a
# fault. The source widens this to the stream's own silence budget when that
# is longer, so a rig that widened that budget has not narrowed this one.
UNITS_GRACE_MS = 2.0 * UNITS_REANNOUNCE_PERIOD_MS


@dataclass(frozen=True)
class SpikeGap:
    """A stretch of the stream the live source knows it did not get.

    ``kind`` is ``dropped_messages`` (a sorter's sequence numbers skipped),
    ``sequence_restarted`` (they went back: how much is missing is not
    known) or ``ring_buffer`` (the recorder's buffer moved past the fetch
    cursor). ``start_sample`` to ``end_sample`` is where the missing data
    lies in the stream, ``start`` to ``end`` the same on the session clock.
    ``count`` is how many ``unit`` (messages or samples) are missing, or
    None when that is not known. The recording on disk is unaffected.
    """

    kind: str
    start_sample: int
    end_sample: int
    start: float
    end: float
    count: int | None
    unit: str

    def overlaps(self, start: float, end: float) -> bool:
        return self.start < end and start < self.end

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "start_sample": self.start_sample,
            "end_sample": self.end_sample,
            "start": self.start,
            "end": self.end,
            "count": self.count,
            "unit": self.unit,
        }


class SpikeBatch:
    """What one ``drain()`` returns: spikes on the session clock.

    ``times`` (float64 seconds) and ``channels`` (int32) are parallel
    arrays, time-ordered. ``channels`` holds dense ROW indices — 0 to
    ``n_channels − 1``, positions in the source's monitored set — never the
    hardware channel numbers, so a consumer can histogram them directly
    however sparse the monitored subset is; ``SpikeSource.channel_ids`` maps
    a row back to its hardware id for labelling. ``covered_until`` is the
    session time up to which detection is complete — None while the stream
    has produced nothing yet.

    ``gaps`` are the gaps the source learned of since the previous drain,
    carried whether or not this batch has spikes. ``gaps_known`` says
    whether the source can see gaps at all: False is "cannot tell", with
    ``gaps_unknown_reason``, and an empty ``gaps`` then says nothing. It is
    the default, so a source that does not speak of gaps claims none.

    ``delay`` is how far behind the acquisition a sorter's output is
    (``devices/sorter_delay.py``): None for a source with no sorter in it,
    otherwise measured or explicitly unknown.
    """

    def __init__(
        self,
        times: np.ndarray,
        channels: np.ndarray,
        covered_until: float | None,
        gaps: tuple[SpikeGap, ...] = (),
        gaps_known: bool = False,
        gaps_unknown_reason: str | None = None,
        delay: SorterDelay | None = None,
    ) -> None:
        if times.shape != channels.shape:
            raise ValueError(
                f"times {times.shape} and channels {channels.shape} must be parallel arrays"
            )
        self.times = times
        self.channels = channels
        self.covered_until = covered_until
        self.gaps = tuple(gaps)
        self.gaps_known = gaps_known
        self.gaps_unknown_reason = (
            None if gaps_known else gaps_unknown_reason or "this spike source does not report gaps"
        )
        self.delay = delay

    def __len__(self) -> int:
        return int(self.times.size)


def _gaps_between(
    gaps: list[SpikeGap], known: bool, start: float, end: float
) -> tuple[SpikeGap, ...] | None:
    return tuple(gap for gap in gaps if gap.overlaps(start, end)) if known else None


@runtime_checkable
class SpikeSource(Protocol):
    """The seam a live analysis consumes; backends live behind it."""

    @property
    def n_channels(self) -> int: ...

    @property
    def channel_ids(self) -> tuple[int, ...]:
        """Hardware channel id per monitored row, for labelling maps."""
        ...

    def configure(self, clock: Clock) -> None:
        """Receive the session clock (every backend stamps on it — the same
        rule the eye trackers follow, and for the same reason: one clock)."""
        ...

    def connect(self) -> None:
        """Open the stream; loud, typed errors at session build time."""
        ...

    def start(self) -> None:
        """Begin producing. Separate from connect() so check-rig can prove
        the connection without starting a background thread."""
        ...

    def drain(self) -> SpikeBatch:
        """Everything detected since the last drain. Re-raises any fault the
        background work hit, on the caller's thread."""
        ...

    def describe(self) -> str:
        """One line for logs and check-rig: what is being read, from where."""
        ...

    def close(self) -> None: ...


# ----------------------------------------------------------------------
# Channel-list parsing
# ----------------------------------------------------------------------


def parse_channels(spec: str, n_available: int) -> list[int]:
    """``"0:383"`` / ``"0,5,9"`` / ``"all"`` → explicit channel indices.

    Ranges are inclusive at both ends, matching how electrophysiologists
    write them. Order is preserved, duplicates are refused — a channel
    listed twice would silently double its spike counts downstream.
    """
    if spec == "all":
        return list(range(n_available))
    channels: list[int] = []
    for entry in spec.split(","):
        first, _, last = entry.partition(":")
        lo = int(first)
        hi = int(last) if last else lo
        if hi < lo:
            raise SpikeSourceError(f"spikes channels range {entry!r} runs backwards")
        channels.extend(range(lo, hi + 1))
    if len(set(channels)) != len(channels):
        raise SpikeSourceError(f"spikes channels {spec!r} names a channel twice")
    out_of_range = [c for c in channels if not 0 <= c < n_available]
    if out_of_range:
        raise SpikeSourceError(
            f"spikes channels {spec!r} names channels {out_of_range[:6]} but the stream "
            f"has {n_available} (0..{n_available - 1})"
        )
    return channels


def _parse_stream(stream: str) -> tuple[int, int]:
    """``"imec0"``/``"nidq"``/``"obx1"`` → the remote API's (js, ip) pair."""
    if stream == "nidq":
        return _JS_NI, 0
    if stream.startswith("imec"):
        return _JS_IMEC, int(stream[len("imec") :])
    if stream.startswith("obx"):
        return _JS_OBX, int(stream[len("obx") :])
    # The config model already validated the shape; reaching this is a bug.
    raise SpikeSourceError(f"unrecognized stream name {stream!r}")


# ----------------------------------------------------------------------
# The SpikeGLX remote connection, isolated from the rest of the backend
# ----------------------------------------------------------------------


class _SglxConnection:
    """Every ctypes call to the vendor SDK, in one small class.

    Isolated so the fetch loop above it is plain Python over numpy arrays —
    which is what lets the loop be tested against a fake connection, with
    the vendor surface reduced to the handful of calls actually used.
    """

    def __init__(self, host: str, port: int) -> None:
        self._sglx = _import_sglx()
        self._handle = self._sglx.c_sglx_createHandle()
        if not self._sglx.c_sglx_connect(self._handle, host.encode(), port):
            error = self._error()
            self.close()
            raise SpikeSourceError(
                f"could not connect to SpikeGLX at {host}:{port} ({error}) — check that "
                f"SpikeGLX is running and its command server is enabled "
                f"(Options > Command Server Settings)"
            )

    def _error(self) -> str:
        raw = self._sglx.c_sglx_getError(self._handle)
        return raw.decode(errors="replace") if raw else "no error text"

    def _call(self, name: str) -> Any:
        """An SDK function by name. Bindings older than a function do not
        have it, and that is a refusal with a remedy rather than an
        AttributeError."""
        function = getattr(self._sglx, name, None)
        if function is None:
            raise SpikeSourceError(
                f"the installed SpikeGLX bindings have no {name}: they are older than "
                f"this call. Install the current SpikeGLX-CPP-SDK Python bindings"
            )
        return function

    def version(self) -> str:
        raw = self._sglx.c_sglx_getVersion(self._handle)
        return raw.decode(errors="replace") if raw else "unknown"

    def is_running(self) -> bool:
        from ctypes import byref, c_bool

        running = c_bool()
        if not self._sglx.c_sglx_isRunning(byref(running), self._handle):
            raise SpikeSourceError(f"SpikeGLX isRunning query failed ({self._error()})")
        return bool(running.value)

    def is_saving(self) -> bool:
        """SpikeGLX's isSaving: "currently running AND saving data"."""
        from ctypes import byref, c_bool

        saving = c_bool()
        if not self._call("c_sglx_isSaving")(byref(saving), self._handle):
            raise SpikeSourceError(f"SpikeGLX isSaving query failed ({self._error()})")
        return bool(saving.value)

    def run_name(self) -> str:
        """SpikeGLX's getRunName: the run's base name."""
        from ctypes import byref, c_char_p

        name = c_char_p()
        if not self._call("c_sglx_getRunName")(byref(name), self._handle):
            raise SpikeSourceError(f"SpikeGLX getRunName query failed ({self._error()})")
        return name.value.decode(errors="replace") if name.value else ""

    def last_gt(self) -> tuple[int, int]:
        """SpikeGLX's getLastGT: the most recently used gate and trigger
        indices, (-1, -1) when no file has been written yet."""
        from ctypes import byref, c_int

        gate, trigger = c_int(), c_int()
        if not self._call("c_sglx_getLastGT")(byref(gate), byref(trigger), self._handle):
            raise SpikeSourceError(f"SpikeGLX getLastGT query failed ({self._error()})")
        return int(gate.value), int(trigger.value)

    def data_dir(self) -> str:
        """SpikeGLX's getDataDir(0): its main data directory, as that
        machine names it."""
        from ctypes import byref, c_char_p

        directory = c_char_p()
        if not self._call("c_sglx_getDataDir")(byref(directory), self._handle, 0):
            raise SpikeSourceError(f"SpikeGLX getDataDir query failed ({self._error()})")
        return directory.value.decode(errors="replace") if directory.value else ""

    def sample_rate(self, js: int, ip: int) -> float:
        rate = float(self._sglx.c_sglx_getStreamSampleRate(self._handle, js, ip))
        if rate <= 0:
            raise SpikeSourceError(
                f"SpikeGLX reports no sample rate for stream (js={js}, ip={ip}) "
                f"({self._error()}) — is that stream enabled in this run?"
            )
        return rate

    def sample_count(self, js: int, ip: int) -> int:
        return int(self._sglx.c_sglx_getStreamSampleCount(self._handle, js, ip))

    def acq_channel_counts(self, js: int, ip: int) -> list[int]:
        """The stream's acquired-channel counts by type — [AP, LF, SY] for an
        imec stream, [MN, MA, XA, DW] for the NI stream."""
        from ctypes import byref, c_int

        nval = c_int()
        if not self._sglx.c_sglx_getStreamAcqChans(byref(nval), self._handle, js, ip):
            raise SpikeSourceError(
                f"SpikeGLX channel-count query failed for stream (js={js}, ip={ip}) "
                f"({self._error()})"
            )
        return [int(self._sglx.c_sglx_getint(self._handle, i)) for i in range(nval.value)]

    def fetch(
        self, js: int, ip: int, start: int, max_samps: int, channels: list[int]
    ) -> tuple[int, np.ndarray]:
        """Samples from ``start``: (index of the first returned sample, an
        owned ``(n_samples, n_channels)`` int16 array)."""
        from ctypes import POINTER, byref, c_int, c_short, c_ulonglong

        data = POINTER(c_short)()
        n_data = c_int()
        subset = (c_int * len(channels))(*channels)
        head = int(
            self._sglx.c_sglx_fetch(
                byref(data),
                byref(n_data),
                self._handle,
                js,
                ip,
                c_ulonglong(start),
                max_samps,
                subset,
                len(channels),
                1,  # downsample 1: every sample — detection needs them all
            )
        )
        if head == 0:
            raise SpikeSourceError(f"SpikeGLX fetch failed ({self._error()})")
        count = int(n_data.value)
        if count % len(channels) != 0:
            raise SpikeSourceError(
                f"SpikeGLX fetch returned {count} values for {len(channels)} channels — "
                f"not a whole number of samples"
            )
        # Copy immediately: the buffer belongs to the SDK and is reused by
        # the next call.
        flat = np.ctypeslib.as_array(data, shape=(count,)).copy()
        return head, flat.reshape(count // len(channels), len(channels))

    def close(self) -> None:
        handle, self._handle = getattr(self, "_handle", None), None
        if handle is not None:
            self._sglx.c_sglx_close(handle)
            self._sglx.c_sglx_destroyHandle(handle)


def _import_sglx() -> Any:
    """The official bindings, or an error naming where they ship.

    The SpikeGLX remote API's Python bindings are ctypes over the SDK's own
    compiled library, distributed with the SpikeGLX-CPP-SDK — not on PyPI.
    Importing them also loads that library, so an ImportError and an
    OSError both mean the same thing to the experimenter: the SDK is not
    (fully) installed on this machine.
    """
    try:
        from sglx_pkg import sglx  # the SDK's own package layout

        return sglx
    except (ImportError, OSError):
        pass
    try:
        import sglx  # a bare sglx.py placed on the path

        return sglx
    except (ImportError, OSError) as error:
        raise SpikeSourceError(
            "the SpikeGLX remote API bindings are not available — they ship with the "
            "SpikeGLX-CPP-SDK (github.com/billkarsh/SpikeGLX-CPP-SDK), not on PyPI. Put its "
            "Python/sglx_pkg package on this machine's PYTHONPATH with the built SglxApi "
            "library beside it, or use spikes backend 'simulated'."
        ) from error


def parse_stream(stream: str) -> tuple[int, int]:
    """A stream name as the SpikeGLX remote API addresses it, (js, ip):
    ``imec0`` is (2, 0), ``nidq`` (0, 0), ``obx1`` (1, 1)."""
    return _parse_stream(stream)


def spikeglx_connection(cfg: SpikeSourceConfig) -> _SglxConnection:
    """A connection to SpikeGLX's command server, for a caller that only
    reads: version, whether a run is acquiring, a stream's rate, channel
    counts and samples (measure mode's neural check). Opening it neither
    starts nor stops an acquisition. Close it with ``close()``."""
    return _SglxConnection(cfg.host, cfg.port)


# ----------------------------------------------------------------------
# The real backend
# ----------------------------------------------------------------------


class SpikeGLXLiveSource:
    """Threshold-crossing spikes from a running SpikeGLX acquisition.

    ``connect()`` proves everything at session build time — server
    reachable, a run actually acquiring, the stream present, the channel
    list valid — so a mis-set rig fails before a subject is in the chair.
    ``start()`` then begins the background fetch loop.
    """

    # Real hardware, also when handed to build_session as an object (devices/stand_ins.py).
    is_stand_in = False

    def __init__(
        self,
        cfg: SpikeSourceConfig,
        connection_factory: Callable[[], _SglxConnection] | None = None,
    ) -> None:
        self._cfg = cfg
        self._js, self._ip = _parse_stream(cfg.stream)
        # Injectable for tests only: production always builds the real
        # connection. The seam is the connection, not the loop, so the loop
        # (cursor, gaps, timebase, detector, faults) is tested for real.
        self._connect_factory = connection_factory or (lambda: _SglxConnection(cfg.host, cfg.port))
        self._connection: _SglxConnection | None = None
        self._clock: Clock | None = None
        self._detector: SpikeDetector | None = None
        self._timebase: StreamTimebase | None = None
        self._channels: list[int] = []
        self._rate = 0.0
        self._cursor = 0
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        # Guarded by _lock:
        self._pending: list[tuple[np.ndarray, np.ndarray]] = []  # (session times, channels)
        self._covered: float | None = None
        self._fault: BaseException | None = None
        # Ring-buffer losses: new since the last drain, and every one of
        # the session.
        self._new_gaps: list[SpikeGap] = []
        self._all_gaps: list[SpikeGap] = []
        self._fetched = False

    @property
    def n_channels(self) -> int:
        return len(self._channels)

    @property
    def channel_ids(self) -> tuple[int, ...]:
        return tuple(self._channels)

    def configure(self, clock: Clock) -> None:
        self._clock = clock

    def connect(self) -> None:
        cfg = self._cfg
        connection = self._connect_factory()
        try:
            if not connection.is_running():
                raise SpikeSourceError(
                    f"SpikeGLX at {cfg.host}:{cfg.port} is connected but no acquisition is "
                    f"running — start the run in SpikeGLX before starting the session"
                )
            self._rate = connection.sample_rate(self._js, self._ip)
            counts = connection.acq_channel_counts(self._js, self._ip)
            if cfg.channels == "all":
                if self._js != _JS_IMEC:
                    raise SpikeSourceError(
                        f"spikes channels 'all' is only defined for an imec stream (it means "
                        f"the AP channels); name the channels explicitly for {cfg.stream!r}"
                    )
                # An imec stream acquires [AP, LF, SY]; the spikes live on AP.
                n_neural = counts[0]
            else:
                # The subset indexes the acquired channel table, whatever the
                # stream type; the total is what bounds it.
                n_neural = sum(counts)
            self._channels = parse_channels(cfg.channels, n_neural)
            if cfg.car and len(self._channels) < CAR_MIN_CHANNELS:
                # The detector would refuse this anyway; refused here with
                # the rig config's own vocabulary, before a session build
                # gets any further.
                raise SpikeSourceError(
                    f"spikes.car needs at least {CAR_MIN_CHANNELS} monitored channels for an "
                    f"unbiased noise estimate; channels {cfg.channels!r} selects "
                    f"{len(self._channels)} — monitor more channels or set car: false"
                )
        except BaseException:
            connection.close()
            raise
        self._connection = connection
        self._detector = SpikeDetector(
            n_channels=len(self._channels),
            rate_hz=self._rate,
            threshold_sigmas=cfg.threshold_sigmas,
            hp_window_ms=cfg.hp_window_ms,
            refractory_ms=cfg.refractory_ms,
            car=cfg.car,
        )
        self._timebase = StreamTimebase(self._rate)
        # Start reading at "now": the history before the session is the
        # recording's business, not the live map's.
        self._cursor = connection.sample_count(self._js, self._ip)
        log.info("spikes: %s", self.describe())

    def start(self) -> None:
        if self._connection is None:
            raise SpikeSourceError("spike source started before connect()")
        if self._clock is None:
            raise SpikeSourceError("spike source started before configure(clock)")
        if self._thread is not None:
            raise SpikeSourceError("spike source started twice")
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="alhazen-spikes", daemon=True)
        self._thread.start()

    # -- the background loop -------------------------------------------

    def _run(self) -> None:
        interval_s = self._cfg.fetch_interval_ms / 1000.0
        try:
            while not self._stop.is_set():
                self._poll_once()
                self._stop.wait(interval_s)
        except BaseException as error:  # stored, re-raised on the session thread
            log.exception("spike fetch thread failed")
            with self._lock:
                self._fault = error

    def _poll_once(self) -> None:
        assert self._connection is not None and self._clock is not None
        assert self._detector is not None and self._timebase is not None
        connection, clock = self._connection, self._clock
        detector, timebase = self._detector, self._timebase

        available = connection.sample_count(self._js, self._ip)
        if available <= self._cursor:
            # No new samples, but a fresh simultaneous reading of both
            # clocks — worth noting, since the offset estimator lives on
            # exactly these observations.
            with self._lock:
                timebase.note_fetch(available, clock.now())
            return

        max_fetch = max(1, int(self._rate * _MAX_FETCH_S))
        while available > self._cursor and not self._stop.is_set():
            want = min(available - self._cursor, max_fetch)
            head, chunk = connection.fetch(self._js, self._ip, self._cursor, want, self._channels)
            t_after = clock.now()
            if head > self._cursor:
                # The server's ring buffer moved past our cursor: samples
                # are gone for the live map (the recording still has them).
                # Logged, and the detector's continuity state is
                # reset so it cannot stitch across the hole.
                lost = head - self._cursor
                log.warning(
                    "spike stream fell behind: lost %d samples (%.0f ms) to the ring buffer",
                    lost,
                    1000.0 * lost / self._rate,
                )
                detector.reset()
            lost_from = self._cursor if head > self._cursor else None
            samples, channel_rows = detector.process(chunk, head)
            self._cursor = head + chunk.shape[0]
            with self._lock:
                self._fetched = True
                timebase.note_fetch(self._cursor, t_after)
                if lost_from is not None:
                    # Carried to the consumer, not only logged: a window
                    # that spans it holds fewer spikes than the brain fired.
                    gap = SpikeGap(
                        "ring_buffer",
                        lost_from,
                        head,
                        timebase.sample_to_session(lost_from),
                        timebase.sample_to_session(head),
                        head - lost_from,
                        "samples",
                    )
                    self._new_gaps.append(gap)
                    self._all_gaps.append(gap)
                if samples.size:
                    # Mapped to session seconds here, with the offset the
                    # timebase holds *now*. Channel values stay ROW indices
                    # (0..n_channels-1); channel_ids carries the hardware
                    # numbers for anything that labels a map.
                    self._pending.append((timebase.to_session(samples), channel_rows))
                if detector.emitted_until >= 0:
                    self._covered = timebase.sample_to_session(detector.emitted_until)

    # -- the session-side surface --------------------------------------

    def drain(self) -> SpikeBatch:
        with self._lock:
            if self._fault is not None:
                fault, self._fault = self._fault, None
                raise SpikeSourceError(f"the spike fetch thread died: {fault}") from fault
            if self._thread is not None and not self._thread.is_alive() and not self._stop.is_set():
                raise SpikeSourceError(
                    "the spike fetch thread is no longer running and left no error — "
                    "the live map has stopped updating"
                )
            batches, self._pending = self._pending, []
            covered = self._covered
            gaps, self._new_gaps = tuple(self._new_gaps), []
            # Before the first fetch nothing has been read, and "no gaps"
            # would be a claim about data that was never asked for.
            said: dict[str, Any] = {
                "gaps": gaps,
                "gaps_known": self._fetched,
                "gaps_unknown_reason": "nothing has been fetched from the stream yet",
            }
        if not batches:
            return SpikeBatch(
                np.empty(0, dtype=np.float64), np.empty(0, dtype=np.int32), covered, **said
            )
        times = np.concatenate([t for t, _ in batches])
        channels = np.concatenate([c for _, c in batches])
        order = np.argsort(times, kind="stable")
        return SpikeBatch(times[order], channels[order], covered, **said)

    def gaps_between(self, start: float, end: float) -> tuple[SpikeGap, ...] | None:
        """Every gap of the session, drained or not yet, that touches the
        session-time window; None while nothing has been fetched."""
        with self._lock:
            return _gaps_between(self._all_gaps, self._fetched, start, end)

    def summary(self) -> dict[str, Any]:
        """For session.json: what the live source missed."""
        with self._lock:
            return {
                "backend": "spikeglx",
                "gaps_known": self._fetched,
                "gaps": len(self._all_gaps),
                "samples_lost": sum(gap.count or 0 for gap in self._all_gaps),
                "sorter_delay": None,
            }

    def describe(self) -> str:
        return (
            f"spikeglx at {self._cfg.host}:{self._cfg.port} — {self._cfg.stream} @ "
            f"{self._rate:g} Hz, {len(self._channels)} channels, threshold "
            f"{self._cfg.threshold_sigmas:g}σ"
        )

    def close(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=2.0)
            if thread.is_alive():  # pragma: no cover - a hung socket
                log.error("spike fetch thread did not stop within 2 s; abandoning it")
        connection, self._connection = self._connection, None
        if connection is not None:
            connection.close()


# ----------------------------------------------------------------------
# The sorted-unit stream
# ----------------------------------------------------------------------


class _ZmqSubscriber:
    """A ZeroMQ SUB socket, reduced to the two calls the source makes.

    Isolated for the same reason ``_SglxConnection`` is: the loop above it
    is then plain Python over bytes, and a test drives it with a queue.
    """

    def __init__(self, address: str) -> None:
        try:
            import zmq
        except ImportError as error:
            raise SpikeSourceError(
                "pyzmq is not installed, and the sorted_stream spike backend needs it — "
                "pip install 'alhazen-vision[zmq]'"
            ) from error
        self._zmq = zmq
        # A process-wide shared context, never terminated here: it is shared
        # with anything else in the process using zmq, and the socket's own
        # close() is what releases this device's resources.
        self._context: Any = zmq.Context.instance()
        self._socket = self._context.socket(zmq.SUB)
        try:
            self._socket.setsockopt(zmq.SUBSCRIBE, b"")  # every message; the sorter filters nothing
            # Bound our own inbound queue. A PUB socket drops for a slow
            # subscriber rather than blocking, so an unbounded queue would only
            # let the session fall further behind; a few seconds at the
            # contract's 10 Hz is all a live map can use anyway. Drops are
            # invisible at this layer, which is why the wire contract carries an
            # optional `seq` and the source counts gaps in it.
            self._socket.setsockopt(zmq.RCVHWM, 1000)
            self._socket.connect(address)
            self._poller = zmq.Poller()
            self._poller.register(self._socket, zmq.POLLIN)
        except BaseException:
            self._socket.close(linger=0)
            raise

    def recv(self, timeout_ms: float) -> list[bytes] | None:
        # zmq's poller counts whole milliseconds, and 0 means "return at
        # once" rather than "block forever" — which is what the caller's
        # drain-until-empty loop wants.
        if not self._poller.poll(int(timeout_ms)):
            return None
        frames: list[bytes] = self._socket.recv_multipart(self._zmq.NOBLOCK)
        return frames

    def close(self) -> None:
        self._poller.unregister(self._socket)
        self._socket.close(linger=0)


class SortedStreamSource:
    """Sorted spikes published live by an external sorter, over ZeroMQ.

    Where :class:`SpikeGLXLiveSource` reads raw samples and detects
    threshold crossings itself, this one consumes units somebody else
    already sorted. The consequence for the ``SpikeBatch`` contract is that
    **rows are units, not channels**, and the row map only ever grows: a
    unit that appears mid-session gets a new row rather than renumbering the
    old ones, so a consumer's per-row history stays valid for the whole
    session. ``channel_ids`` maps a row back to its unit id.

    The wire contract is in ``docs/live-spikes.md``. Two of its rules are
    load-bearing here:

    - the sample rate rides on the ``units`` message, which the publisher
      must **re-announce** at least every
      :data:`UNITS_REANNOUNCE_PERIOD_MS`, because ``StreamTimebase``
      refuses a rate of zero and a timebase built on one would place every
      spike at the same instant. A subscriber that joins mid-stream — and
      every subscriber to a PUB socket does — therefore hears timed
      messages before its first ``units``. Those are *held*, not refused:
      they are replayed once the rate arrives, so nothing is lost and
      nothing is placed on a clock that does not exist yet. Only a stream
      that stays un-announced past the grace window is a fault, and that
      one is genuinely non-conformant rather than merely early;
    - the publisher heartbeats even when nothing fires, so a sorter that
      died is distinguishable from a quiet brain. Silence past
      ``heartbeat_timeout_ms`` is a fault, re-raised on the session thread
      from ``drain()`` like every other device fault.
    """

    # Real hardware, also when handed to build_session as an object (devices/stand_ins.py).
    is_stand_in = False

    def __init__(
        self,
        cfg: SpikeSourceConfig,
        subscriber_factory: Callable[[], Any] | None = None,
        reference_connection_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._cfg = cfg
        # What the sorter's delay is measured against; None, the default,
        # and the delay is unknown (devices/sorter_delay.py).
        self._reference: DelayReference | None = (
            DelayReference(cfg.delay_reference, reference_connection_factory)
            if cfg.delay_reference is not None
            else None
        )
        # Injectable for tests only, exactly as the SpikeGLX backend injects
        # its connection: the seam is the socket, so the loop above it — the
        # row map, the timebase, the watchdog, the fault path — is tested
        # for real.
        self._subscriber_factory = subscriber_factory or (lambda: _ZmqSubscriber(cfg.address))
        self._subscriber: Any | None = None
        self._clock: Clock | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        # Guarded by _lock:
        self._timebase: StreamTimebase | None = None
        self._rows: dict[int, int] = {}  # unit id -> row
        self._ids: list[int] = []  # row -> unit id
        self._pending: list[tuple[np.ndarray, np.ndarray]] = []
        self._covered: float | None = None
        self._fault: BaseException | None = None
        self._last_heard: float | None = None
        # Timed messages heard before the first 'units', with the session
        # time each arrived at, and when the wait started. Bounded by the
        # grace window below: past it the stream faults, so this cannot grow
        # without end.
        self._deferred: list[tuple[str, dict[str, Any], list[bytes], float]] = []
        self._awaiting_units_since: float | None = None
        self._last_seq: int | None = None
        self._seq_seen = False
        self._dropped = 0
        # Gaps: new since the last drain, and every one of the session.
        # _seq_lost is why gaps stopped being visible, once they have.
        self._new_gaps: list[SpikeGap] = []
        self._all_gaps: list[SpikeGap] = []
        self._seq_lost: str | None = None
        self._last_covered_sample: int | None = None
        self._timed_heard = 0
        # Delay: the stream the sorter names, the newest message's delay
        # (seconds, half-width) or why it has none, what was measured since
        # the last drain, and the session's.
        self._stream_named: str | None = None
        self._delay_latest: tuple[float, float] | None = None
        self._delay_reason: str | None = None
        self._delays_new: list[float] = []
        self._unmeasured_new = 0
        self._delays_all: list[float] = []
        self._unmeasured_reasons: Counter[str] = Counter()

    # -- the SpikeSource surface ---------------------------------------

    @property
    def n_channels(self) -> int:
        with self._lock:
            return len(self._ids)

    @property
    def channel_ids(self) -> tuple[int, ...]:
        """Unit id per row, in first-seen order."""
        with self._lock:
            return tuple(self._ids)

    @property
    def dropped_messages(self) -> int | None:
        """Messages the sequence numbers say went missing, or None when the
        publisher sends no sequence numbers and drops cannot be detected."""
        with self._lock:
            return self._dropped if self._seq_seen else None

    @property
    def awaiting_units(self) -> bool:
        """Whether the stream is publishing but has not announced ``units``.

        True only in the window between the first timed message and the
        first ``units``; it is what lets ``check-rig`` say *the sorter never
        re-announced units* rather than *nothing is publishing*, which are
        different rig faults with different fixes.
        """
        with self._lock:
            return self._awaiting_units_since is not None

    @property
    def _units_grace_ms(self) -> float:
        return max(UNITS_GRACE_MS, self._cfg.heartbeat_timeout_ms)

    def configure(self, clock: Clock) -> None:
        self._clock = clock
        if self._reference is not None:
            self._reference.configure(clock)

    def poll_reference_once(self) -> None:
        """One query of the delay reference, for a caller that polls by
        hand (check-rig, tests). Nothing happens without a reference."""
        if self._reference is not None:
            self._reference.poll_once()

    def message_age_s(self, now: float) -> float | None:
        """How long ago the last message arrived. Not the sorter's delay:
        a sorter a second behind that publishes every 200 ms reads 0.2 s
        here at most."""
        with self._lock:
            return None if self._last_heard is None else now - self._last_heard

    def connect(self) -> None:
        # Note what a SUB socket can and cannot prove: connect() succeeds
        # against an endpoint nobody is publishing on, so unlike the
        # SpikeGLX backend this one cannot verify the far end here. Whether
        # the sorter is actually publishing is answered by listening, which
        # is what check-rig does.
        self._subscriber = self._subscriber_factory()
        log.info("spikes: %s", self.describe())

    def start(self) -> None:
        if self._subscriber is None:
            raise SpikeSourceError("the sorted stream was started before connect()")
        if self._clock is None:
            raise SpikeSourceError("the sorted stream was started before configure(clock)")
        if self._thread is not None:
            raise SpikeSourceError("the sorted stream was started twice")
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="alhazen-sorted", daemon=True)
        self._thread.start()
        if self._reference is not None:
            self._reference.start()

    def _run(self) -> None:
        interval_s = self._cfg.fetch_interval_ms / 1000.0
        try:
            while not self._stop.is_set():
                self.poll_once()
                self._stop.wait(interval_s)
        except BaseException as error:  # stored, re-raised on the session thread
            log.exception("sorted spike stream thread failed")
            with self._lock:
                self._fault = error

    def poll_once(self) -> None:
        """Receive everything waiting, then check the watchdog.

        Public, unlike the SpikeGLX backend's, because two callers outside
        the background thread drive it: ``check-rig`` listens for a units
        message without starting a thread, and the tests do the same.
        """
        subscriber = self._subscriber
        if subscriber is None:
            raise SpikeSourceError("the sorted stream was polled before connect()")
        clock = self._clock
        if clock is None:
            raise SpikeSourceError("the sorted stream was polled before configure(clock)")

        now = clock.now()
        with self._lock:
            # The watchdog starts at the first poll rather than at connect(),
            # because connect() runs before configure(clock) and there is no
            # clock to start it from until then.
            if self._last_heard is None:
                self._last_heard = now

        while True:
            frames = subscriber.recv(timeout_ms=0)
            # Read the clock after the receive, never before: the message
            # existed by the time it arrived, so "after" bounds the error on
            # the one side StreamTimebase's minimum removes.
            now = clock.now()
            if frames is None:
                break
            self._handle(frames, now)

        with self._lock:
            silent_s = now - (self._last_heard if self._last_heard is not None else now)
            if silent_s * 1000.0 > self._cfg.heartbeat_timeout_ms and self._fault is None:
                # A sorter that stopped publishing must not read as "the
                # neurons went quiet". Raised from drain(), on the session
                # thread, so it reaches the experimenter either way.
                self._fault = SpikeSourceError(
                    f"no heartbeat from the sorted stream at {self._cfg.address} for "
                    f"{silent_s:.1f} s (limit {self._cfg.heartbeat_timeout_ms:g} ms) — "
                    f"the sorter has stopped publishing"
                )
            if self._awaiting_units_since is not None and self._fault is None:
                # The other half of the same argument: a stream that is
                # publishing but never announces its sample rate is not
                # silent, and must not read as a quiet brain either. It is a
                # non-conformant sorter, and every spike it sends is
                # unplaceable until it says so.
                waited_s = now - self._awaiting_units_since
                if waited_s * 1000.0 > self._units_grace_ms:
                    self._fault = SpikeSourceError(
                        f"the sorted stream at {self._cfg.address} has been publishing for "
                        f"{waited_s:.1f} s without ever announcing 'units' (limit "
                        f"{self._units_grace_ms:g} ms) — the sorter never re-announced units. "
                        f"The contract requires a 'units' message at least every "
                        f"{UNITS_REANNOUNCE_PERIOD_MS:g} ms because every subscriber joins "
                        f"mid-stream; without one the sample rate is unknown and every spike "
                        f"would land at the same instant (see docs/live-spikes.md)"
                    )

    # -- one message ---------------------------------------------------

    def _handle(self, frames: list[bytes], now: float) -> None:
        try:
            header = json.loads(frames[0])
        except (ValueError, IndexError) as error:
            raise SpikeSourceError(
                f"the sorted stream at {self._cfg.address} sent a message whose first frame "
                f"is not a JSON header ({error})"
            ) from error
        kind = header.get("type")
        named = header.get("stream") if isinstance(header, dict) else None
        if isinstance(named, str) and named.strip():
            with self._lock:
                self._stream_named = named.strip()
        if kind == "units":
            self._handle_units(header, now)
            self._replay_deferred()
        elif kind in ("spikes", "heartbeat"):
            self._handle_timed(kind, header, frames, now)
        else:
            raise SpikeSourceError(
                f"the sorted stream at {self._cfg.address} sent an unknown message type "
                f"{kind!r}; this consumer understands 'units', 'spikes' and 'heartbeat' "
                f"(see docs/live-spikes.md)"
            )

    def _handle_units(self, header: dict[str, Any], now: float) -> None:
        rate = header.get("sample_rate_hz")
        if rate is None or float(rate) <= 0:
            raise SpikeSourceError(
                f"the sorted stream at {self._cfg.address} sent a 'units' message with "
                f"sample_rate_hz={rate!r}; it must be positive, because it is the only "
                f"place the stream's sample rate is published"
            )
        with self._lock:
            self._note_heard(now)
            if self._timebase is None:
                self._timebase = StreamTimebase(float(rate))
            elif float(rate) != self._timebase.rate_hz:
                # A rate that changed mid-session means a different
                # acquisition, and every sample placed so far belongs to the
                # old one.
                raise SpikeSourceError(
                    f"the sorted stream at {self._cfg.address} changed sample rate from "
                    f"{self._timebase.rate_hz:g} to {float(rate):g} Hz mid-session — "
                    f"restart the session when the acquisition restarts"
                )
            for unit in header.get("unit_ids", []):
                self._row_for(int(unit))

    def _handle_timed(
        self, kind: str, header: dict[str, Any], frames: list[bytes], now: float
    ) -> None:
        with self._lock:
            timebase = self._timebase
            if timebase is None:
                # A late joiner's normal first minutes, not an error. Hold the
                # message with the time it arrived and wait for the sorter's
                # next re-announcement; _replay_deferred puts these back
                # through this method, in arrival order, once the rate is
                # known. Nothing is placed on a clock that does not exist,
                # and nothing is thrown away either. poll_once faults if the
                # announcement never comes.
                if self._awaiting_units_since is None:
                    self._awaiting_units_since = now
                self._note_heard(now)
                if self._fault is None:
                    # Once the grace has expired the stream is over; still
                    # holding its messages would grow without bound until
                    # somebody calls drain() and finds out.
                    self._deferred.append((kind, header, frames, now))
                return
        covered = int(header["covered_until_sample"])
        samples, units = self._decode_spikes(header, frames) if kind == "spikes" else (None, None)

        with self._lock:
            self._note_heard(now)
            try:
                timebase.note_fetch(covered, now)
            except ValueError as error:
                raise SpikeSourceError(
                    f"the sorted stream at {self._cfg.address}: {error}"
                ) from error
            self._note_sequence(header.get("seq"), covered, timebase)
            self._note_delay(covered, now, timebase.rate_hz)
            self._last_covered_sample = covered
            self._timed_heard += 1
            self._covered = timebase.sample_to_session(covered)
            if samples is not None and units is not None and samples.size:
                rows = np.fromiter(
                    (self._row_for(int(unit)) for unit in units), np.int32, count=units.size
                )
                # Mapped to session seconds here, with the offset the
                # timebase holds now — the same rule the SpikeGLX backend
                # follows, and the reason drain() re-sorts.
                self._pending.append((timebase.to_session(samples), rows))

    def _replay_deferred(self) -> None:
        """Put the pre-``units`` messages back through the normal path.

        In arrival order, each with the session time it actually arrived at,
        so the offset estimator sees the same pairs of readings it would
        have seen had the announcement come first — a replayed heartbeat is
        not a fresh observation of the two clocks. Called right after a
        ``units`` message, so the timebase exists and none of these can
        defer again.
        """
        with self._lock:
            deferred, self._deferred = self._deferred, []
            self._awaiting_units_since = None
        if not deferred:
            return
        log.info(
            "sorted stream at %s: placing %d message(s) heard before its first 'units'",
            self._cfg.address,
            len(deferred),
        )
        for kind, header, frames, arrived in deferred:
            self._handle_timed(kind, header, frames, arrived)

    def _decode_spikes(
        self, header: dict[str, Any], frames: list[bytes]
    ) -> tuple[np.ndarray | None, np.ndarray | None]:
        n = int(header.get("n", 0))
        if n == 0:
            return None, None
        if len(frames) < 3:
            raise SpikeSourceError(
                f"the sorted stream at {self._cfg.address} sent a 'spikes' header claiming "
                f"{n} spikes but only {len(frames)} frame(s); it must carry three: the "
                f"header, int64 sample indices, int32 unit ids"
            )
        try:
            samples = np.frombuffer(frames[1], dtype=np.int64)
            units = np.frombuffer(frames[2], dtype=np.int32)
        except ValueError as error:
            raise SpikeSourceError(
                f"the sorted stream at {self._cfg.address} sent 'spikes' frames that are "
                f"not whole int64/int32 arrays ({error})"
            ) from error
        if samples.size != n or units.size != n:
            raise SpikeSourceError(
                f"the sorted stream at {self._cfg.address} sent a 'spikes' header claiming "
                f"n = {n} but frames carrying {samples.size} sample indices and "
                f"{units.size} unit ids"
            )
        return samples, units

    def _note_heard(self, now: float) -> None:
        """Advance the silence watchdog — never backwards.

        A replayed message carries the time it originally arrived, which is
        older than the ``units`` message that released it. Letting that move
        ``_last_heard`` back would make a stream that has been heartbeating
        the whole time look as if it had gone quiet, on exactly the rigs
        where the late-joiner path runs. Caller holds the lock.
        """
        if self._last_heard is None or now > self._last_heard:
            self._last_heard = now

    def _note_sequence(self, seq: Any, covered: int, timebase: StreamTimebase) -> None:
        """Record what the publisher's sequence numbers say went missing.

        Optional in the contract, and the only way to notice a drop at all:
        a PUB socket discards for a slow subscriber without telling either
        end, and a lost 'spikes' message would otherwise just undercount a
        decoder's features. A skip is a gap between the coverage of the
        last message heard and this one's, and it is kept for the next
        drain whether or not that drain has spikes. Caller holds the lock.
        """
        if seq is None:
            if self._seq_seen and self._seq_lost is None:
                self._seq_lost = (
                    "the sorter stopped numbering its messages (seq), so drops can no "
                    "longer be seen"
                )
                log.warning("sorted stream at %s: %s", self._cfg.address, self._seq_lost)
            return
        if isinstance(seq, bool) or not isinstance(seq, (int, float)) or seq != int(seq):
            raise SpikeSourceError(
                f"the sorted stream at {self._cfg.address} sent seq={seq!r}; it must be a "
                f"whole number that goes up by one per message (see docs/live-spikes.md)"
            )
        value = int(seq)
        self._seq_lost = None
        last, since = self._last_seq, self._last_covered_sample
        if last is not None and since is not None and value != last + 1:
            if value > last + 1:
                missing: int | None = value - last - 1
                kind = "dropped_messages"
                self._dropped += value - last - 1
                log.warning(
                    "sorted stream at %s dropped %d message(s) (seq %d -> %d)",
                    self._cfg.address,
                    missing,
                    last,
                    value,
                )
            else:
                # The numbers went back or repeated: the publisher restarted
                # or renumbered. Something may be missing between the two
                # messages, and how much is not known.
                missing, kind = None, "sequence_restarted"
                log.warning(
                    "sorted stream at %s: seq went from %d to %d; what was lost between "
                    "them is not known",
                    self._cfg.address,
                    last,
                    value,
                )
            gap = SpikeGap(
                kind,
                since,
                covered,
                timebase.sample_to_session(since),
                timebase.sample_to_session(covered),
                missing,
                "messages",
            )
            self._new_gaps.append(gap)
            self._all_gaps.append(gap)
        self._seq_seen = True
        self._last_seq = value

    def _note_delay(self, covered: int, arrived: float, rate: float) -> None:
        """Measure this message's delay against the reference, or record
        why it cannot be. Never from the message's arrival alone, and never
        from anything the sorter says about time. Caller holds the lock."""
        try:
            reference = self._reference
            if reference is None:
                raise Unmeasurable(NO_REFERENCE)
            if self._stream_named is None:
                raise Unmeasurable(
                    f"the sorter has not named the stream its samples count (a 'stream' "
                    f"key), so they cannot be compared with {reference.stream}"
                )
            if self._stream_named != reference.stream:
                raise Unmeasurable(
                    f"the sorter's samples count {self._stream_named} and the reference "
                    f"is {reference.stream}"
                )
            self._delay_latest = reference.measure(covered, arrived, rate)
        except Unmeasurable as why:
            self._delay_latest, self._delay_reason = None, str(why)
            self._unmeasured_new += 1
            self._unmeasured_reasons[str(why)] += 1
            return
        self._delay_reason = None
        self._delays_new.append(self._delay_latest[0])
        self._delays_all.append(self._delay_latest[0])

    def _gaps_said(self) -> dict[str, Any]:
        """What a batch says of gaps. Caller holds the lock."""
        gaps, self._new_gaps = tuple(self._new_gaps), []
        reason = self._gaps_unknown_reason()
        return {"gaps": gaps, "gaps_known": reason is None, "gaps_unknown_reason": reason}

    def _gaps_unknown_reason(self) -> str | None:
        if self._seq_lost is not None:
            return self._seq_lost
        if self._seq_seen:
            return None
        if not self._timed_heard:
            return "no timed message has been heard yet"
        return "the sorter sends no sequence numbers (seq), so drops cannot be seen"

    def _delay_said(self, drained: bool) -> SorterDelay:
        """The delay as of now. ``drained`` empties the since-last-drain
        counts. Caller holds the lock."""
        measured, unmeasured = list(self._delays_new), self._unmeasured_new
        if drained:
            self._delays_new, self._unmeasured_new = [], 0
        if self._delay_latest is None:
            reason = self._delay_reason or (
                NO_REFERENCE if self._reference is None else "no timed message has been heard yet"
            )
            return unknown_delay(reason, len(measured), unmeasured)
        delay, half = self._delay_latest
        assert self._reference is not None
        return SorterDelay(
            True,
            delay_ms=round(delay * 1000.0, 3),
            uncertainty_ms=round(half * 1000.0, 3),
            worst_ms=round(max(measured, default=delay) * 1000.0, 3),
            messages=len(measured),
            unmeasured=unmeasured,
            provenance={**self._reference.provenance(), "sorter_stream": self._stream_named},
        )

    @property
    def sorter_delay(self) -> SorterDelay:
        """The newest timed message's delay, measured or unknown, without
        draining anything."""
        with self._lock:
            return self._delay_said(drained=False)

    def gaps_between(self, start: float, end: float) -> tuple[SpikeGap, ...] | None:
        """Every gap of the session, drained or not yet, that touches the
        session-time window; None when gaps cannot be seen."""
        with self._lock:
            return _gaps_between(self._all_gaps, self._gaps_unknown_reason() is None, start, end)

    def summary(self) -> dict[str, Any]:
        """For session.json: the sorter's delay over the session and what
        the live source missed."""
        with self._lock:
            delays = np.asarray(self._delays_all, dtype=np.float64) * 1000.0
            unmeasured = sum(self._unmeasured_reasons.values())
            reason = self._gaps_unknown_reason()
            return {
                "backend": "sorted_stream",
                "gaps_known": reason is None,
                "gaps_unknown_reason": reason,
                "gaps": len(self._all_gaps),
                "dropped_messages": self._dropped if self._seq_seen else None,
                "sequence_restarts": sum(
                    gap.kind == "sequence_restarted" for gap in self._all_gaps
                ),
                "sorter_delay": {
                    "measured_messages": int(delays.size),
                    "unmeasured_messages": unmeasured,
                    "min_ms": round(float(delays.min()), 3) if delays.size else None,
                    "median_ms": round(float(np.median(delays)), 3) if delays.size else None,
                    "max_ms": round(float(delays.max()), 3) if delays.size else None,
                    "unmeasured_because": dict(self._unmeasured_reasons),
                    "provenance": (
                        {**self._reference.provenance(), "sorter_stream": self._stream_named}
                        if self._reference is not None
                        else None
                    ),
                },
            }

    def _row_for(self, unit: int) -> int:
        """The row for a unit id, assigning the next one on first sight.
        Caller holds the lock."""
        row = self._rows.get(unit)
        if row is None:
            row = len(self._ids)
            self._rows[unit] = row
            self._ids.append(unit)
        return row

    # -- the session-side surface --------------------------------------

    def drain(self) -> SpikeBatch:
        with self._lock:
            if self._fault is not None:
                fault, self._fault = self._fault, None
                if isinstance(fault, SpikeSourceError):
                    raise fault
                raise SpikeSourceError(
                    f"the sorted stream at {self._cfg.address} failed: {fault}"
                ) from fault
            if self._thread is not None and not self._thread.is_alive() and not self._stop.is_set():
                raise SpikeSourceError(
                    "the sorted stream's reader thread is no longer running and left no "
                    "error — the live map has stopped updating"
                )
            batches, self._pending = self._pending, []
            covered = self._covered
            # Gaps and delay ride on every batch, an empty one included: a
            # drop between two silent heartbeats is still a hole in the
            # window a consumer is about to count.
            said = {**self._gaps_said(), "delay": self._delay_said(drained=True)}
        if not batches:
            return SpikeBatch(
                np.empty(0, dtype=np.float64), np.empty(0, dtype=np.int32), covered, **said
            )
        times = np.concatenate([t for t, _ in batches])
        rows = np.concatenate([r for _, r in batches])
        # The offset estimate moves between fetches, so batches appended
        # later can carry earlier session times. Sorting here is what makes
        # the batch's time order true rather than merely usual.
        order = np.argsort(times, kind="stable")
        return SpikeBatch(times[order], rows[order], covered, **said)

    def describe(self) -> str:
        return self._describe(with_delay=True)

    def _describe(self, with_delay: bool) -> str:
        with self._lock:
            rate = self._timebase.rate_hz if self._timebase is not None else None
            units = len(self._ids)
            dropped = self._dropped if self._seq_seen else None
            waiting = self._awaiting_units_since is not None
            delay = self._delay_said(drained=False)
        if rate is None:
            state = "publishing, waiting for it to re-announce units" if waiting else "connected"
            return f"sorted_stream at {self._cfg.address} — {state}, no units message yet"
        drops = f"{dropped} dropped" if dropped is not None else "drops undetectable (no seq)"
        stream = f"sorted_stream at {self._cfg.address} — {units} units @ {rate:g} Hz, {drops}"
        return f"{stream}, {delay.describe()}" if with_delay else stream

    def describe_stream(self) -> str:
        """``describe()`` without the delay, for a caller that states the
        delay itself."""
        return self._describe(with_delay=False)

    def close(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=2.0)
            if thread.is_alive():  # pragma: no cover - a hung socket
                log.error("sorted stream reader did not stop within 2 s; abandoning it")
        if self._reference is not None:
            self._reference.close()
        subscriber, self._subscriber = self._subscriber, None
        if subscriber is not None:
            subscriber.close()


# ----------------------------------------------------------------------
# The simulated sibling
# ----------------------------------------------------------------------


class SimulatedSpikeSource:
    """Ground-truth receptive fields, spiking to the session's own stimuli.

    A bus subscriber: when the configured stimulus event fires, each
    simulated channel emits a Poisson burst scaled by the Gaussian distance
    between the flash and that channel's RF centre, after a fixed latency.
    Between stimuli every channel ticks along at its baseline rate. Seeded,
    so a test can assert the recovered map's peak, not just its existence.
    """

    # A fake implementation: a session on it measures nothing (devices/stand_ins.py).
    is_stand_in = True

    def __init__(self, cfg: SpikeSourceConfig) -> None:
        self._cfg = cfg
        self._rng = np.random.default_rng(cfg.sim_seed)
        self._clock: Clock | None = None
        if cfg.sim_rf_centers_dva is not None:
            self._centers = np.asarray(cfg.sim_rf_centers_dva, dtype=np.float64)
        else:
            self._centers = _spiral_layout(cfg.sim_channels)
        # Spikes whose time is still in the future (latency puts them
        # there); released by drain() once the clock passes them.
        self._future_times: list[np.ndarray] = []
        self._future_channels: list[np.ndarray] = []
        self._baseline_from: float | None = None

    @property
    def n_channels(self) -> int:
        return self._cfg.sim_channels

    @property
    def channel_ids(self) -> tuple[int, ...]:
        return tuple(range(self.n_channels))

    @property
    def rf_centers_dva(self) -> np.ndarray:
        """The ground truth, ``(n_channels, 2)`` — what a test asserts the
        recovered map against."""
        return self._centers.copy()

    def configure(self, clock: Clock) -> None:
        self._clock = clock

    def connect(self) -> None:
        return  # nothing to open

    def start(self) -> None:
        if self._clock is None:
            raise SpikeSourceError("simulated spike source started before configure(clock)")
        self._baseline_from = self._clock.now()

    def on_event(self, event: Event) -> None:
        """The bus subscription: respond to the configured stimulus event."""
        if event.name != self._cfg.sim_respond_to:
            return
        x = event.payload.get("x_dva")
        y = event.payload.get("y_dva")
        if x is None or y is None:
            # Configured to respond to an event that carries no position:
            # that is a wiring mistake, and inventing a flat response for it
            # would draw a map of nothing and call it data.
            raise SpikeSourceError(
                f"simulated spike source responds to {event.name!r}, but its payload has no "
                f"x_dva/y_dva — point sim_respond_to at an event that carries the flash "
                f"position"
            )
        cfg = self._cfg
        duration_s = cfg.sim_duration_ms / 1000.0
        distance_sq = ((self._centers - np.array([x, y])) ** 2).sum(axis=1)
        rates = cfg.sim_peak_hz * np.exp(-distance_sq / (2.0 * cfg.sim_rf_sigma_dva**2))
        counts = self._rng.poisson(rates * duration_s)
        total = int(counts.sum())
        if total == 0:
            return
        start = event.t + cfg.sim_latency_ms / 1000.0
        times = start + self._rng.uniform(0.0, duration_s, size=total)
        channels = np.repeat(np.arange(self.n_channels, dtype=np.int32), counts)
        self._future_times.append(times)
        self._future_channels.append(channels)

    def drain(self) -> SpikeBatch:
        if self._clock is None or self._baseline_from is None:
            raise SpikeSourceError("simulated spike source drained before start()")
        now = self._clock.now()

        times_parts: list[np.ndarray] = []
        channel_parts: list[np.ndarray] = []

        # Baseline firing over the interval since the last drain.
        elapsed = max(0.0, now - self._baseline_from)
        if elapsed > 0 and self._cfg.sim_baseline_hz > 0:
            counts = self._rng.poisson(self._cfg.sim_baseline_hz * elapsed, self.n_channels)
            total = int(counts.sum())
            if total:
                times_parts.append(self._baseline_from + self._rng.uniform(0, elapsed, total))
                channel_parts.append(np.repeat(np.arange(self.n_channels, dtype=np.int32), counts))
        self._baseline_from = now

        # Evoked spikes whose time has arrived; the rest stay queued.
        held_times: list[np.ndarray] = []
        held_channels: list[np.ndarray] = []
        for times, channels in zip(self._future_times, self._future_channels, strict=True):
            due = times <= now
            if due.any():
                times_parts.append(times[due])
                channel_parts.append(channels[due])
            if (~due).any():
                held_times.append(times[~due])
                held_channels.append(channels[~due])
        self._future_times, self._future_channels = held_times, held_channels

        if not times_parts:
            return SpikeBatch(np.empty(0, np.float64), np.empty(0, np.int32), now, gaps_known=True)
        times = np.concatenate(times_parts)
        channels = np.concatenate(channel_parts)
        order = np.argsort(times, kind="stable")
        # Generated here, so nothing can have been lost on the way.
        return SpikeBatch(times[order], channels[order], now, gaps_known=True)

    def describe(self) -> str:
        return (
            f"simulated — {self.n_channels} channels with ground-truth RFs "
            f"(σ {self._cfg.sim_rf_sigma_dva:g} dva, peak {self._cfg.sim_peak_hz:g} Hz, "
            f"responding to {self._cfg.sim_respond_to})"
        )

    def close(self) -> None:
        return  # nothing was opened


def _spiral_layout(n: int) -> np.ndarray:
    """Deterministic RF centres when none are configured: a golden-angle
    spiral out to ~6 dva, so any number of channels lands spread out rather
    than stacked — a simulation whose channels all share one centre cannot
    show that the per-channel maps differ."""
    index = np.arange(n)
    radius = 6.0 * np.sqrt((index + 0.5) / n)
    angle = index * 2.399963  # the golden angle, radians
    return np.column_stack([radius * np.cos(angle), radius * np.sin(angle)])


def make_spikes(cfg: SpikeSourceConfig) -> SpikeSource:
    """Construct the spike source a rig config names. Shared by session
    build and ``check-rig``, so a clean check exercises the real
    constructor."""
    if cfg.backend == "spikeglx":
        return SpikeGLXLiveSource(cfg)
    if cfg.backend == "sorted_stream":
        return SortedStreamSource(cfg)
    return SimulatedSpikeSource(cfg)
