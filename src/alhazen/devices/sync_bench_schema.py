"""The file the sync-line bench writes: what it asked the lines to do, and
when the host wrote each edge.

``sync_bench_expected.json`` is written by the ``sync.lines`` measurement
(modes/measure_sync.py) and read against a recording of the same lines, to
check the wiring and the decode. UTF-8 JSON::

    {"schema": "alhazen.sync-bench/1",
     "created_utc": "<ISO 8601>",
     "pulse_ms": <float>,
     "lines": {"<line name>": <recorded bit, or null>},
     "events": [{"i": <int>, "kind": "pulse" | "level_on" | "level_off",
                 "lines": ["<line name>", ...],
                 "t_rise_host_s": <float or null>,
                 "t_fall_host_s": <float or null>}]}

- ``lines`` is every line the rig drives (``sync.lines``), in word order,
  with the bit of the recording's digital word it is wired to; null for a
  line the rig says is not recorded.
- ``events`` are in the order they were asked for; ``i`` counts from 0.
  ``lines`` of one event changed in ONE write.
- Times are the host clock in seconds from the start of the bench (the
  session clock of that run), read when the driver's write returned. They
  are when the host wrote, not when the line changed.
- A ``pulse`` has both times. A ``level_on`` has a rise and a null fall; a
  ``level_off`` a fall and a null rise. A time is also null when that write
  did not happen (the output failed, or the bench was stopped first).

Nothing here imports the rest of alhazen, so a reader can use it alone.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

SYNC_BENCH_SCHEMA: Literal["alhazen.sync-bench/1"] = "alhazen.sync-bench/1"
SYNC_BENCH_FILENAME = "sync_bench_expected.json"


class SyncBenchEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    i: int
    kind: Literal["pulse", "level_on", "level_off"]
    lines: list[str]
    t_rise_host_s: float | None
    t_fall_host_s: float | None


class SyncBenchExpected(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_: Literal["alhazen.sync-bench/1"] = SYNC_BENCH_SCHEMA
    created_utc: str
    pulse_ms: float
    lines: dict[str, int | None]
    events: list[SyncBenchEvent]

    @model_validator(mode="before")
    @classmethod
    def _schema_key(cls, data: object) -> object:
        # The file's key is "schema", a name pydantic's BaseModel has taken.
        if isinstance(data, dict) and "schema" in data:
            data = dict(data)
            data["schema_"] = data.pop("schema")
        return data

    @model_validator(mode="after")
    def _valid(self) -> SyncBenchExpected:
        for n, event in enumerate(self.events):
            if event.i != n:
                raise ValueError(f"events[{n}].i is {event.i}: events count from 0, in order")
            unknown = [line for line in event.lines if line not in self.lines]
            if unknown or not event.lines:
                raise ValueError(f"events[{n}] names lines not in 'lines': {unknown}")
        return self

    def to_json(self) -> str:
        data = self.model_dump()
        ordered = {"schema": data.pop("schema_"), **data}
        return json.dumps(ordered, indent=2, ensure_ascii=False) + "\n"

    def write(self, path: Path) -> None:
        path.write_text(self.to_json(), encoding="utf-8")

    @classmethod
    def read(cls, path: Path) -> SyncBenchExpected:
        return cls.model_validate(json.loads(path.read_text(encoding="utf-8")))
