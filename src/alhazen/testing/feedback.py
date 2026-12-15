"""Deterministic feedback senders and replay without sockets or hardware."""

from __future__ import annotations

import json
import struct
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

    from alhazen.devices.feedback import SimulatedFeedbackSource


class SimulatedFeedbackSender:
    def __init__(self, receiver: SimulatedFeedbackSource) -> None:
        self._receiver = receiver

    def raw(self, payload: bytes, *, at_s: float) -> None:
        self._receiver.send(payload, received_s=at_s)

    def states(self, fs: int, rs: int, sample: int, *, at_s: float) -> None:
        self.raw(struct.pack("<iiQ", fs, rs, sample), at_s=at_s)

    def classifier(self, class_id: int, confidence: float, sample: int, *, at_s: float) -> None:
        self.raw(struct.pack("<bfQ", class_id, confidence, sample), at_s=at_s)


def replay_packet_log(path: Path, receiver: SimulatedFeedbackSource) -> int:
    """Schedule raw datagrams at recorded times, including rejected packets."""
    count = 0
    with path.open(encoding="utf-8") as log:
        if json.loads(next(log, "null")) != {"kind": "format", "version": 1}:
            raise ValueError("expected feedback log format version 1")
        cfg = json.loads(next(log, "null"))
        if (
            not cfg
            or cfg.get("kind") != "config"
            or cfg.get("packet_schema") != receiver.config.packet_schema
        ):
            raise ValueError("replay receiver must use the recorded packet schema")
        for line in log:
            row = json.loads(line)
            if row["kind"] == "packet":
                receiver.send(bytes.fromhex(row["payload_hex"]), received_s=row["received_s"])
                count += 1
    return count
