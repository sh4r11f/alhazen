"""Wave 5.4 (C-08, C-09): a live sorter's delay, measured or unknown, and
the gaps a live source knows of, carried through every batch.

Synthetic throughout: the real simulated publisher on a fake socket and a
fake clock, a fake SpikeGLX connection for the reference. The acquisition
is the fake clock itself: sample ``(now - T0) * RATE`` has been acquired at
``now``. A sorter that is ``behind`` seconds late is the publisher stepped
with ``now - behind``; a slow transport holds messages back ``transit``
seconds before the subscriber sees them.
"""

from __future__ import annotations

import json

import numpy as np
import pytest

from alhazen.config.models import SorterDelayReferenceConfig, SpikeSourceConfig
from alhazen.devices.sorter_delay import NO_REFERENCE, DelayReference, Unmeasurable
from alhazen.devices.spikes import (
    SimulatedSpikeSource,
    SortedStreamSource,
    SpikeBatch,
    SpikeGLXLiveSource,
)
from alhazen.errors import SpikeSourceError
from alhazen.testing import FakeClock
from alhazen.testing.sorter import SortedSpikePublisher, SorterSim

RATE = 30_000.0
T0 = 100.0


class Acquisition:
    """The recorder: SpikeGLX's command server on the fake clock."""

    def __init__(self, clock, rate=RATE, round_trip_s=0.0):
        self.clock, self.rate, self.round_trip_s = clock, rate, round_trip_s
        self.running = True
        self.fail: Exception | None = None
        self.closed = 0
        self.origin = T0

    def is_running(self):
        if self.fail is not None:
            raise self.fail
        return self.running

    def sample_rate(self, js, ip):
        return self.rate

    def sample_count(self, js, ip):
        # The reply is of the middle of the round trip.
        self.clock.advance(self.round_trip_s / 2)
        count = int(round((self.clock.now() - self.origin) * self.rate))
        self.clock.advance(self.round_trip_s / 2)
        return count

    def close(self):
        self.closed += 1


class Wire:
    """The publisher's socket and the subscriber's, with a transit time and
    a list of sequence numbers to lose on the way."""

    def __init__(self, clock, transit_s=0.0, lose=()):
        self.clock, self.transit_s, self.lose = clock, transit_s, set(lose)
        self.in_flight: list[tuple[float, list[bytes]]] = []

    def send_multipart(self, frames):
        if json.loads(frames[0]).get("seq") in self.lose:
            return
        self.in_flight.append((self.clock.now() + self.transit_s, frames))

    def recv(self, timeout_ms):
        if self.in_flight and self.in_flight[0][0] <= self.clock.now() + 1e-12:
            return self.in_flight.pop(0)[1]
        return None

    def close(self):
        pass


class Rig:
    """A sorter ``behind`` seconds late on a wire ``transit`` seconds long,
    heard by a source with (or without) a reference."""

    def __init__(
        self,
        behind=0.0,
        transit=0.0,
        lose=(),
        reference=True,
        stream="imec0",
        round_trip_s=0.0,
        fault="none",
        firing_hz=20.0,
        acquisition_rate=RATE,
    ):
        self.clock = FakeClock(T0)
        self.behind = behind
        self.wire = Wire(self.clock, transit, lose)
        self.acquisition = Acquisition(self.clock, acquisition_rate, round_trip_s)
        self.publisher = SortedSpikePublisher(
            SorterSim(fault=fault, firing_hz=firing_hz), socket=self.wire
        )
        # The sorter's sample 0 is the acquisition's, whenever it first steps.
        self.publisher._t0 = T0
        cfg = SpikeSourceConfig(
            backend="sorted_stream",
            address="tcp://x:1",
            delay_reference=SorterDelayReferenceConfig(stream=stream) if reference else None,
        )
        self.source = SortedStreamSource(
            cfg,
            subscriber_factory=lambda: self.wire,
            reference_connection_factory=lambda: self.acquisition,
        )
        self.source.connect()
        self.source.configure(self.clock)

    def run(self, seconds, step=0.05, reference=True):
        for _ in range(int(round(seconds / step))):
            self.clock.advance(step)
            # The sorter's sample 0 is the acquisition's: its coverage at
            # ``now`` is what was acquired ``behind`` seconds ago.
            if self.clock.now() - self.behind >= T0:
                self.publisher.step(self.clock.now() - self.behind)
            if reference:
                self.source.poll_reference_once()
            self.source.poll_once()
        return self


# ----------------------------------------------------------------------
# C-08: the delay
# ----------------------------------------------------------------------


class TestTheDelayIsMeasured:
    @pytest.mark.parametrize("behind", [0.0, 0.3, 1.5])
    def test_a_sorter_that_is_behind_reads_as_behind(self, behind):
        rig = Rig(behind=behind).run(3.0 + behind)
        delay = rig.source.drain().delay
        assert delay.known and delay.reason is None
        assert delay.delay_ms == pytest.approx(behind * 1000.0, abs=0.1)
        assert delay.uncertainty_ms == 0.0

    def test_transit_time_is_part_of_the_delay(self):
        delay = Rig(behind=0.3, transit=0.1).run(4.0).source.drain().delay
        assert delay.delay_ms == pytest.approx(400.0, abs=0.1)

    def test_the_live_timebase_alone_cannot_see_it(self):
        # What the old lag was: the last coverage, placed by the arrival of
        # the sorter's own messages, against now. A sorter 1.5 s behind
        # reads as on time; this is the number that is no longer the lag.
        rig = Rig(behind=1.5, reference=False).run(4.0)
        batch = rig.source.drain()
        assert rig.clock.now() - batch.covered_until < 0.3  # one heartbeat period at most
        assert batch.delay.known is False

    def test_the_uncertainty_is_the_references_round_trip(self):
        delay = Rig(behind=0.3, round_trip_s=0.004).run(4.0).source.drain().delay
        assert delay.uncertainty_ms == pytest.approx(2.0)
        # 4 ms pass in this harness between the publish and the receive.
        assert abs(delay.delay_ms - 304.0) <= delay.uncertainty_ms + 0.1

    def test_provenance_names_the_clock_and_what_did_not_enter(self):
        provenance = Rig(behind=0.3).run(3.0).source.drain().delay.provenance
        assert provenance["stream"] == "imec0" and provenance["sorter_stream"] == "imec0"
        assert provenance["server"] == "127.0.0.1:4142"
        assert "getStreamSampleCount" in provenance["reference"]
        assert "session clock" in provenance["clock"]
        assert "neither its send time nor the arrival" in provenance["sorter_gave"]
        assert provenance["stream_rate_hz"] == RATE and provenance["failed_queries"] == 0

    def test_a_time_the_sorter_stamps_on_its_message_changes_nothing(self):
        rig = Rig(behind=0.3)
        send = rig.wire.send_multipart

        def stamped(frames):
            header = json.loads(frames[0])
            header.update(sent_at=rig.clock.now(), delay_ms=1.0, t=0.0)
            send([json.dumps(header).encode(), *frames[1:]])

        rig.publisher._socket = type("S", (), {"send_multipart": staticmethod(stamped)})()
        delay = rig.run(3.0).source.drain().delay
        assert delay.delay_ms == pytest.approx(300.0, abs=0.1)

    def test_worst_and_counts_are_since_the_last_drain(self):
        rig = Rig(behind=0.2).run(2.0)
        first = rig.source.drain().delay
        assert first.messages > 0 and first.unmeasured == 0
        assert first.worst_ms == pytest.approx(200.0, abs=0.1)
        rig.wire.transit_s = 0.3  # the sorter's output starts taking longer
        second = rig.run(2.0).source.drain().delay
        assert second.worst_ms == pytest.approx(500.0, abs=0.1) and second.messages > 0
        empty = rig.source.drain().delay
        assert empty.known and empty.messages == 0  # still the newest message's

    def test_describe_states_it(self):
        assert "sorter delay 300 ± 0 ms" in Rig(behind=0.3).run(3.0).source.describe()


class TestTheDelayIsUnknown:
    def unknown(self, rig, seconds=3.0, **run):
        delay = rig.run(seconds, **run).source.drain().delay
        assert delay.known is False and delay.delay_ms is None and delay.worst_ms is None
        assert delay.uncertainty_ms is None and delay.unmeasured > 0 and delay.messages == 0
        return delay.reason

    def test_with_no_reference_which_is_the_default(self):
        assert SpikeSourceConfig(backend="sorted_stream").delay_reference is None
        assert self.unknown(Rig(behind=0.3, reference=False)) == NO_REFERENCE

    def test_when_the_sorter_counts_another_stream(self):
        reason = self.unknown(Rig(stream="imec1"))
        assert "imec0" in reason and "imec1" in reason

    def test_when_the_sorter_never_names_its_stream(self):
        rig = Rig(firing_hz=1e-9)  # heartbeats only
        send = rig.wire.send_multipart

        def unnamed(frames):
            header = json.loads(frames[0])
            header.pop("stream", None)
            send([json.dumps(header).encode(), *frames[1:]])

        rig.publisher._socket = type("S", (), {"send_multipart": staticmethod(unnamed)})()
        assert "has not named the stream" in self.unknown(rig)

    def test_when_the_reference_cannot_be_reached(self):
        rig = Rig()
        rig.acquisition.fail = OSError("connection refused")
        assert "connection refused" in self.unknown(rig)
        assert rig.acquisition.closed > 0  # reopened on the next query

    def test_when_the_bindings_are_missing(self):
        rig = Rig()
        rig.source._reference._factory = lambda: (_ for _ in ()).throw(
            SpikeSourceError("the SpikeGLX SDK bindings are not installed")
        )
        assert "not installed" in self.unknown(rig)

    def test_when_the_recorder_is_not_acquiring(self):
        rig = Rig()
        rig.acquisition.running = False
        assert "not acquiring" in self.unknown(rig)

    def test_when_the_stream_has_no_samples(self):
        rig = Rig()
        rig.acquisition.sample_count = lambda js, ip: 0
        assert "no samples" in self.unknown(rig)

    def test_when_the_rates_are_of_different_streams(self):
        reason = self.unknown(Rig(acquisition_rate=2500.0))
        assert "30000 Hz" in reason and "2500 Hz" in reason

    def test_a_calibrated_rate_is_the_same_stream(self):
        rig = Rig(behind=0.3, acquisition_rate=30000.07).run(3.0)
        assert rig.source.drain().delay.known

    def test_when_the_sorter_is_ahead_of_the_acquisition(self):
        rig = Rig()
        rig.acquisition.origin = T0 + 1.0  # the recorder started a second after the sorter's count
        assert "ahead of" in self.unknown(rig)

    def test_when_the_reference_goes_stale(self):
        rig = Rig(behind=0.3).run(3.0)
        assert rig.source.drain().delay.known
        rig.acquisition.fail = OSError("timed out")
        delay = rig.run(5.0).source.drain().delay
        assert delay.known is False and delay.delay_ms is None
        assert "older than the message" in delay.reason and "timed out" in delay.reason
        # ... and is measured again once the reference answers.
        rig.acquisition.fail = None
        assert rig.run(1.0).source.drain().delay.known

    def test_before_any_message(self):
        rig = Rig()
        delay = rig.source.drain().delay
        assert delay.known is False and "no timed message" in delay.reason

    def test_a_failing_reference_never_faults_the_spikes(self):
        rig = Rig()
        rig.acquisition.fail = RuntimeError("boom")
        batch = rig.run(3.0).source.drain()
        assert len(batch) > 0 and batch.covered_until is not None

    def test_a_restarted_acquisition_starts_the_reference_again(self):
        clock = FakeClock(T0)
        acquisition = Acquisition(clock)
        reference = DelayReference(SorterDelayReferenceConfig(), lambda: acquisition)
        reference.configure(clock)
        clock.advance(10.0)
        reference.poll_once()
        assert reference.measure(int(9.0 * RATE), clock.now(), RATE)[0] == pytest.approx(1.0)
        acquisition.origin = clock.now()  # sample count starts over
        clock.advance(1.0)
        reference.poll_once()
        assert reference.measure(int(0.5 * RATE), clock.now(), RATE)[0] == pytest.approx(0.5)

    def test_a_reference_asked_before_it_has_a_clock(self):
        reference = DelayReference(SorterDelayReferenceConfig(), lambda: None)
        reference.poll_once()
        with pytest.raises(Unmeasurable, match="session clock"):
            reference.measure(0, 0.0, RATE)

    def test_the_thread_stops_and_closes_its_connection(self):
        clock = FakeClock(T0 + 1.0)
        acquisition = Acquisition(clock)
        reference = DelayReference(SorterDelayReferenceConfig(poll_ms=1.0), lambda: acquisition)
        reference.configure(clock)
        reference.start()
        import time

        deadline = time.monotonic() + 5.0
        while reference.provenance()["queries"] < 3 and time.monotonic() < deadline:
            time.sleep(0.002)
        reference.close()
        assert reference.provenance()["queries"] >= 3 and acquisition.closed == 1


# ----------------------------------------------------------------------
# C-09: gaps
# ----------------------------------------------------------------------


class TestGapsRideOnEveryBatch:
    def test_no_drops_is_known_and_empty(self):
        batch = Rig().run(3.0).source.drain()
        assert batch.gaps_known and batch.gaps == () and batch.gaps_unknown_reason is None

    def test_dropped_messages_are_a_gap_with_its_extent(self):
        rig = Rig(firing_hz=1e-9, lose=(5, 6)).run(3.0)  # heartbeats every 200 ms
        (gap,) = rig.source.drain().gaps
        assert (gap.kind, gap.count, gap.unit) == ("dropped_messages", 2, "messages")
        # Between the coverage of seq 4 and of seq 7: three heartbeat periods
        # (200 ms each, on a 50 ms step).
        assert 0.55 < (gap.end_sample - gap.start_sample) / RATE < 0.8
        assert gap.end - gap.start == pytest.approx((gap.end_sample - gap.start_sample) / RATE)
        assert rig.source.dropped_messages == 2

    def test_a_gap_is_carried_by_a_batch_with_no_spikes(self):
        rig = Rig(firing_hz=1e-9, lose=(3,)).run(3.0)
        batch = rig.source.drain()
        assert len(batch) == 0 and len(batch.gaps) == 1 and batch.gaps_known

    def test_a_gap_is_said_once_and_kept_for_the_session(self):
        rig = Rig(firing_hz=1e-9, lose=(3,)).run(3.0)
        (gap,) = rig.source.drain().gaps
        later = rig.run(1.0).source.drain()
        assert later.gaps == () and later.gaps_known
        assert rig.source.gaps_between(gap.start, gap.end) == (gap,)
        assert rig.source.gaps_between(gap.end, gap.end + 1.0) == ()
        assert rig.source.gaps_between(T0, T0 + 100.0) == (gap,)

    def test_several_drops_between_two_drains_are_all_there(self):
        rig = Rig(firing_hz=1e-9, lose=(3, 8, 9)).run(4.0)
        gaps = rig.source.drain().gaps
        assert [gap.count for gap in gaps] == [1, 2]
        assert gaps[0].end <= gaps[1].start

    def test_gaps_before_the_first_units_are_not_lost(self):
        # A late joiner: timed messages are held until units arrives, and a
        # drop among them must still be seen when they are replayed.
        rig = Rig(firing_hz=1e-9, lose=(2,), fault="announce_once")
        rig.wire.lose.add(None)  # the first units message never arrives
        with pytest.raises(SpikeSourceError):
            rig.run(4.0).source.drain()  # never announced: still the old fault
        rig = Rig(firing_hz=1e-9, lose=(2,))
        dropped_units = {"n": 0}
        send = rig.wire.send_multipart

        def lose_first_units(frames):
            if json.loads(frames[0])["type"] == "units" and dropped_units["n"] == 0:
                dropped_units["n"] += 1
                return
            send(frames)

        rig.publisher._socket = type("S", (), {"send_multipart": staticmethod(lose_first_units)})()
        (gap,) = rig.run(3.0).source.drain().gaps
        assert gap.count == 1

    def test_no_seq_is_unknown_not_no_gaps(self):
        rig = Rig(fault="no_seq").run(3.0)
        batch = rig.source.drain()
        assert batch.gaps_known is False and batch.gaps == ()
        assert "no sequence numbers" in batch.gaps_unknown_reason
        assert rig.source.gaps_between(T0, T0 + 10.0) is None
        assert rig.source.dropped_messages is None

    def test_before_any_message_is_unknown(self):
        batch = Rig().source.drain()
        assert batch.gaps_known is False and "no timed message" in batch.gaps_unknown_reason

    def scripted(self, *messages):
        clock = FakeClock(T0)
        sent: list[list[bytes]] = []
        subscriber = type(
            "Sub",
            (),
            {
                "recv": staticmethod(lambda timeout_ms: sent.pop(0) if sent else None),
                "close": staticmethod(lambda: None),
            },
        )()
        source = SortedStreamSource(
            SpikeSourceConfig(backend="sorted_stream", address="tcp://x:1"),
            subscriber_factory=lambda: subscriber,
        )
        source.connect()
        source.configure(clock)
        sent.append(
            [json.dumps({"type": "units", "unit_ids": [1], "sample_rate_hz": RATE}).encode()]
        )
        source.poll_once()
        for index, header in enumerate(messages):
            clock.advance(0.2)
            covered = int((index + 1) * 0.2 * RATE)
            sent.append(
                [
                    json.dumps(
                        {"type": "heartbeat", "covered_until_sample": covered, **header}
                    ).encode()
                ]
            )
            source.poll_once()
        return source

    def test_seq_that_stops_makes_gaps_unknown_from_then(self):
        source = self.scripted({"seq": 0}, {"seq": 1}, {}, {})
        batch = source.drain()
        assert batch.gaps_known is False and "stopped numbering" in batch.gaps_unknown_reason
        assert source.gaps_between(T0, T0 + 10.0) is None

    def test_seq_that_goes_back_is_a_gap_of_unknown_size(self):
        source = self.scripted({"seq": 7}, {"seq": 8}, {"seq": 0}, {"seq": 1})
        (gap,) = source.drain().gaps
        assert (gap.kind, gap.count) == ("sequence_restarted", None)
        assert gap.start_sample == int(0.4 * RATE) and gap.end_sample == int(0.6 * RATE)
        assert source.dropped_messages == 0  # not counted as a number it is not

    def test_a_repeated_seq_is_not_a_clean_stream(self):
        source = self.scripted({"seq": 3}, {"seq": 3})
        assert [gap.kind for gap in source.drain().gaps] == ["sequence_restarted"]

    @pytest.mark.parametrize("seq", ["4", 4.5, True, [4]])
    def test_a_seq_that_is_not_a_whole_number_is_refused(self, seq):
        with pytest.raises(SpikeSourceError, match="whole number"):
            self.scripted({"seq": 0}, {"seq": seq})


class TestTheOtherSources:
    def test_a_batch_that_says_nothing_of_gaps_claims_none(self):
        batch = SpikeBatch(np.empty(0), np.empty(0, np.int32), None)
        assert batch.gaps_known is False and batch.gaps == () and batch.delay is None
        assert "does not report gaps" in batch.gaps_unknown_reason

    def test_the_simulated_source_has_no_gaps_and_no_sorter(self):
        source = SimulatedSpikeSource(SpikeSourceConfig(backend="simulated"))
        source.configure(FakeClock(1.0))
        source.connect()
        source.start()
        batch = source.drain()
        assert batch.gaps_known and batch.gaps == () and batch.delay is None

    def glx(self, clock, heads):
        """A SpikeGLX stream whose ring buffer starts at each of ``heads``
        on successive fetches (None: at the cursor)."""

        class Connection:
            count = 0

            def sample_count(self, js, ip):
                return self.count

            def fetch(self, js, ip, start, n, channels):
                head = heads.pop(0)
                head = start if head is None else head
                return head, np.zeros((start + n - head, len(channels)), np.int16)

        connection = Connection()
        source = SpikeGLXLiveSource(
            SpikeSourceConfig(backend="spikeglx", channels="0:3"), lambda: connection
        )
        from alhazen.neural.detect import SpikeDetector
        from alhazen.neural.timebase import StreamTimebase

        source._connection, source._clock = connection, clock
        source._channels, source._rate = [0, 1, 2, 3], RATE
        source._detector = SpikeDetector(n_channels=4, rate_hz=RATE, car=False)
        source._timebase = StreamTimebase(RATE)
        return source, connection

    def test_a_ring_buffer_loss_is_a_gap_on_an_empty_batch(self):
        clock = FakeClock(T0)
        source, connection = self.glx(clock, [None, 9000, None])
        assert source.drain().gaps_known is False  # nothing fetched yet
        connection.count = 3000
        source._poll_once()
        assert source.drain().gaps == ()
        clock.advance(0.3)
        connection.count = 12000
        source._poll_once()
        batch = source.drain()
        assert len(batch) == 0 and batch.gaps_known
        (gap,) = batch.gaps
        assert (gap.kind, gap.start_sample, gap.end_sample) == ("ring_buffer", 3000, 9000)
        assert (gap.count, gap.unit) == (6000, "samples")
        assert gap.end - gap.start == pytest.approx(0.2)
        clock.advance(0.1)
        connection.count = 15000
        source._poll_once()
        assert source.drain().gaps == ()
        assert source.gaps_between(gap.start, gap.end) == (gap,)
        assert source.summary() == {
            "backend": "spikeglx",
            "gaps_known": True,
            "gaps": 1,
            "samples_lost": 6000,
            "sorter_delay": None,
        }


class TestTheSessionsAccount:
    def test_summary_of_a_measured_stream_with_drops(self):
        rig = Rig(behind=0.3, firing_hz=1e-9, lose=(4,)).run(3.0)
        summary = rig.source.summary()
        assert summary["gaps_known"] and summary["gaps"] == 1 and summary["dropped_messages"] == 1
        delay = summary["sorter_delay"]
        assert delay["measured_messages"] > 0 and delay["unmeasured_messages"] == 0
        assert delay["min_ms"] == pytest.approx(300.0, abs=0.1)
        assert delay["median_ms"] == pytest.approx(300.0, abs=0.1)
        assert delay["max_ms"] == pytest.approx(300.0, abs=0.1)
        assert delay["provenance"]["stream"] == "imec0"
        json.dumps(summary)

    def test_summary_without_a_reference_gives_no_number(self):
        summary = Rig(behind=0.3, reference=False, fault="no_seq").run(3.0).source.summary()
        delay = summary["sorter_delay"]
        assert delay["measured_messages"] == 0 and delay["unmeasured_messages"] > 0
        assert delay["min_ms"] is None and delay["median_ms"] is None and delay["max_ms"] is None
        assert list(delay["unmeasured_because"]) == [NO_REFERENCE] and delay["provenance"] is None
        assert summary["gaps_known"] is False and summary["dropped_messages"] is None

    def test_the_summary_does_not_depend_on_draining(self):
        drained = Rig(behind=0.3, lose=(4,))
        for _ in range(6):
            drained.run(0.5).source.drain()
        assert drained.source.summary() == Rig(behind=0.3, lose=(4,)).run(3.0).source.summary()


class TestConfig:
    def test_old_rig_files_have_no_reference(self):
        cfg = SpikeSourceConfig.model_validate({"backend": "sorted_stream"})
        assert cfg.delay_reference is None

    def test_the_reference_belongs_to_the_sorted_stream(self):
        with pytest.raises(ValueError, match="delay_reference"):
            SpikeSourceConfig(backend="simulated", delay_reference=SorterDelayReferenceConfig())

    @pytest.mark.parametrize(
        "bad", [{"port": 80}, {"stream": "probe"}, {"poll_ms": 0}, {"host": " "}, {"source": "x"}]
    )
    def test_bad_reference_fields_are_refused(self, bad):
        with pytest.raises(ValueError):
            SorterDelayReferenceConfig(**bad)


# ----------------------------------------------------------------------
# check-rig and the session, on real time (the checker owns its clock)
# ----------------------------------------------------------------------


class LiveSorter:
    """A subscriber that hears a sorter ``behind`` seconds late, and the
    acquisition it lags, both on time.monotonic()."""

    def __init__(self, behind, stream="imec0", lose=()):
        import time

        self.now = time.monotonic
        self.t0 = self.now() - 5.0  # acquiring for five seconds already
        self.behind, self.stream, self.lose = behind, stream, set(lose)
        self.sent = 0
        self.last = 0.0
        self.running = True

    # the subscriber
    def recv(self, timeout_ms):
        if self.now() - self.last < 0.01:
            return None
        self.last = self.now()
        self.sent += 1
        if self.sent % 5 == 1:
            return [
                json.dumps(
                    {
                        "type": "units",
                        "unit_ids": [1, 2],
                        "sample_rate_hz": RATE,
                        "stream": self.stream,
                    }
                ).encode()
            ]
        if self.sent in self.lose:
            self.sent += 1
        covered = int((self.now() - self.t0 - self.behind) * RATE)
        return [
            json.dumps(
                {"type": "heartbeat", "covered_until_sample": covered, "seq": self.sent}
            ).encode()
        ]

    # the recorder
    def is_running(self):
        return self.running

    def sample_rate(self, js, ip):
        return RATE

    def sample_count(self, js, ip):
        return int((self.now() - self.t0) * RATE)

    def close(self):
        pass


def live_rig(tmp_path, monkeypatch, sorter, reference=True):
    from alhazen.config.models import DevicesConfig, DisplayConfig, RigConfig
    from alhazen.session import checks
    from support import MONITOR

    cfg = SpikeSourceConfig(
        backend="sorted_stream",
        address="tcp://127.0.0.1:5556",
        delay_reference=SorterDelayReferenceConfig(poll_ms=20.0) if reference else None,
    )
    monkeypatch.setattr(
        checks,
        "make_spikes",
        lambda c: SortedStreamSource(
            c, subscriber_factory=lambda: sorter, reference_connection_factory=lambda: sorter
        ),
    )
    return RigConfig(
        monitor=MONITOR,
        display=DisplayConfig(backend="simulated"),
        devices=DevicesConfig(spikes=cfg),
        data_root=tmp_path / "data",
    )


class TestCheckRig:
    def spikes(self, rig):
        from alhazen.session.checks import check_rig

        return {r.name: r for r in check_rig(rig)}["spikes"]

    def test_the_lag_is_the_measured_delay(self, tmp_path, monkeypatch):
        result = self.spikes(live_rig(tmp_path, monkeypatch, LiveSorter(behind=0.4)))
        assert result.ok, result.detail
        evidence = result.evidence
        # Generous on the high side only: a loaded machine adds real delay.
        assert 399.0 <= evidence["lag_ms"] < 600.0
        assert evidence["lag_uncertainty_ms"] is not None
        assert evidence["lag_unknown_because"] is None
        assert evidence["lag_provenance"]["stream"] == "imec0"
        # The number the lag used to be: small, whatever the sorter's delay.
        assert evidence["message_age_ms"] < 300.0
        assert "lag 4" in result.detail or "lag 5" in result.detail
        assert "±" in result.detail and "lag unknown" not in result.detail

    def test_without_a_reference_the_lag_is_unknown_and_the_check_still_passes(
        self, tmp_path, monkeypatch
    ):
        rig = live_rig(tmp_path, monkeypatch, LiveSorter(behind=0.4), reference=False)
        result = self.spikes(rig)
        assert result.ok, result.detail
        assert result.evidence["lag_ms"] is None and result.evidence["lag_provenance"] is None
        assert result.evidence["lag_unknown_because"] == NO_REFERENCE
        assert result.evidence["message_age_ms"] is not None
        assert f"lag unknown ({NO_REFERENCE})" in result.detail

    def test_a_reference_that_is_not_acquiring_gives_unknown_not_a_failure(
        self, tmp_path, monkeypatch
    ):
        sorter = LiveSorter(behind=0.4)
        sorter.running = False
        result = self.spikes(live_rig(tmp_path, monkeypatch, sorter))
        assert result.ok, result.detail
        assert result.evidence["lag_ms"] is None
        assert "not acquiring" in result.evidence["lag_unknown_because"]

    def test_the_checkout_line_states_unknown_and_why(self):
        from types import SimpleNamespace

        from alhazen.session.checkout import _render_evidence

        evidence = {
            "backend": "sorted_stream",
            "lag_ms": None,
            "lag_unknown_because": "no reference",
            "message_age_ms": 12.0,
        }
        (line,) = _render_evidence(SimpleNamespace(name="spikes", evidence=evidence))
        assert "lag=unknown (no reference)" in line and "last message 12.0 ms ago" in line
        evidence.update(lag_ms=310.0, lag_uncertainty_ms=1.5)
        (line,) = _render_evidence(SimpleNamespace(name="spikes", evidence=evidence))
        assert "lag=310.0 ± 1.5 ms" in line


class TestSessionJson:
    def run(self, tmp_path, spikes):
        from alhazen import Duration, build_session
        from alhazen.config.models import DisplayConfig, RigConfig
        from alhazen.core.events import EventSchema
        from alhazen.paradigms.base import Condition, SimpleSequence
        from alhazen.task.plan import TrialPlan
        from support import COMPLETED, MONITOR, RunForFrames

        session = build_session(
            rig=RigConfig(
                monitor=MONITOR,
                display=DisplayConfig(backend="simulated"),
                data_root=tmp_path / "data",
            ),
            subject="t01",
            session=1,
            run=1,
            task_name="spikes-demo",
            task_params=Duration(ms=1),
            event_schema=EventSchema(()),
            build_trial=lambda setup: TrialPlan(phases=[RunForFrames(2, COMPLETED)]),
            make_source=lambda params, rng: SimpleSequence(
                [Condition({"c": "a"})], n_repeats=2, rng=rng
            ),
            seed=3,
            simulated_frame_period_s=0.0,
            date_yyyymmdd="20260826",
            experiment_version="0.1.0",
            spikes=spikes,
        )
        session.run()
        card = next((tmp_path / "data").glob("v0.1.0/sub-t01/ses-001/run-*/session.json"))
        return json.loads(card.read_text(encoding="utf-8"))

    def test_the_card_gets_the_sources_account(self, tmp_path):
        rig = Rig(behind=0.3, firing_hz=1e-9, lose=(4,)).run(3.0)
        spikes = self.run(tmp_path, rig.source)["spikes"]
        assert spikes["gaps"] == 1 and spikes["gaps_known"] and spikes["dropped_messages"] == 1
        assert spikes["sorter_delay"]["median_ms"] == pytest.approx(300.0, abs=0.1)
        assert spikes["sorter_delay"]["provenance"]["stream"] == "imec0"

    def test_a_card_with_no_reference_says_unknown(self, tmp_path):
        rig = Rig(behind=0.3, reference=False, fault="no_seq").run(3.0)
        spikes = self.run(tmp_path, rig.source)["spikes"]
        assert spikes["gaps_known"] is False and spikes["dropped_messages"] is None
        assert spikes["sorter_delay"]["median_ms"] is None
        assert spikes["sorter_delay"]["unmeasured_messages"] > 0

    def test_a_run_with_no_live_source_has_no_such_key(self, tmp_path):
        assert "spikes" not in self.run(tmp_path, None)
