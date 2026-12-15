from __future__ import annotations

import json
import socket
import struct
from dataclasses import dataclass
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from alhazen.config.models import DevicesConfig, FeedbackConfig
from alhazen.devices.feedback import (
    DecisionWindow,
    FeedbackError,
    FeedbackLog,
    FeedbackStats,
    FSRSStatesV1,
    PrestimClassifierV1,
    ReleaseCondition,
    SimulatedFeedbackSource,
    UDPFeedbackSource,
    decode_fs_rs_states_v1,
    decode_prestim_classifier_v1,
    evaluate_early_release,
    make_feedback,
)
from alhazen.testing.feedback import SimulatedFeedbackSender, replay_packet_log


@dataclass
class ManualClock:
    time: float = 0.0

    def now(self) -> float:
        return self.time


def config(**changes):
    values = dict(
        backend="simulated",
        packet_schema="fs_rs_states_v1",
        max_age_ms=125,
        sample_rate_hz=1000,
        expected_bin_samples=100,
        restart_backjump_bins=4,
        suspected_restart_count=2,
    )
    return FeedbackConfig(**(values | changes))


def read_log(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_feedback_is_opt_in_and_cadence_and_port_are_explicit():
    assert DevicesConfig().feedback is None
    configured = config(backend="udp", port=55000)
    assert DevicesConfig(feedback=configured).feedback is configured
    values = configured.model_dump()
    for key in (
        "port",
        "packet_schema",
        "max_age_ms",
        "sample_rate_hz",
        "expected_bin_samples",
        "restart_backjump_bins",
        "suspected_restart_count",
    ):
        with pytest.raises(ValidationError):
            FeedbackConfig(**{name: val for name, val in values.items() if name != key})
    for changes in (
        dict(port=0),
        dict(port=65536),
        dict(port=True),
        dict(max_age_ms=float("inf")),
        dict(max_age_ms=0),
        dict(sample_rate_hz=float("nan")),
        dict(expected_bin_samples=0),
        dict(restart_backjump_bins=0),
        dict(suspected_restart_count=1),
        dict(poll_limit=0),
        dict(backend="simulated"),
    ):
        with pytest.raises(ValidationError):
            FeedbackConfig(**(values | changes))


def test_versioned_decoders_match_wire_bytes():
    classifier = bytes.fromhex("fe0000403f0807060504030201")
    states = bytes.fromhex("ffffffff010000000807060504030201")
    assert decode_prestim_classifier_v1(classifier) == PrestimClassifierV1(
        -2, 0.75, 0x0102030405060708
    )
    assert decode_fs_rs_states_v1(states) == FSRSStatesV1(-1, 1, 0x0102030405060708)
    for malformed in (
        classifier[:-1],
        classifier + b"\x00",
        struct.pack("<bfQ", 1, float("nan"), 1),
    ):
        with pytest.raises(FeedbackError):
            decode_prestim_classifier_v1(malformed)
    for malformed in (b"", states[:-1], states + b"\x00", struct.pack("<iiQ", 2, 0, 1)):
        with pytest.raises(FeedbackError):
            decode_fs_rs_states_v1(malformed)


def test_udp_binds_once_and_drains_without_waiting(tmp_path, monkeypatch):
    packets = iter([struct.pack("<iiQ", 1, -1, 100), struct.pack("<iiQ", -1, 1, 200), b"x"])
    clock = ManualClock()
    events = []
    sock = Mock()
    sock.setblocking.side_effect = lambda blocking: events.append(("blocking", blocking))
    sock.bind.side_effect = lambda addr: events.append(("bind", addr[1]))

    def recvfrom(max_bytes):
        assert events[:2] == [("blocking", False), ("bind", 55000)]
        assert max_bytes >= 65507
        try:
            data = next(packets)
        except StopIteration:
            raise BlockingIOError from None
        clock.time += 0.125
        return data, None

    sock.recvfrom.side_effect = recvfrom
    factory = Mock(return_value=sock)
    monkeypatch.setattr(socket, "socket", factory)
    path = tmp_path / "feedback.jsonl"
    with FeedbackLog(path) as audit:
        source = make_feedback(config(backend="udp", port=55000), clock, audit)
        assert isinstance(source, UDPFeedbackSource)
        source.connect()
        source.connect()
        factory.assert_called_once_with(socket.AF_INET, socket.SOCK_DGRAM)
        latest = source.poll_latest()
        assert latest is not None
        assert latest.data == FSRSStatesV1(-1, 1, 200)
        assert latest.received_s == 0.25
        assert sock.recvfrom.call_count == 4
        assert source.poll_latest() is None
        assert sock.recvfrom.call_count == 5
        assert path.stat().st_size == 0  # no disk writes from poll
        audit.flush()
        assert path.stat().st_size > 0
        source.close()
        source.close()
        sock.close.assert_called_once()
        assert source.poll_latest() is None
        assert sock.recvfrom.call_count == 5
    rows = [row for row in read_log(path) if row["kind"] == "packet"]
    assert [row["received_s"] for row in rows] == [0.125, 0.25, 0.375]
    assert [row["status"] for row in rows] == ["accepted", "accepted", "malformed"]


@pytest.mark.parametrize("required", [True, False])
def test_udp_bind_failure_closes_socket_and_required_is_fatal(tmp_path, monkeypatch, required):
    sock = Mock()
    sock.bind.side_effect = OSError(98, "bind unavailable")
    monkeypatch.setattr(socket, "socket", Mock(return_value=sock))
    path = tmp_path / "feedback.jsonl"
    with FeedbackLog(path) as audit:
        source = make_feedback(
            config(backend="udp", port=55000, bind_scope="all_interfaces", required=required),
            ManualClock(),
            audit,
        )
        for _ in range(2):
            if required:
                with pytest.raises(FeedbackError, match="required"):
                    source.connect()
            else:
                source.connect()
        sock.bind.assert_called_once_with(("", 55000))
        sock.close.assert_called_once()
        assert source.poll_latest() is None
        sock.recvfrom.assert_not_called()
    assert read_log(path)[-1] == {"kind": "bind_failed", "at_s": 0.0, "errno": 98}


def test_udp_receive_error_is_not_reported_as_silence(tmp_path, monkeypatch):
    sock = Mock()
    sock.recvfrom.side_effect = OSError(5, "receive unavailable")
    monkeypatch.setattr(socket, "socket", Mock(return_value=sock))
    path = tmp_path / "feedback.jsonl"
    with FeedbackLog(path) as audit:
        source = make_feedback(config(backend="udp", port=55000), ManualClock(), audit)
        source.connect()
        with pytest.raises(FeedbackError, match="receive failed"):
            source.poll_latest()
        sock.close.assert_called_once()
        assert source.poll_latest() is None
    assert read_log(path)[-1] == {"kind": "read_failed", "at_s": 0.0, "errno": 5}


def test_nonblocking_work_is_bounded_during_continuous_udp_input(tmp_path, monkeypatch):
    sock = Mock()
    sock.recvfrom.return_value = struct.pack("<iiQ", 1, -1, 100), None
    monkeypatch.setattr(socket, "socket", Mock(return_value=sock))
    with FeedbackLog(tmp_path / "feedback.jsonl") as audit:
        source = make_feedback(
            config(backend="udp", port=55000, poll_limit=8), ManualClock(), audit
        )
        source.connect()
        assert source.poll_latest() is None
        assert sock.recvfrom.call_count == 8
        assert source.stats == FeedbackStats(received=8, duplicate=7, poll_overruns=1)
        source.close()


def test_packet_tracking_and_replaying_every_received_datagram(tmp_path):
    original = tmp_path / "feedback.jsonl"
    replay = tmp_path / "replay.jsonl"
    clock = ManualClock()
    with FeedbackLog(original) as audit:
        source = make_feedback(config(), clock, audit)
        assert isinstance(source, SimulatedFeedbackSource)
        source.connect()
        sender = SimulatedFeedbackSender(source)
        sender.states(1, -1, 1000, at_s=0.125)
        sender.states(1, -1, 1300, at_s=0.250)
        sender.states(1, -1, 1300, at_s=0.375)
        sender.states(1, -1, 1200, at_s=0.500)
        sender.states(1, -1, 1200, at_s=0.625)
        sender.raw(b"\x00" * 17, at_s=0.750)
        sender.states(1, -1, 0, at_s=0.875)
        sender.states(1, -1, 100, at_s=1.0)
        assert source.poll_latest() is None
        clock.time = 0.25
        packet = source.poll_latest()
        assert packet is not None and packet.data.neural_sample == 1300
        clock.time = 0.875
        assert source.poll_latest() is None
        clock.time = 1.0
        packet = source.poll_latest()
        assert packet is not None and packet.data.neural_sample == 100
        assert source.poll_latest() is None
        assert source.stats == FeedbackStats(
            received=8, malformed=1, duplicate=2, out_of_order=1, gaps=2, restarts=1
        )
        source.close()
    with FeedbackLog(replay) as audit:
        source = SimulatedFeedbackSource(config(), clock, audit)
        source.connect()
        assert replay_packet_log(original, source) == 8
        packet = source.poll_latest()
        assert packet is not None and packet.data.neural_sample == 100
    assert read_log(replay) == read_log(original)
    assert [row["status"] for row in read_log(original) if row["kind"] == "packet"] == [
        "accepted",
        "accepted",
        "duplicate",
        "out_of_order",
        "duplicate",
        "malformed",
        "restart",
        "accepted",
    ]


def test_replay_refuses_wrong_log_version_or_schema(tmp_path):
    original = tmp_path / "feedback.jsonl"
    with FeedbackLog(original) as audit:
        make_feedback(config(), ManualClock(), audit)
    with FeedbackLog(tmp_path / "replay.jsonl") as audit:
        source = SimulatedFeedbackSource(
            config(packet_schema="prestim_classifier_v1"), ManualClock(), audit
        )
        with pytest.raises(ValueError, match="recorded packet schema"):
            replay_packet_log(original, source)
        original.write_text('{"kind":"format","version":2}\n', encoding="utf-8")
        with pytest.raises(ValueError, match="format version 1"):
            replay_packet_log(original, source)


@pytest.mark.parametrize(
    ("condition", "fs", "rs", "reason"),
    [
        (ReleaseCondition.FS_HIGH_RS_LOW, 1, -1, "release"),
        (ReleaseCondition.FS_LOW_RS_HIGH, -1, 1, "release"),
        (ReleaseCondition.FS_HIGH_RS_LOW, -1, 1, "state_mismatch"),
        (ReleaseCondition.FS_LOW_RS_HIGH, 1, -1, "state_mismatch"),
        (ReleaseCondition.CONTROL, 1, -1, "condition_disabled"),
        (ReleaseCondition.TRAIN, -1, 1, "condition_disabled"),
    ],
)
def test_condition_gate_and_packet_decision_link(tmp_path, condition, fs, rs, reason):
    path = tmp_path / "feedback.jsonl"
    clock = ManualClock(1.15)
    with FeedbackLog(path) as audit:
        source = SimulatedFeedbackSource(config(), clock, audit)
        source.connect()
        SimulatedFeedbackSender(source).states(fs, rs, 1150, at_s=1.15)
        result = evaluate_early_release(
            source, DecisionWindow(1.0, 1000, 0.15, 1.5), condition, current_sample=1150
        )
        assert result.reason == reason
        assert result.release is (reason == "release")
    packet, decision = read_log(path)[-2:]
    assert decision["kind"] == "decision"
    assert decision["condition"] == int(condition)
    assert decision["packet_id"] == packet["packet_id"]
    assert decision["release"] is (reason == "release")
    assert packet["data"] == {"fs": fs, "rs": rs, "neural_sample": 1150}


def test_legacy_cached_state_would_release_but_fresh_poll_never_reuses_it(tmp_path):
    clock = ManualClock(1.1)
    window = DecisionWindow(1.0, 1000, 0.15, 1.5)
    condition = ReleaseCondition.FS_HIGH_RS_LOW
    path = tmp_path / "feedback.jsonl"
    with FeedbackLog(path) as audit:
        source = SimulatedFeedbackSource(config(), clock, audit)
        source.connect()
        sender = SimulatedFeedbackSender(source)
        sender.states(1, -1, 900, at_s=0.9)
        sender.states(1, -1, 1000, at_s=1.05)
        initial = evaluate_early_release(source, window, condition, current_sample=1100)
        assert initial.reason == "outside_release_interval"
        clock.time = 1.2
        assert initial.packet is not None
        last = initial.packet.data
        assert isinstance(last, FSRSStatesV1)
        legacy_would_release = clock.now() >= window.opened_s + window.min_delay_s and (
            last.fs,
            last.rs,
        ) == (1, -1)
        assert legacy_would_release
        assert not evaluate_early_release(source, window, condition, current_sample=1200).release
        sender.states(1, -1, 1001, at_s=1.2)
        assert (
            evaluate_early_release(source, window, condition, current_sample=1200).reason
            == "stale_neural_sample"
        )
    assert [row["reason"] for row in read_log(path) if row["kind"] == "decision"] == [
        "outside_release_interval",
        "no_new_packet",
        "stale_neural_sample",
    ]


@pytest.mark.parametrize(
    ("opened", "received", "sample", "current", "now", "reason"),
    [
        (1000, 1.125, 1125, 1249, 1.25, "stale_receive_time"),
        (1000, 1.25, 1125, 1250, 1.25, "stale_neural_sample"),
        (1000, 1.25, 1000, 1250, 1.25, "pre_window_packet"),
        (1000, 0.9, 1150, 1200, 1.2, "pre_window_packet"),
        (None, 1.2, 1150, 1200, 1.2, "unmapped_sample_clock"),
        (1000, 1.2, 1150, None, 1.2, "unmapped_sample_clock"),
        (1000, 1.2, 1150, 1149, 1.2, "sample_ahead_of_reference"),
        (1000, 2.5, 2500, 2500, 2.5, "outside_release_interval"),
    ],
)
def test_freshness_rejects_at_strict_boundaries(
    tmp_path, opened, received, sample, current, now, reason
):
    with FeedbackLog(tmp_path / "feedback.jsonl") as audit:
        source = SimulatedFeedbackSource(config(), ManualClock(now), audit)
        source.connect()
        SimulatedFeedbackSender(source).states(1, -1, sample, at_s=received)
        result = evaluate_early_release(
            source,
            DecisionWindow(1.0, opened, 0.15, 1.5),
            ReleaseCondition.FS_HIGH_RS_LOW,
            current_sample=current,
        )
        assert result.reason == reason


def test_restart_blocks_release_even_after_samples_pass_old_window_again(tmp_path):
    with FeedbackLog(tmp_path / "feedback.jsonl") as audit:
        source = SimulatedFeedbackSource(config(), ManualClock(1.25), audit)
        source.connect()
        sender = SimulatedFeedbackSender(source)
        for sample in (1100, 100, 1200):
            sender.states(1, -1, sample, at_s=1.25)
        result = evaluate_early_release(
            source,
            DecisionWindow(1, 1000, 0.15, 1.5),
            ReleaseCondition.FS_HIGH_RS_LOW,
            current_sample=1250,
        )
        assert result.packet is not None and result.packet.data.neural_sample == 1200
        assert result.reason == "stream_restarted"


def test_restart_detected_even_when_first_packet_is_past_first_bin(tmp_path):
    path = tmp_path / "feedback.jsonl"
    with FeedbackLog(path) as audit:
        source = SimulatedFeedbackSource(
            config(expected_bin_samples=3000), ManualClock(1.25), audit
        )
        source.connect()
        sender = SimulatedFeedbackSender(source)
        for sample in (27000, 42000):
            sender.states(1, -1, sample, at_s=1.25)
        latest = source.poll_latest()
        assert latest is not None and latest.data.neural_sample == 42000

        sender.states(1, -1, 9000, at_s=1.25)
        result = evaluate_early_release(
            source,
            DecisionWindow(1, 8000, 0.15, 1.5),
            ReleaseCondition.FS_HIGH_RS_LOW,
            current_sample=12000,
        )
        assert result.reason == "stream_restarted" and not result.release
        assert source.stats == FeedbackStats(received=3, gaps=4, restarts=1)

        sender.states(1, -1, 12000, at_s=1.25)
        latest = source.poll_latest()
        assert latest is not None and latest.data.neural_sample == 12000
    rows = [row for row in read_log(path) if row["kind"] == "packet"]
    assert [row["status"] for row in rows] == ["accepted", "accepted", "restart", "accepted"]


def test_short_reorders_stay_out_of_order_and_forward_progress_clears_streak(tmp_path):
    path = tmp_path / "feedback.jsonl"
    with FeedbackLog(path) as audit:
        source = SimulatedFeedbackSource(
            config(expected_bin_samples=3000), ManualClock(1.25), audit
        )
        source.connect()
        sender = SimulatedFeedbackSender(source)
        # A jump of exactly the threshold (four bins) is still out of order.
        for sample in (42000, 30000, 45000, 39000, 48000):
            sender.states(1, -1, sample, at_s=1.25)
        result = evaluate_early_release(
            source,
            DecisionWindow(1, 42000, 0.15, 1.5),
            ReleaseCondition.FS_HIGH_RS_LOW,
            current_sample=48000,
        )
        assert result.release
        assert source.stats == FeedbackStats(received=5, out_of_order=2)
    rows = [row for row in read_log(path) if row["kind"] == "packet"]
    assert [row["status"] for row in rows] == [
        "accepted",
        "out_of_order",
        "accepted",
        "out_of_order",
        "accepted",
    ]


def test_sustained_reordering_logs_suspicion_and_latches_release_off(tmp_path):
    path = tmp_path / "feedback.jsonl"
    with FeedbackLog(path) as audit:
        source = SimulatedFeedbackSource(config(), ManualClock(1.25), audit)
        source.connect()
        sender = SimulatedFeedbackSender(source)
        window = DecisionWindow(1, 1000, 0.15, 1.5)
        condition = ReleaseCondition.FS_HIGH_RS_LOW

        for sample in (1400, 1300):
            sender.states(1, -1, sample, at_s=1.25)
        assert source.poll_latest() is not None
        assert source.stats.suspected_restart == 0

        sender.raw(b"wrong length", at_s=1.25)
        for sample in (1300, 1200, 1100):
            sender.states(1, -1, sample, at_s=1.25)
        result = evaluate_early_release(source, window, condition, current_sample=1400)
        assert result.reason == "suspected_restart" and not result.release
        assert result.packet is None
        assert source.stats == FeedbackStats(
            received=6, malformed=1, duplicate=1, out_of_order=3, suspected_restart=1
        )

        sender.states(1, -1, 1500, at_s=1.25)
        result = evaluate_early_release(source, window, condition, current_sample=1500)
        assert result.packet is not None and result.packet.data.neural_sample == 1500
        assert result.reason == "suspected_restart" and not result.release

    records = read_log(path)
    assert [row for row in records if row["kind"] == "suspected_restart"] == [
        {"kind": "suspected_restart", "at_s": 1.25, "packet_id": 5, "out_of_order_count": 2}
    ]
    assert [row["reason"] for row in records if row["kind"] == "decision"] == [
        "suspected_restart",
        "suspected_restart",
    ]


def test_classifier_packets_are_logged_but_do_not_drive_fs_rs_decisions(tmp_path):
    with FeedbackLog(tmp_path / "feedback.jsonl") as audit:
        source = SimulatedFeedbackSource(
            config(packet_schema="prestim_classifier_v1"), ManualClock(1.25), audit
        )
        source.connect()
        sender = SimulatedFeedbackSender(source)
        sender.classifier(-1, 0.5, 1200, at_s=1.2)
        result = evaluate_early_release(
            source,
            DecisionWindow(1, 1000, 0.15, 1.5),
            ReleaseCondition.FS_HIGH_RS_LOW,
            current_sample=1250,
        )
        assert result.packet is not None
        assert result.packet.data == PrestimClassifierV1(-1, 0.5, 1200)
        assert result.reason == "not_fs_rs"
