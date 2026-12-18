"""What a rig test found: one check per claim, and the report that holds them.

The states are measure mode's (docs/measure-rig.md): ``passed`` / ``failed``
for a check with a right answer, ``measured`` for a fact with none,
``unavailable`` when this rig or run could not answer it (a stand-in device, no
recording), ``blocked`` when a check it needs gave nothing, ``error`` when it
raised. Every check says what it cannot claim: a played buffer is not fluid
delivered, and a pulse sent is not a pulse recorded until the recording was
read.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PASSED, FAILED, MEASURED = "passed", "failed", "measured"
UNAVAILABLE, BLOCKED, ERROR = "unavailable", "blocked", "error"
STATES = (PASSED, FAILED, MEASURED, UNAVAILABLE, BLOCKED, ERROR)
RESULTS = (PASSED, MEASURED)


@dataclass
class Check:
    key: str
    title: str
    state: str
    summary: str
    values: dict[str, Any] = field(default_factory=dict)
    cannot_claim: str = ""

    def __post_init__(self) -> None:
        if self.state not in STATES:
            raise ValueError(f"unknown check state {self.state!r}")


@dataclass
class TestResult:
    test: str                 # rt1..rt6
    task: str                 # rig-display, ...
    title: str
    run_dir: str | None
    exit_code: int | None
    bench: bool
    recording: str | None
    checks: list[Check] = field(default_factory=list)

    @property
    def state(self) -> str:
        states = [c.state for c in self.checks]
        if not states:
            return ERROR
        if ERROR in states:
            return ERROR
        if FAILED in states:
            return FAILED
        if all(s in (UNAVAILABLE, BLOCKED) for s in states):
            return UNAVAILABLE
        return PASSED


@dataclass
class RigTestReport:
    rig: str
    rig_name: str
    alhazen: str
    started_utc: str
    results: list[TestResult] = field(default_factory=list)
    finished_utc: str | None = None

    @property
    def ok(self) -> bool:
        return bool(self.results) and all(r.state != FAILED and r.state != ERROR
                                          for r in self.results)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        for result, raw in zip(self.results, data["results"]):
            raw["state"] = result.state
        data["ok"] = self.ok
        data["schema"] = "alhazen.rig-test/1"
        return data

    def render(self) -> str:
        lines = [f"Rig tests: {self.rig_name} ({self.rig})", f"alhazen {self.alhazen}, "
                 f"started {self.started_utc}", ""]
        for r in self.results:
            mode = "bench" if r.bench else "with a tester"
            lines.append(f"{r.state.upper():<12}{r.test.upper()} {r.title} ({mode})")
            if r.run_dir:
                lines.append(f"            run: {r.run_dir}")
            if r.recording:
                lines.append(f"            recording: {r.recording}")
            for c in r.checks:
                lines.append(f"  {c.state:<11} {c.title}: {c.summary}")
                if c.cannot_claim:
                    lines.append(f"              cannot claim: {c.cannot_claim}")
            lines.append("")
        lines.append("OK" if self.ok else "NOT OK: a check failed or raised")
        return "\n".join(lines)

    def save(self, out_dir: Path) -> Path:
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = self.started_utc.replace(":", "").replace("-", "")[:15]
        path = out_dir / f"rig-{self.rig_name}_{stamp}.json"
        n = 1
        while path.exists():
            n += 1
            path = out_dir / f"rig-{self.rig_name}_{stamp}-{n}.json"
        path.write_text(json.dumps(self.to_dict(), indent=2, sort_keys=True, default=str),
                        encoding="utf-8")
        path.with_suffix(".txt").write_text(self.render() + "\n", encoding="utf-8")
        return path


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_report(path: Path | str) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))
