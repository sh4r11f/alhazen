"""Offline SpikeGLX recording verification, event recovery, and sync-bench checks.

After a session recorded alongside SpikeGLX, this module proves — or refuses —
that every task event on every mapped digital line appears at the right sample
in the right recording, maps NI samples to imec probe samples through observed
sync-wave edges (never nominal sample-rate ratios), and writes machine- and
human-readable verification reports (``report.json`` and ``report.md``).

Verdict discipline:
- Any recording identity mismatch, missing required edge, extra edge on a
  mapped bit, or ambiguous match is an explicit error (``FAIL``), never a
  silent warning.
- Acceptance limits must be supplied explicitly. With no limits given, a clean
  run reports ``no limits set`` and never prints ``PASS``.
"""

from __future__ import annotations

import json
import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import yaml
from pydantic import ValidationError

from alhazen._recording_defaults import DEFAULT_MIN_WIDTH_SAMPLES
from alhazen.analysis import presentations as presentations_mod
from alhazen.analysis import streams as streams_mod
from alhazen.analysis import sync as sync_mod
from alhazen.analysis.io import spikeglx
from alhazen.analysis.io.session import RunData, load_run
from alhazen.devices.sync_bench_schema import (
    SYNC_BENCH_SCHEMA,
    SyncBenchExpected,
)
from alhazen.errors import DataError

DEFAULT_SIMULTANEOUS_TOLERANCE_SAMPLES = 2


# ---------------------------------------------------------------------- errors


class RecordingVerificationError(DataError):
    """Base error for offline SpikeGLX recording verification failures."""


class RecordingIdentityMismatchError(RecordingVerificationError):
    """The SpikeGLX recording's run/gate/trigger does not match the session."""


class MissingEdgeError(RecordingVerificationError):
    """A logged task event has no matching edge on its mapped NI digital bit."""


class ExtraEdgeError(RecordingVerificationError):
    """A mapped NI digital bit contains an edge that matches no logged event."""


class AmbiguousMatchError(RecordingVerificationError):
    """Multiple edges or pairings match equally well, or event order disagrees."""


# ---------------------------------------------------------------------- limits


@dataclass(frozen=True)
class VerificationLimits:
    """Explicit acceptance limits for recording verification.

    Every field defaults to ``None`` (unset). A report never produces ``PASS``
    unless at least one limit is set and every set limit is satisfied.
    """

    max_residual_rms_ms: float | None = None
    max_residual_max_ms: float | None = None
    max_drift_ppm: float | None = None
    max_latency_p95_ms: float | None = None
    max_latency_max_ms: float | None = None
    max_stream_residual_rms_ms: float | None = None
    max_stream_residual_max_ms: float | None = None
    max_stream_drift_ppm: float | None = None

    def __post_init__(self) -> None:
        for name, value in self.to_dict().items():
            if value is not None and (
                isinstance(value, bool) or not math.isfinite(value) or value <= 0
            ):
                raise DataError(f"{name} must be a positive finite number, got {value!r}")

    @property
    def has_any(self) -> bool:
        return any(value is not None for value in self.to_dict().values())

    def to_dict(self) -> dict[str, float | None]:
        return {
            "max_residual_rms_ms": self.max_residual_rms_ms,
            "max_residual_max_ms": self.max_residual_max_ms,
            "max_drift_ppm": self.max_drift_ppm,
            "max_latency_p95_ms": self.max_latency_p95_ms,
            "max_latency_max_ms": self.max_latency_max_ms,
            "max_stream_residual_rms_ms": self.max_stream_residual_rms_ms,
            "max_stream_residual_max_ms": self.max_stream_residual_max_ms,
            "max_stream_drift_ppm": self.max_stream_drift_ppm,
        }

    def check_metrics(
        self,
        *,
        residual_rms_ms: float | None = None,
        residual_max_ms: float | None = None,
        drift_ppm: float | None = None,
        latency_p95_ms: float | None = None,
        latency_max_ms: float | None = None,
        stream_maps: Mapping[str, streams_mod.StreamMap] | None = None,
        unsupported: Collection[str] = (),
    ) -> list[str]:
        """Return a list of human-readable limit violations (empty if all pass).

        Fails closed: every explicitly configured limit must be supported,
        present, finite, and within bound.
        """
        unsupported_set = set(unsupported)
        violations: list[str] = []
        checks = (
            (
                "max_residual_rms_ms",
                "alignment residual rms",
                residual_rms_ms,
                self.max_residual_rms_ms,
                "ms",
            ),
            (
                "max_residual_max_ms",
                "alignment residual max",
                residual_max_ms,
                self.max_residual_max_ms,
                "ms",
            ),
            (
                "max_drift_ppm",
                "alignment clock drift",
                None if drift_ppm is None else abs(drift_ppm),
                self.max_drift_ppm,
                "ppm",
            ),
            (
                "max_latency_p95_ms",
                "host-to-recording latency p95",
                latency_p95_ms,
                self.max_latency_p95_ms,
                "ms",
            ),
            (
                "max_latency_max_ms",
                "host-to-recording latency max",
                latency_max_ms,
                self.max_latency_max_ms,
                "ms",
            ),
        )
        for key, label, value, limit, unit in checks:
            if limit is None:
                continue
            if key in unsupported_set:
                violations.append(
                    f"{label} limit {limit:g} {unit} is not supported in this verification mode"
                )
            elif value is None:
                violations.append(f"{label} is unavailable (required by limit {limit:g} {unit})")
            elif not math.isfinite(value):
                violations.append(
                    f"{label} is non-finite ({value!r}; required by limit {limit:g} {unit})"
                )
            elif value > limit:
                violations.append(f"{label} {value:.3f} {unit} exceeds limit {limit:g} {unit}")

        stream_specs = (
            (
                "max_stream_residual_rms_ms",
                "stream residual rms",
                self.max_stream_residual_rms_ms,
                "ms",
                lambda smap: smap.residual_rms_ms,
            ),
            (
                "max_stream_residual_max_ms",
                "stream residual max",
                self.max_stream_residual_max_ms,
                "ms",
                lambda smap: smap.residual_max_ms,
            ),
            (
                "max_stream_drift_ppm",
                "stream drift",
                self.max_stream_drift_ppm,
                "ppm",
                lambda smap: abs(smap.drift_ppm),
            ),
        )
        maps = stream_maps or {}
        for key, label, limit, unit, getter in stream_specs:
            if limit is None:
                continue
            if key in unsupported_set:
                violations.append(
                    f"{label} limit {limit:g} {unit} is not supported in this verification mode"
                )
                continue
            if not maps:
                violations.append(
                    f"{label} is unavailable (no probe stream sync maps; "
                    f"required by limit {limit:g} {unit})"
                )
                continue
            for name, smap in sorted(maps.items()):
                value = getter(smap)
                if not math.isfinite(value):
                    violations.append(
                        f"stream {name} {label} is non-finite ({value!r}; "
                        f"required by limit {limit:g} {unit})"
                    )
                elif value > limit:
                    violations.append(
                        f"stream {name} {label} {value:.3f} {unit} exceeds limit {limit:g} {unit}"
                    )
        return violations


def load_limits(path: Path | str) -> VerificationLimits:
    """Load :class:`VerificationLimits` from a YAML or JSON file."""
    path = Path(path)
    if not path.exists():
        raise DataError(f"limits file not found: {path}")
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise DataError(f"limits file {path} must contain a mapping of limit names to numbers")
    known = set(VerificationLimits().to_dict())
    unknown = sorted(set(raw) - known)
    if unknown:
        raise DataError(
            f"unknown limit key(s) in {path}: {unknown} (expected subset of {sorted(known)})"
        )
    kwargs: dict[str, float | None] = {}
    for key, val in raw.items():
        if val is None:
            kwargs[key] = None
        elif isinstance(val, bool) or not isinstance(val, int | float):
            raise DataError(f"limit {key!r} in {path} must be a number, got {val!r}")
        else:
            kwargs[key] = float(val)
    return VerificationLimits(**kwargs)


# ----------------------------------------------------------- identity checking


def check_recording_identity(run_dir: Path | str, ni_bin_path: Path | str) -> str:
    """Verify the NI recording's run/gate/trigger against ``recording_pointer.yaml``.

    Returns ``"verified"`` when at least one explicit SpikeGLX identity
    constraint in ``recording_pointer.yaml`` matched ``ni_bin_path``, or
    ``"unverified"`` when no usable pointer constraint exists.

    Raises :class:`RecordingIdentityMismatchError` when the pointer records a
    verified run identity (or ``expected_run`` / ``run_glob``) that disagrees
    with ``ni_bin_path``.
    """
    pointer_path = Path(run_dir) / "recording_pointer.yaml"
    if not pointer_path.exists():
        return "unverified"
    pointer = yaml.safe_load(pointer_path.read_text(encoding="utf-8")) or {}
    if not isinstance(pointer, dict):
        return "unverified"
    if pointer.get("system") not in (None, "spikeglx"):
        return "unverified"

    found = spikeglx.run_identity(ni_bin_path)
    checked = False
    verification = pointer.get("verification")
    if isinstance(verification, dict):
        exp_run = verification.get("run_name") or verification.get("expected_run")
        exp_gate = verification.get("gate")
        exp_trigger = verification.get("trigger")
        exp_gate_int = int(exp_gate) if exp_gate is not None and int(exp_gate) >= 0 else None
        exp_trigger_int = (
            int(exp_trigger) if exp_trigger is not None and int(exp_trigger) >= 0 else None
        )
        if exp_run is not None or exp_gate_int is not None or exp_trigger_int is not None:
            checked = True
            if found is None:
                raise RecordingIdentityMismatchError(
                    f"NI binary {Path(ni_bin_path).name!r} carries no SpikeGLX run/gate/trigger "
                    f"identity, but recording_pointer.yaml expects run={exp_run!r} "
                    f"gate={exp_gate!r} trigger={exp_trigger!r}"
                )
            found_run, found_gate, found_trigger = found
            mismatches: list[str] = []
            if exp_run is not None and found_run != str(exp_run):
                mismatches.append(f"run {found_run!r} != expected {exp_run!r}")
            if exp_gate_int is not None and found_gate != exp_gate_int:
                mismatches.append(f"gate g{found_gate} != expected g{exp_gate_int}")
            if exp_trigger_int is not None and found_trigger != str(exp_trigger_int):
                mismatches.append(f"trigger t{found_trigger} != expected t{exp_trigger_int}")
            if mismatches:
                raise RecordingIdentityMismatchError(
                    f"recording identity mismatch for {Path(ni_bin_path).name}: "
                    f"{'; '.join(mismatches)}"
                )

    run_glob = pointer.get("run_glob")
    if run_glob:
        checked = True
        if found is None:
            raise RecordingIdentityMismatchError(
                f"NI binary {Path(ni_bin_path).name!r} carries no SpikeGLX run/gate/trigger "
                f"identity, but recording_pointer.yaml expects run_glob {run_glob!r}"
            )
        folder_name = f"{found[0]}_g{found[1]}"
        if not fnmatchcase(folder_name, str(run_glob)):
            raise RecordingIdentityMismatchError(
                f"recording identity mismatch for {Path(ni_bin_path).name}: "
                f"{folder_name!r} does not match recording_pointer.yaml run_glob {run_glob!r}"
            )
    return "verified" if checked else "unverified"


# -------------------------------------------------------------- event recovery


@dataclass(frozen=True)
class LoggedEvent:
    """One logged task event extracted from ``RunData.events``."""

    log_index: int
    event: str
    bit: int
    trial: int | None
    kind: str  # "pulse", "level", "level_on", "level_off"
    host_time_s: float
    t_rise_host_s: float | None = None
    t_fall_host_s: float | None = None

    @property
    def match_host_time_s(self) -> float:
        if self.kind == "level_off":
            return self.t_fall_host_s if self.t_fall_host_s is not None else self.host_time_s
        return self.t_rise_host_s if self.t_rise_host_s is not None else self.host_time_s


@dataclass(frozen=True)
class RecoveredEvent:
    """One task event recovered from the NI digital word (and mapped to probes)."""

    log_index: int
    event: str
    bit: int
    trial: int | None
    kind: str
    host_time_s: float
    ni_rise_sample: int | None
    ni_fall_sample: int | None
    ni_time_s: float
    residual_ms: float
    width_samples: int | None = None
    imec_rise_samples: dict[str, int] = field(default_factory=dict)
    imec_fall_samples: dict[str, int | None] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "log_index": self.log_index,
            "event": self.event,
            "bit": self.bit,
            "trial": self.trial,
            "kind": self.kind,
            "host_time_s": self.host_time_s,
            "ni_rise_sample": self.ni_rise_sample,
            "ni_fall_sample": self.ni_fall_sample,
            "ni_time_s": self.ni_time_s,
            "residual_ms": self.residual_ms,
            "width_samples": self.width_samples,
            "imec_rise_samples": dict(self.imec_rise_samples),
            "imec_fall_samples": dict(self.imec_fall_samples),
        }


@dataclass(frozen=True)
class EventMismatch:
    """One concrete recovery or identity failure."""

    kind: str  # identity_mismatch, missing_edge, extra_edge, ambiguous_match, alignment_error
    detail: str
    event: str | None = None
    bit: int | None = None
    trial: int | None = None
    host_time_s: float | None = None
    ni_sample: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "detail": self.detail,
            "event": self.event,
            "bit": self.bit,
            "trial": self.trial,
            "host_time_s": self.host_time_s,
            "ni_sample": self.ni_sample,
        }


@dataclass(frozen=True)
class LatencyDistribution:
    """Host-to-recording residual latency summary across recovered events."""

    n_events: int
    median_ms: float
    p95_ms: float
    max_ms: float
    worst_trial: int | None
    worst_event: str | None
    worst_host_time_s: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "n_events": self.n_events,
            "median_ms": self.median_ms,
            "p95_ms": self.p95_ms,
            "max_ms": self.max_ms,
            "worst_trial": self.worst_trial,
            "worst_event": self.worst_event,
            "worst_host_time_s": self.worst_host_time_s,
        }


@dataclass(frozen=True)
class EventRecoveryResult:
    """Exact recovered events and clock fits for one session + SpikeGLX run."""

    fit: sync_mod.AlignmentFit
    ni_rate_hz: float
    recovered: tuple[RecoveredEvent, ...]
    counts_per_event: dict[str, dict[str, int]]
    stream_maps: dict[str, streams_mod.StreamMap]
    stream_rates_hz: dict[str, float]
    latency: LatencyDistribution | None


def _finite_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _optional_int(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _extract_logged_events(
    run: RunData, recorded_bits: Mapping[str, tuple[int, str]]
) -> list[LoggedEvent]:
    """Read mapped task events from ``run.events``, including optional host rise/fall times."""
    if run.events.empty or "event" not in run.events or "t" not in run.events:
        return []
    out: list[LoggedEvent] = []
    # A session writes trial_index; hand-built tables (and older tests) say trial.
    trial_col = next((c for c in ("trial", "trial_index") if c in run.events.columns), None)
    has_payload = "payload_json" in run.events.columns
    has_rise = "t_rise_host_s" in run.events.columns
    has_fall = "t_fall_host_s" in run.events.columns
    has_kind = "sync_kind" in run.events.columns or "kind" in run.events.columns
    kind_col = "sync_kind" if "sync_kind" in run.events.columns else "kind"

    for row_idx, row in run.events.iterrows():
        name = str(row["event"])
        if name not in recorded_bits:
            continue
        bit = recorded_bits[name][0]
        host_t = _finite_float(row["t"])
        if host_t is None:
            continue
        trial = _optional_int(row[trial_col]) if trial_col is not None else None

        payload: dict[str, Any] = {}
        if has_payload:
            raw = row["payload_json"]
            if raw is not None and not (isinstance(raw, float) and pd.isna(raw)):
                try:
                    parsed = json.loads(str(raw))
                    if isinstance(parsed, dict):
                        payload = parsed
                except json.JSONDecodeError as err:
                    raise DataError(
                        f"event {name!r} at t={host_t} has invalid payload_json: {err}"
                    ) from err

        t_rise = _finite_float(row["t_rise_host_s"]) if has_rise else None
        if t_rise is None:
            t_rise = _finite_float(payload.get("t_rise_host_s"))

        t_fall = _finite_float(row["t_fall_host_s"]) if has_fall else None
        if t_fall is None:
            t_fall = _finite_float(payload.get("t_fall_host_s"))

        raw_kind = row[kind_col] if has_kind else None
        if raw_kind is None or (isinstance(raw_kind, float) and pd.isna(raw_kind)):
            raw_kind = payload.get("sync_kind") or payload.get("kind")
        if raw_kind is not None:
            kind = str(raw_kind).strip().lower()
            if kind not in ("pulse", "level", "level_on", "level_off"):
                raise DataError(f"event {name!r} has unsupported sync kind {kind!r}")
        elif t_fall is not None:
            kind = "level"
        else:
            kind = "pulse"

        out.append(
            LoggedEvent(
                log_index=int(row_idx) if isinstance(row_idx, int | np.integer) else len(out),
                event=name,
                bit=bit,
                trial=trial,
                kind=kind,
                host_time_s=host_t,
                t_rise_host_s=t_rise,
                t_fall_host_s=t_fall,
            )
        )
    return out


def _compute_latency(recovered: Sequence[RecoveredEvent]) -> LatencyDistribution | None:
    if not recovered:
        return None
    abs_res = np.asarray([abs(ev.residual_ms) for ev in recovered], dtype=float)
    worst_idx = int(np.argmax(abs_res))
    worst = recovered[worst_idx]
    return LatencyDistribution(
        n_events=len(recovered),
        median_ms=float(np.median(abs_res)),
        p95_ms=float(np.percentile(abs_res, 95)),
        max_ms=float(abs_res[worst_idx]),
        worst_trial=worst.trial,
        worst_event=worst.event,
        worst_host_time_s=worst.host_time_s,
    )


def _match_bit_events(
    event_name: str,
    bit: int,
    logged: Sequence[LoggedEvent],
    bit_edges: spikeglx.BitEdges | None,
    fit: sync_mod.AlignmentFit,
    ni_rate_hz: float,
    tolerance_s: float,
) -> tuple[list[RecoveredEvent], list[EventMismatch], dict[str, int]]:
    """Strictly match all logged events on one bit against observed NI edges."""
    rises = bit_edges.rises if bit_edges is not None else np.empty(0, dtype=np.int64)
    falls = bit_edges.falls if bit_edges is not None else np.empty(0, dtype=np.int64)
    widths = bit_edges.widths if bit_edges is not None else np.empty(0, dtype=np.int64)
    rise_times = rises.astype(float) / ni_rate_hz
    fall_times = falls.astype(float) / ni_rate_hz

    rise_events = [ev for ev in logged if ev.kind != "level_off"]
    fall_only_events = [ev for ev in logged if ev.kind == "level_off"]

    recovered: list[RecoveredEvent] = []
    mismatches: list[EventMismatch] = []
    used_rises: set[int] = set()
    used_falls: set[int] = set()
    prev_rise_idx = -1

    for ev in rise_events:
        predicted_s = float(fit.to_neural(ev.match_host_time_s))
        candidates = np.flatnonzero(np.abs(rise_times - predicted_s) <= tolerance_s)
        if candidates.size == 0:
            mismatches.append(
                EventMismatch(
                    kind="missing_edge",
                    event=event_name,
                    bit=bit,
                    trial=ev.trial,
                    host_time_s=ev.match_host_time_s,
                    detail=(
                        f"missing rising edge for {event_name!r} (bit {bit}, "
                        f"trial={ev.trial}) expected near NI {predicted_s:.6f} s"
                    ),
                )
            )
            continue
        if candidates.size > 1:
            samples = [int(rises[int(c)]) for c in candidates]
            mismatches.append(
                EventMismatch(
                    kind="ambiguous_match",
                    event=event_name,
                    bit=bit,
                    trial=ev.trial,
                    host_time_s=ev.match_host_time_s,
                    detail=(
                        f"ambiguous rising edge for {event_name!r} (bit {bit}, "
                        f"trial={ev.trial}): {candidates.size} NI edges within "
                        f"{tolerance_s * 1000:.1f} ms at samples {samples}"
                    ),
                )
            )
            continue
        chosen = int(candidates[0])
        if chosen in used_rises:
            mismatches.append(
                EventMismatch(
                    kind="ambiguous_match",
                    event=event_name,
                    bit=bit,
                    trial=ev.trial,
                    host_time_s=ev.match_host_time_s,
                    ni_sample=int(rises[chosen]),
                    detail=(
                        f"ambiguous match for {event_name!r} (bit {bit}, trial={ev.trial}): "
                        f"NI sample {int(rises[chosen])} was already claimed by an earlier event"
                    ),
                )
            )
            continue
        if chosen < prev_rise_idx:
            mismatches.append(
                EventMismatch(
                    kind="ambiguous_match",
                    event=event_name,
                    bit=bit,
                    trial=ev.trial,
                    host_time_s=ev.match_host_time_s,
                    ni_sample=int(rises[chosen]),
                    detail=(
                        f"order mismatch for {event_name!r} (bit {bit}, trial={ev.trial}): "
                        f"NI sample {int(rises[chosen])} precedes previous matched sample "
                        f"{int(rises[prev_rise_idx])}"
                    ),
                )
            )
            continue
        used_rises.add(chosen)
        prev_rise_idx = chosen

        ni_rise = int(rises[chosen])
        width = int(widths[chosen])
        ni_fall: int | None = ni_rise + width if width >= 0 else None
        if ni_fall is not None:
            fall_pos = int(np.searchsorted(falls, ni_fall))
            if fall_pos < falls.size and int(falls[fall_pos]) == ni_fall:
                used_falls.add(fall_pos)

        # If the event explicitly recorded a host falling time, verify the falling edge too.
        if ev.t_fall_host_s is not None:
            pred_fall_s = float(fit.to_neural(ev.t_fall_host_s))
            if ni_fall is None:
                mismatches.append(
                    EventMismatch(
                        kind="missing_edge",
                        event=event_name,
                        bit=bit,
                        trial=ev.trial,
                        host_time_s=ev.t_fall_host_s,
                        detail=(
                            f"missing falling edge for {event_name!r} (bit {bit}, "
                            f"trial={ev.trial}): level remained high through file end, "
                            f"expected fall near NI {pred_fall_s:.6f} s"
                        ),
                    )
                )
                continue
            obs_fall_s = ni_fall / ni_rate_hz
            if abs(obs_fall_s - pred_fall_s) > tolerance_s:
                mismatches.append(
                    EventMismatch(
                        kind="missing_edge",
                        event=event_name,
                        bit=bit,
                        trial=ev.trial,
                        host_time_s=ev.t_fall_host_s,
                        ni_sample=ni_fall,
                        detail=(
                            f"falling edge mismatch for {event_name!r} (bit {bit}, "
                            f"trial={ev.trial}): observed fall at NI {obs_fall_s:.6f} s, "
                            f"expected near {pred_fall_s:.6f} s"
                        ),
                    )
                )
                continue

        obs_rise_s = ni_rise / ni_rate_hz
        recovered.append(
            RecoveredEvent(
                log_index=ev.log_index,
                event=event_name,
                bit=bit,
                trial=ev.trial,
                kind=ev.kind,
                host_time_s=ev.match_host_time_s,
                ni_rise_sample=ni_rise,
                ni_fall_sample=ni_fall,
                ni_time_s=obs_rise_s,
                residual_ms=(obs_rise_s - predicted_s) * 1000.0,
                width_samples=width if width >= 0 else None,
            )
        )

    # Match explicit separate level_off rows against falling edges.
    prev_fall_idx = -1
    used_level_off_falls: set[int] = set()
    for ev in fall_only_events:
        predicted_s = float(fit.to_neural(ev.match_host_time_s))
        candidates = np.flatnonzero(np.abs(fall_times - predicted_s) <= tolerance_s)
        if candidates.size == 0:
            mismatches.append(
                EventMismatch(
                    kind="missing_edge",
                    event=event_name,
                    bit=bit,
                    trial=ev.trial,
                    host_time_s=ev.match_host_time_s,
                    detail=(
                        f"missing falling edge for {event_name!r} (bit {bit}, "
                        f"trial={ev.trial}) expected near NI {predicted_s:.6f} s"
                    ),
                )
            )
            continue
        if candidates.size > 1:
            samples = [int(falls[int(c)]) for c in candidates]
            mismatches.append(
                EventMismatch(
                    kind="ambiguous_match",
                    event=event_name,
                    bit=bit,
                    trial=ev.trial,
                    host_time_s=ev.match_host_time_s,
                    detail=(
                        f"ambiguous falling edge for {event_name!r} (bit {bit}, "
                        f"trial={ev.trial}): {candidates.size} NI edges within "
                        f"{tolerance_s * 1000:.1f} ms at samples {samples}"
                    ),
                )
            )
            continue
        chosen = int(candidates[0])
        if chosen in used_level_off_falls or chosen < prev_fall_idx:
            mismatches.append(
                EventMismatch(
                    kind="ambiguous_match",
                    event=event_name,
                    bit=bit,
                    trial=ev.trial,
                    host_time_s=ev.match_host_time_s,
                    ni_sample=int(falls[chosen]),
                    detail=(
                        f"ambiguous or out-of-order falling edge for {event_name!r} "
                        f"(bit {bit}, trial={ev.trial}) at NI sample {int(falls[chosen])}"
                    ),
                )
            )
            continue
        used_level_off_falls.add(chosen)
        prev_fall_idx = chosen
        ni_fall = int(falls[chosen])
        obs_fall_s = ni_fall / ni_rate_hz
        recovered.append(
            RecoveredEvent(
                log_index=ev.log_index,
                event=event_name,
                bit=bit,
                trial=ev.trial,
                kind="level_off",
                host_time_s=ev.match_host_time_s,
                ni_rise_sample=None,
                ni_fall_sample=ni_fall,
                ni_time_s=obs_fall_s,
                residual_ms=(obs_fall_s - predicted_s) * 1000.0,
            )
        )

    # Any rising edge on this mapped bit not claimed by a logged event is an extra edge.
    extra_rise_indices = [i for i in range(int(rises.size)) if i not in used_rises]
    for idx in extra_rise_indices:
        sample = int(rises[idx])
        mismatches.append(
            EventMismatch(
                kind="extra_edge",
                event=event_name,
                bit=bit,
                ni_sample=sample,
                detail=(
                    f"extra edge on mapped bit {bit} ({event_name!r}) at NI sample "
                    f"{sample} ({sample / ni_rate_hz:.6f} s) matching no logged event"
                ),
            )
        )

    counts = {
        "bit": bit,
        "logged": len(logged),
        "recorded_rises": int(rises.size),
        "recorded_falls": int(falls.size),
        "matched": len(recovered),
        "missing": sum(1 for m in mismatches if m.kind == "missing_edge"),
        "extra": len(extra_rise_indices),
        "ambiguous": sum(1 for m in mismatches if m.kind == "ambiguous_match"),
    }
    return recovered, mismatches, counts


def _raise_for_mismatch(mismatch: EventMismatch) -> None:
    if mismatch.kind == "identity_mismatch":
        raise RecordingIdentityMismatchError(mismatch.detail)
    if mismatch.kind == "missing_edge":
        raise MissingEdgeError(mismatch.detail)
    if mismatch.kind == "extra_edge":
        raise ExtraEdgeError(mismatch.detail)
    if mismatch.kind == "ambiguous_match":
        raise AmbiguousMatchError(mismatch.detail)
    raise RecordingVerificationError(mismatch.detail)


def _attach_imec_samples(
    recovered: Sequence[RecoveredEvent],
    *,
    ni_rate_hz: float,
    stream_maps: Mapping[str, streams_mod.StreamMap],
    stream_rates_hz: Mapping[str, float],
) -> tuple[RecoveredEvent, ...]:
    if not stream_maps or not recovered:
        return tuple(recovered)

    rise_indices = [i for i, ev in enumerate(recovered) if ev.ni_rise_sample is not None]
    fall_indices = [i for i, ev in enumerate(recovered) if ev.ni_fall_sample is not None]

    mapped_rises: dict[int, dict[str, int]] = {i: {} for i in range(len(recovered))}
    mapped_falls: dict[int, dict[str, int | None]] = {i: {} for i in range(len(recovered))}

    for probe, smap in sorted(stream_maps.items()):
        im_rate = stream_rates_hz[probe]
        if rise_indices:
            ni_r = np.asarray([recovered[i].ni_rise_sample for i in rise_indices], dtype=np.int64)
            im_r = smap.reference_samples_to_stream_samples(
                ni_r, reference_rate_hz=ni_rate_hz, stream_rate_hz=im_rate
            )
            for idx, sample in zip(rise_indices, im_r.tolist(), strict=True):
                mapped_rises[idx][probe] = int(sample)
        if fall_indices:
            ni_f = np.asarray([recovered[i].ni_fall_sample for i in fall_indices], dtype=np.int64)
            im_f = smap.reference_samples_to_stream_samples(
                ni_f, reference_rate_hz=ni_rate_hz, stream_rate_hz=im_rate
            )
            for idx, sample in zip(fall_indices, im_f.tolist(), strict=True):
                mapped_falls[idx][probe] = int(sample)
        for i in range(len(recovered)):
            if recovered[i].ni_fall_sample is None:
                mapped_falls[i][probe] = None

    return tuple(
        RecoveredEvent(
            log_index=ev.log_index,
            event=ev.event,
            bit=ev.bit,
            trial=ev.trial,
            kind=ev.kind,
            host_time_s=ev.host_time_s,
            ni_rise_sample=ev.ni_rise_sample,
            ni_fall_sample=ev.ni_fall_sample,
            ni_time_s=ev.ni_time_s,
            residual_ms=ev.residual_ms,
            width_samples=ev.width_samples,
            imec_rise_samples=mapped_rises[i],
            imec_fall_samples=mapped_falls[i],
        )
        for i, ev in enumerate(recovered)
    )


def recover_events(
    run: RunData,
    spikeglx_run_dir: Path | str,
    *,
    sync_bits: dict[str, int] | None = None,
    min_width_samples: int = DEFAULT_MIN_WIDTH_SAMPLES,
    tolerance_s: float = sync_mod.DEFAULT_TOLERANCE_S,
) -> EventRecoveryResult:
    """Recover every mapped task event's NI (and imec) sample, or raise a specific error.

    Raises:
        RecordingIdentityMismatchError: wrong run/gate/trigger vs pointer or across streams.
        MissingEdgeError: a logged event has no matching NI edge.
        ExtraEdgeError: a mapped NI bit has an edge matching no logged event.
        AmbiguousMatchError: multiple edges/pairings match or event order disagrees.
    """
    report = verify_recording(
        run,
        spikeglx_run_dir,
        sync_bits=sync_bits,
        min_width_samples=min_width_samples,
        tolerance_s=tolerance_s,
        limits=None,
    )
    if report.mismatches:
        _raise_for_mismatch(report.mismatches[0])
    assert report.fit is not None and report.ni_rate_hz is not None
    return EventRecoveryResult(
        fit=report.fit,
        ni_rate_hz=report.ni_rate_hz,
        recovered=report.recovered,
        counts_per_event=report.counts_per_event,
        stream_maps=report.stream_maps,
        stream_rates_hz=report.stream_rates_hz,
        latency=report.latency,
    )


# --------------------------------------------------------- verification report


@dataclass(frozen=True)
class VerificationReport:
    """Complete offline verification report for one session + SpikeGLX run."""

    verdict: str  # "PASS", "FAIL", or "NO_LIMITS"
    run_dir: str
    spikeglx_run_dir: str
    ni_file: str | None
    ni_rate_hz: float | None
    fit: sync_mod.AlignmentFit | None
    counts_per_event: dict[str, dict[str, int]]
    latency: LatencyDistribution | None
    stream_maps: dict[str, streams_mod.StreamMap]
    stream_rates_hz: dict[str, float]
    mismatches: tuple[EventMismatch, ...]
    limits: VerificationLimits | None
    limit_violations: tuple[str, ...]
    recovered: tuple[RecoveredEvent, ...] = ()
    identity_status: str = "unverified"
    written_utc: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
    )
    # Recovery by order (analysis/presentations.py): None unless it was asked
    # for, and then the report gains a ``presentations`` key and section.
    presentations: presentations_mod.PresentationRecovery | None = None
    base: str | None = None

    @property
    def ok(self) -> bool:
        return self.verdict != "FAIL"

    @property
    def display_verdict(self) -> str:
        if self.verdict == "NO_LIMITS":
            return "no limits set"
        return self.verdict

    def to_dict(self) -> dict[str, Any]:
        return {
            **self._to_dict(),
            **(
                {"presentations": self.presentations.to_dict()}
                if self.presentations is not None
                else {}
            ),
        }

    def _to_dict(self) -> dict[str, Any]:
        return {
            "schema": "alhazen.verify-recording/1",
            "written_utc": self.written_utc,
            "verdict": self.display_verdict,
            "ok": self.ok,
            "recording_identity": self.identity_status,
            "ni_file": self.ni_file,
            "ni_rate_hz": self.ni_rate_hz,
            "alignment": self.fit.to_dict() if self.fit is not None else None,
            "counts_per_event": self.counts_per_event,
            "latency_ms": self.latency.to_dict() if self.latency is not None else None,
            "streams": {name: smap.to_dict() for name, smap in sorted(self.stream_maps.items())},
            "mismatches": [m.to_dict() for m in self.mismatches],
            "limits": self.limits.to_dict()
            if self.limits is not None and self.limits.has_any
            else None,
            "limit_violations": list(self.limit_violations),
            "recovered_events": [ev.to_dict() for ev in self.recovered],
        }

    def render_markdown(self) -> str:
        identity_label = (
            "unverified (no usable recording_pointer.yaml)"
            if self.identity_status == "unverified"
            else self.identity_status
        )
        lines: list[str] = [
            "# SpikeGLX Recording Verification Report",
            "",
            f"- **Verdict**: {self.display_verdict}",
            f"- **Recording identity**: {identity_label}",
            f"- **Written (UTC)**: {self.written_utc}",
            f"- **NI file**: {self.ni_file or 'none'}",
        ]
        if self.ni_rate_hz is not None:
            lines.append(f"- **NI sample rate**: {self.ni_rate_hz:.6f} Hz")
        lines.append("")

        lines.append("## Alignment (Host to NI)")
        if self.fit is None:
            lines.append("No alignment fit could be computed.")
        else:
            lines.extend(
                [
                    f"- **Primary event**: `{self.fit.event}` (bit {self.fit.bit})",
                    f"- **Matched**: {self.fit.n_matched} / {self.fit.n_behavior}",
                    f"- **Residual RMS**: {self.fit.residual_rms_ms:.4f} ms",
                    f"- **Residual max**: {self.fit.residual_max_ms:.4f} ms",
                    f"- **Drift**: {self.fit.drift_ppm:.2f} ppm",
                ]
            )
        lines.append("")

        lines.append("## Counts per Event")
        if self.counts_per_event:
            lines.extend(
                [
                    "| Event | Bit | Logged | Recorded | Matched | Missing | Extra | Ambiguous |",
                    "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
                ]
            )
            for name, c in sorted(self.counts_per_event.items()):
                lines.append(
                    f"| {name} | {c['bit']} | {c['logged']} | {c['recorded_rises']} | "
                    f"{c['matched']} | {c['missing']} | {c['extra']} | {c['ambiguous']} |"
                )
        else:
            lines.append("No mapped events.")
        lines.append("")

        lines.append("## Host-to-Recording Latency Distribution")
        if self.latency is None:
            lines.append("No recovered events.")
        else:
            lines.extend(
                [
                    f"- **Events**: {self.latency.n_events}",
                    f"- **Median**: {self.latency.median_ms:.4f} ms",
                    f"- **95th percentile**: {self.latency.p95_ms:.4f} ms",
                    f"- **Max**: {self.latency.max_ms:.4f} ms",
                    f"- **Worst trial**: {self.latency.worst_trial} ({self.latency.worst_event})",
                ]
            )
        lines.append("")

        if self.stream_maps:
            lines.append("## Probe Stream Sync Maps (Observed Sync Wave)")
            lines.extend(
                [
                    "| Stream | Edges | Residual RMS (ms) | Residual max (ms) | Drift (ppm) |",
                    "| --- | ---: | ---: | ---: | ---: |",
                ]
            )
            for name, smap in sorted(self.stream_maps.items()):
                lines.append(
                    f"| {name} | {smap.n_matched} | {smap.residual_rms_ms:.4f} | "
                    f"{smap.residual_max_ms:.4f} | {smap.drift_ppm:.2f} |"
                )
            lines.append("")

        if self.presentations is not None:
            lines.extend(self.presentations.render_markdown())

        lines.append("## Limits")
        if self.limits is None or not self.limits.has_any:
            lines.append("No limits set.")
        else:
            for key, val in self.limits.to_dict().items():
                if val is not None:
                    lines.append(f"- `{key}`: {val:g}")
            if self.limit_violations:
                lines.append("")
                lines.append("### Limit Violations")
                for violation in self.limit_violations:
                    lines.append(f"- {violation}")
        lines.append("")

        lines.append("## Mismatches")
        if not self.mismatches:
            lines.append("None.")
        else:
            for m in self.mismatches:
                lines.append(f"- **[{m.kind}]** {m.detail}")
        lines.append("")
        return "\n".join(lines)

    def save(self, out_dir: Path | str) -> tuple[Path, Path]:
        """Write ``report.json`` and ``report.md`` into ``out_dir``, and with
        recovery by order the per-presentation sample table beside them
        (``save_presentations``)."""
        target = Path(out_dir)
        target.mkdir(parents=True, exist_ok=True)
        json_path = target / "report.json"
        md_path = target / "report.md"
        json_path.write_text(json.dumps(self.to_dict(), indent=2) + "\n", encoding="utf-8")
        md_path.write_text(self.render_markdown(), encoding="utf-8")
        self.save_presentations(target)
        return json_path, md_path

    def save_presentations(self, out_dir: Path | str) -> Path | None:
        """Write ``<base>_presentation_samples.csv``: the rows of every trial
        that reconciled, and none of a trial that did not. None when recovery
        by order was not asked for."""
        if self.presentations is None:
            return None
        return self.presentations.write_table(out_dir, self.base or "session")


def verify_recording(
    run_or_dir: RunData | Path | str,
    spikeglx_run_dir: Path | str,
    *,
    sync_bits: dict[str, int] | None = None,
    min_width_samples: int = DEFAULT_MIN_WIDTH_SAMPLES,
    tolerance_s: float = sync_mod.DEFAULT_TOLERANCE_S,
    limits: VerificationLimits | None = None,
    verify_manifest: bool = True,
    presentations: presentations_mod.PresentationOptions | None = None,
) -> VerificationReport:
    """Verify every mapped event of an alhazen session against a SpikeGLX run.

    ``presentations`` also recovers which item each onset and offset edge
    was, by order against the session's presentation table
    (analysis/presentations.py); a trial that does not reconcile is a
    mismatch here and the verdict is FAIL.
    """
    run = (
        run_or_dir
        if isinstance(run_or_dir, RunData)
        else load_run(run_or_dir, verify=verify_manifest)
    )
    sglx_dir = Path(spikeglx_run_dir)
    mismatches: list[EventMismatch] = []

    if not run.sync_event_lines and not run.visual_trigger_event_bits:
        raise DataError(
            f"{run.run_dir} recorded no sync line map — cannot verify against a SpikeGLX recording"
        )
    recorded = sync_mod.recorded_bit_map(run, sync_bits)

    # Discover streams (also checks NI vs probe run/gate/trigger agreement).
    try:
        found_streams = spikeglx.find_streams(sglx_dir)
    except DataError as err:
        kind = (
            "identity_mismatch"
            if "not from one run, gate and trigger" in str(err)
            else "alignment_error"
        )
        mismatches.append(EventMismatch(kind=kind, detail=str(err)))
        return VerificationReport(
            verdict="FAIL",
            run_dir=str(run.run_dir),
            spikeglx_run_dir=str(sglx_dir),
            ni_file=None,
            ni_rate_hz=None,
            fit=None,
            counts_per_event={},
            latency=None,
            stream_maps={},
            stream_rates_hz={},
            mismatches=tuple(mismatches),
            limits=limits,
            limit_violations=(),
            identity_status="mismatch" if kind == "identity_mismatch" else "unverified",
        )

    if "nidq" not in found_streams:
        raise DataError(f"no *.nidq.bin found under {sglx_dir}")

    ni_files = found_streams["nidq"]
    ni_bin, ni_meta_path = ni_files["bin_path"], ni_files["meta_path"]
    ni_meta = spikeglx.parse_meta(ni_meta_path)
    ni_rate_hz = spikeglx.sample_rate_hz(ni_meta)

    # Check recording identity against recording_pointer.yaml.
    try:
        identity_status = check_recording_identity(run.run_dir, ni_bin)
    except RecordingIdentityMismatchError as err:
        mismatches.append(EventMismatch(kind="identity_mismatch", detail=str(err)))
        return VerificationReport(
            verdict="FAIL",
            run_dir=str(run.run_dir),
            spikeglx_run_dir=str(sglx_dir),
            ni_file=ni_bin.name,
            ni_rate_hz=ni_rate_hz,
            fit=None,
            counts_per_event={},
            latency=None,
            stream_maps={},
            stream_rates_hz={},
            mismatches=tuple(mismatches),
            limits=limits,
            limit_violations=(),
            identity_status="mismatch",
        )

    scanned = spikeglx.scan_digital_word(ni_bin, ni_meta_path, min_width_samples=min_width_samples)
    logged_all = _extract_logged_events(run, recorded)
    by_event: dict[str, list[LoggedEvent]] = {name: [] for name in recorded}
    for ev in logged_all:
        by_event[ev.event].append(ev)

    # Pick primary event for host -> NI clock fit: the mapped event with the most rises.
    rise_counts = {
        name: sum(1 for ev in evs if ev.kind != "level_off") for name, evs in by_event.items()
    }
    primary = max(rise_counts, key=lambda name: rise_counts[name])
    if rise_counts[primary] < 3:
        mismatches.append(
            EventMismatch(
                kind="alignment_error",
                event=primary,
                bit=recorded[primary][0],
                detail=(
                    f"need at least 3 rising events on a mapped line to fit host-to-NI clock; "
                    f"most numerous mapped event {primary!r} has {rise_counts[primary]}"
                ),
            )
        )
        return VerificationReport(
            verdict="FAIL",
            run_dir=str(run.run_dir),
            spikeglx_run_dir=str(sglx_dir),
            ni_file=ni_bin.name,
            ni_rate_hz=ni_rate_hz,
            fit=None,
            counts_per_event={},
            latency=None,
            stream_maps={},
            stream_rates_hz={},
            mismatches=tuple(mismatches),
            limits=limits,
            limit_violations=(),
            identity_status=identity_status,
        )

    primary_bit, primary_source = recorded[primary]
    primary_host = [ev.match_host_time_s for ev in by_event[primary] if ev.kind != "level_off"]
    primary_edges = scanned.get(primary_bit)
    primary_pulses = primary_edges.rise_times_s if primary_edges is not None else np.empty(0, float)

    try:
        identity = spikeglx.recording_identity(ni_bin, ni_meta_path)
        fit = sync_mod.fit_alignment(
            primary,
            primary_host,
            primary_pulses,
            tolerance_s=tolerance_s,
            recording=identity.key,
            recording_name=identity.name,
        )
        fit = replace(fit, bit=primary_bit, bit_source=primary_source)
    except DataError as err:
        msg = str(err)
        if "two different pairings" in msg:
            kind = "ambiguous_match"
        elif "got" in msg and "0 pulses" in msg:
            kind = "missing_edge"
        else:
            kind = "alignment_error"
        mismatches.append(EventMismatch(kind=kind, event=primary, bit=primary_bit, detail=msg))
        return VerificationReport(
            verdict="FAIL",
            run_dir=str(run.run_dir),
            spikeglx_run_dir=str(sglx_dir),
            ni_file=ni_bin.name,
            ni_rate_hz=ni_rate_hz,
            fit=None,
            counts_per_event={},
            latency=None,
            stream_maps={},
            stream_rates_hz={},
            mismatches=tuple(mismatches),
            limits=limits,
            limit_violations=(),
            identity_status=identity_status,
        )

    # Recover every mapped event on every mapped bit.
    recovered_list: list[RecoveredEvent] = []
    counts_per_event: dict[str, dict[str, int]] = {}
    for name in sorted(recorded):
        bit = recorded[name][0]
        evs, bit_mismatches, counts = _match_bit_events(
            name,
            bit,
            by_event[name],
            scanned.get(bit),
            fit,
            ni_rate_hz,
            tolerance_s,
        )
        recovered_list.extend(evs)
        mismatches.extend(bit_mismatches)
        counts_per_event[name] = counts

    recovered_list.sort(key=lambda ev: ev.log_index)

    # Align probe streams (if any) via observed sync wave edges.
    stream_maps: dict[str, streams_mod.StreamMap] = {}
    stream_rates_hz: dict[str, float] = {}
    probe_names = sorted(name for name in found_streams if name != "nidq")
    if probe_names:
        try:
            stream_maps = streams_mod.align_streams(sglx_dir)
            for pname in probe_names:
                pmeta = spikeglx.parse_meta(found_streams[pname]["meta_path"])
                stream_rates_hz[pname] = spikeglx.sample_rate_hz(pmeta)
        except DataError as err:
            mismatches.append(
                EventMismatch(kind="alignment_error", detail=f"probe sync failed: {err}")
            )

    recovered = _attach_imec_samples(
        recovered_list,
        ni_rate_hz=ni_rate_hz,
        stream_maps=stream_maps,
        stream_rates_hz=stream_rates_hz,
    )
    latency = _compute_latency(recovered)

    presented: presentations_mod.PresentationRecovery | None = None
    if presentations is not None:
        diode = (
            presentations_mod.photodiode_edges(
                ni_bin, ni_meta_path, presentations.photodiode_channel
            )
            if presentations.photodiode_channel is not None
            else None
        )
        presented = presentations_mod.recover_presentations_from_edges(
            run,
            scanned=scanned,
            fit=fit,
            ni_rate_hz=ni_rate_hz,
            recorded=recorded,
            options=presentations,
            stream_maps=stream_maps,
            stream_rates_hz=stream_rates_hz,
            photodiode_edges_s=diode,
            tolerance_s=tolerance_s,
        )
        for trial in presented.failed:
            for fault in trial.faults:
                mismatches.append(
                    EventMismatch(
                        kind="presentation",
                        event=presentations.onset_event,
                        bit=presented.onset_bit,
                        trial=trial.trial_index,
                        detail=(
                            f"trial {trial.trial_index} attempt {trial.attempt}: "
                            f"[{fault.rule}] {fault.detail}; no identity emitted for this trial"
                        ),
                    )
                )
        if presented.stray_onset_samples:
            mismatches.append(
                EventMismatch(
                    kind="presentation",
                    event=presentations.onset_event,
                    bit=presented.onset_bit,
                    ni_sample=presented.stray_onset_samples[0],
                    detail=(
                        f"{len(presented.stray_onset_samples)} onset edge(s) on bit "
                        f"{presented.onset_bit} lie outside every trial and were assigned to "
                        f"no presentation"
                    ),
                )
            )
        if presented.stray_offset_samples:
            mismatches.append(
                EventMismatch(
                    kind="presentation",
                    event=presentations.offset_event,
                    ni_sample=presented.stray_offset_samples[0],
                    detail=(
                        f"{len(presented.stray_offset_samples)} offset edge(s) of "
                        f"{presentations.offset_event} lie outside every trial and were "
                        f"assigned to no presentation"
                    ),
                )
            )

    limit_violations: list[str] = []
    if limits is not None and limits.has_any:
        limit_violations = limits.check_metrics(
            residual_rms_ms=fit.residual_rms_ms,
            residual_max_ms=fit.residual_max_ms,
            drift_ppm=fit.drift_ppm,
            latency_p95_ms=latency.p95_ms if latency is not None else None,
            latency_max_ms=latency.max_ms if latency is not None else None,
            stream_maps=stream_maps,
        )

    if mismatches or limit_violations:
        verdict = "FAIL"
    elif limits is None or not limits.has_any:
        verdict = "NO_LIMITS"
    else:
        verdict = "PASS"

    return VerificationReport(
        verdict=verdict,
        run_dir=str(run.run_dir),
        spikeglx_run_dir=str(sglx_dir),
        ni_file=ni_bin.name,
        ni_rate_hz=ni_rate_hz,
        fit=fit,
        counts_per_event=counts_per_event,
        latency=latency,
        stream_maps=stream_maps,
        stream_rates_hz=stream_rates_hz,
        mismatches=tuple(mismatches),
        limits=limits,
        limit_violations=tuple(limit_violations),
        recovered=recovered,
        identity_status=identity_status,
        presentations=presented,
        base=run.base,
    )


def recover_presentations(
    run_or_dir: RunData | Path | str,
    spikeglx_run_dir: Path | str,
    *,
    options: presentations_mod.PresentationOptions | None = None,
    sync_bits: dict[str, int] | None = None,
    min_width_samples: int = DEFAULT_MIN_WIDTH_SAMPLES,
    tolerance_s: float = sync_mod.DEFAULT_TOLERANCE_S,
    verify_manifest: bool = True,
) -> presentations_mod.PresentationRecovery:
    """Recording samples per presentation, recovered by order.

    Returns the recovery whatever it found: ``rows`` (``frame()``) holds the
    trials that reconciled and ``failed`` says, per trial, why the others
    were withheld. Raises only when there is nothing to recover against: the
    wrong recording, or no host-to-NI clock fit.
    """
    report = verify_recording(
        run_or_dir,
        spikeglx_run_dir,
        sync_bits=sync_bits,
        min_width_samples=min_width_samples,
        tolerance_s=tolerance_s,
        limits=None,
        verify_manifest=verify_manifest,
        presentations=options or presentations_mod.PresentationOptions(),
    )
    if report.presentations is None:
        _raise_for_mismatch(report.mismatches[0])
    assert report.presentations is not None
    return report.presentations


# --------------------------------------------------------- sync bench verifier


def read_sync_bench_expected(path: Path | str) -> SyncBenchExpected:
    """Read and validate ``sync_bench_expected.json`` via ``alhazen.devices.sync_bench_schema``."""
    path = Path(path)
    if not path.exists():
        raise DataError(f"sync bench expected file not found: {path}")
    try:
        expected = SyncBenchExpected.read(path)
    except (json.JSONDecodeError, ValidationError, ValueError) as err:
        raise DataError(f"{path} is not a valid {SYNC_BENCH_SCHEMA} file: {err}") from err
    if not math.isfinite(expected.pulse_ms) or expected.pulse_ms <= 0:
        raise DataError(f"{path}: 'pulse_ms' must be a positive finite number")
    if not expected.lines:
        raise DataError(f"{path}: 'lines' must be a non-empty mapping of line name -> bit|null")
    seen_bits: dict[int, str] = {}
    for lname, bit in expected.lines.items():
        if bit is None:
            continue
        if not 0 <= bit <= 15:
            raise DataError(f"{path}: line {lname!r} bit must be 0..15 or null, got {bit!r}")
        if bit in seen_bits:
            raise DataError(
                f"{path}: lines {seen_bits[bit]!r} and {lname!r} share recorded bit {bit}"
            )
        seen_bits[bit] = lname
    return expected


@dataclass(frozen=True)
class SyncBenchReport:
    """Verification report comparing ``sync_bench_expected.json`` to an NI file."""

    verdict: str  # "PASS", "FAIL", or "NO_LIMITS"
    expected_file: str
    ni_file: str
    ni_rate_hz: float
    expected_pulse_ms: float
    counts_per_line: dict[str, dict[str, int | None]]
    pulse_width_ms: dict[str, float] | None
    simultaneous_skew_samples_max: int | None
    fit: sync_mod.AlignmentFit | None
    mismatches: tuple[EventMismatch, ...]
    limits: VerificationLimits | None
    limit_violations: tuple[str, ...]
    written_utc: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
    )

    @property
    def ok(self) -> bool:
        return self.verdict != "FAIL"

    @property
    def display_verdict(self) -> str:
        if self.verdict == "NO_LIMITS":
            return "no limits set"
        return self.verdict

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": "alhazen.verify-sync-bench/1",
            "written_utc": self.written_utc,
            "verdict": self.display_verdict,
            "ok": self.ok,
            "expected_file": self.expected_file,
            "ni_file": self.ni_file,
            "ni_rate_hz": self.ni_rate_hz,
            "expected_pulse_ms": self.expected_pulse_ms,
            "counts_per_line": self.counts_per_line,
            "pulse_width_ms": self.pulse_width_ms,
            "simultaneous_skew_samples_max": self.simultaneous_skew_samples_max,
            "alignment": self.fit.to_dict() if self.fit is not None else None,
            "mismatches": [m.to_dict() for m in self.mismatches],
            "limits": self.limits.to_dict()
            if self.limits is not None and self.limits.has_any
            else None,
            "limit_violations": list(self.limit_violations),
        }

    def render_markdown(self) -> str:
        lines: list[str] = [
            "# SpikeGLX Sync Bench Verification Report",
            "",
            f"- **Verdict**: {self.display_verdict}",
            f"- **Written (UTC)**: {self.written_utc}",
            f"- **NI file**: {self.ni_file} ({self.ni_rate_hz:.6f} Hz)",
            f"- **Expected pulse width**: {self.expected_pulse_ms:.3f} ms",
            "",
            "## Counts per Line",
            "| Line | Bit | Expected rises | Recorded rises | Expected falls | Recorded falls |",
            "| --- | ---: | ---: | ---: | ---: | ---: |",
        ]
        for lname, c in sorted(self.counts_per_line.items()):
            bit_str = "unrecorded" if c["bit"] is None else str(c["bit"])
            lines.append(
                f"| {lname} | {bit_str} | {c['expected_rises']} | {c['recorded_rises']} | "
                f"{c['expected_falls']} | {c['recorded_falls']} |"
            )
        lines.append("")
        if self.pulse_width_ms is not None:
            lines.extend(
                [
                    "## Observed Pulse Widths",
                    f"- **Min**: {self.pulse_width_ms['min_ms']:.3f} ms",
                    f"- **Median**: {self.pulse_width_ms['median_ms']:.3f} ms",
                    f"- **Max**: {self.pulse_width_ms['max_ms']:.3f} ms",
                    "",
                ]
            )
        if self.simultaneous_skew_samples_max is not None:
            skew_ms = self.simultaneous_skew_samples_max / self.ni_rate_hz * 1000.0
            lines.extend(
                [
                    "## Simultaneous-Bit Skew",
                    (
                        f"- **Max skew**: {self.simultaneous_skew_samples_max} samples "
                        f"({skew_ms:.4f} ms)"
                    ),
                    "",
                ]
            )
        if self.fit is not None:
            lines.extend(
                [
                    "## Host-to-NI Clock Fit",
                    f"- **Residual RMS**: {self.fit.residual_rms_ms:.4f} ms",
                    f"- **Residual max**: {self.fit.residual_max_ms:.4f} ms",
                    f"- **Drift**: {self.fit.drift_ppm:.2f} ppm",
                    "",
                ]
            )
        lines.append("## Limits")
        if self.limits is None or not self.limits.has_any:
            lines.append("No limits set.")
        else:
            for key, val in self.limits.to_dict().items():
                if val is not None:
                    lines.append(f"- `{key}`: {val:g}")
            if self.limit_violations:
                lines.append("")
                lines.append("### Limit Violations")
                for violation in self.limit_violations:
                    lines.append(f"- {violation}")
        lines.append("")
        lines.append("## Mismatches")
        if not self.mismatches:
            lines.append("None.")
        else:
            for m in self.mismatches:
                lines.append(f"- **[{m.kind}]** {m.detail}")
        lines.append("")
        return "\n".join(lines)

    def save(self, out_dir: Path | str) -> tuple[Path, Path]:
        target = Path(out_dir)
        target.mkdir(parents=True, exist_ok=True)
        json_path = target / "report.json"
        md_path = target / "report.md"
        json_path.write_text(json.dumps(self.to_dict(), indent=2) + "\n", encoding="utf-8")
        md_path.write_text(self.render_markdown(), encoding="utf-8")
        return json_path, md_path


def _ni_digital_sync_bit(meta: dict[str, str]) -> int | None:
    try:
        src = spikeglx.sync_source(meta)
    except DataError:
        return None
    return src.bit if src.kind == "digital" else None


def verify_sync_bench(
    expected_path: Path | str,
    spikeglx_run_dir: Path | str,
    *,
    min_width_samples: int = DEFAULT_MIN_WIDTH_SAMPLES,
    simultaneous_tolerance_samples: int = DEFAULT_SIMULTANEOUS_TOLERANCE_SAMPLES,
    limits: VerificationLimits | None = None,
) -> SyncBenchReport:
    """Verify a ``sync_bench_expected.json`` file against a SpikeGLX NI recording."""
    expected = read_sync_bench_expected(expected_path)
    ni_files = spikeglx.find_run_files(spikeglx_run_dir)
    ni_bin, ni_meta_path = ni_files["bin_path"], ni_files["meta_path"]
    ni_meta = spikeglx.parse_meta(ni_meta_path)
    ni_rate_hz = spikeglx.sample_rate_hz(ni_meta)
    scanned = spikeglx.scan_digital_word(ni_bin, ni_meta_path, min_width_samples=min_width_samples)

    mismatches: list[EventMismatch] = []
    mapped_bits = {bit for bit in expected.lines.values() if bit is not None}
    sync_bit = _ni_digital_sync_bit(ni_meta)

    # Check for unexpected edges on unmapped bits (excluding the NI digital sync wave bit).
    for bit, edges in sorted(scanned.items()):
        if bit not in mapped_bits and bit != sync_bit:
            mismatches.append(
                EventMismatch(
                    kind="extra_edge",
                    bit=bit,
                    ni_sample=int(edges.rises[0]),
                    detail=(
                        f"unexpected activity on unmapped NI bit {bit}: "
                        f"{edges.rises.size} rising edge(s), first at sample {int(edges.rises[0])}"
                    ),
                )
            )

    # Track per-line cursor into observed rises and falls.
    rise_cursor: dict[str, int] = dict.fromkeys(expected.lines, 0)
    fall_cursor: dict[str, int] = dict.fromkeys(expected.lines, 0)
    expected_rises: dict[str, int] = dict.fromkeys(expected.lines, 0)
    expected_falls: dict[str, int] = dict.fromkeys(expected.lines, 0)

    observed_pulse_widths_ms: list[float] = []
    skew_samples: list[int] = []
    host_times: list[float] = []
    ni_times: list[float] = []

    for ev in expected.events:
        event_samples: list[int] = []
        for lname in ev.lines:
            line_bit = expected.lines[lname]
            if line_bit is None:
                continue
            line_edges = scanned.get(line_bit)
            rises = line_edges.rises if line_edges is not None else np.empty(0, dtype=np.int64)
            falls = line_edges.falls if line_edges is not None else np.empty(0, dtype=np.int64)
            widths = line_edges.widths if line_edges is not None else np.empty(0, dtype=np.int64)

            if ev.kind in ("pulse", "level_on"):
                expected_rises[lname] += 1
                idx = rise_cursor[lname]
                if idx >= rises.size:
                    mismatches.append(
                        EventMismatch(
                            kind="missing_edge",
                            event=lname,
                            bit=line_bit,
                            host_time_s=ev.t_rise_host_s,
                            detail=(
                                f"bench event #{ev.i} ({ev.kind}) missing rising edge on "
                                f"line {lname!r} (bit {line_bit})"
                            ),
                        )
                    )
                    continue
                rise_cursor[lname] += 1
                sample = int(rises[idx])
                event_samples.append(sample)
                if ev.kind == "pulse":
                    expected_falls[lname] += 1
                    w = int(widths[idx])
                    if w < 0:
                        mismatches.append(
                            EventMismatch(
                                kind="missing_edge",
                                event=lname,
                                bit=line_bit,
                                ni_sample=sample,
                                detail=(
                                    f"bench event #{ev.i} (pulse) on line {lname!r} "
                                    f"(bit {line_bit}) at sample {sample} has no falling edge"
                                ),
                            )
                        )
                    else:
                        fall_cursor[lname] += 1
                        observed_pulse_widths_ms.append(w / ni_rate_hz * 1000.0)
            else:  # level_off
                expected_falls[lname] += 1
                idx = fall_cursor[lname]
                if idx >= falls.size:
                    mismatches.append(
                        EventMismatch(
                            kind="missing_edge",
                            event=lname,
                            bit=line_bit,
                            host_time_s=ev.t_fall_host_s,
                            detail=(
                                f"bench event #{ev.i} (level_off) missing falling edge on "
                                f"line {lname!r} (bit {line_bit})"
                            ),
                        )
                    )
                    continue
                fall_cursor[lname] += 1
                sample = int(falls[idx])
                event_samples.append(sample)

        if len(event_samples) > 1:
            skew = max(event_samples) - min(event_samples)
            skew_samples.append(skew)
            if skew > simultaneous_tolerance_samples:
                mismatches.append(
                    EventMismatch(
                        kind="ambiguous_match",
                        ni_sample=min(event_samples),
                        detail=(
                            f"bench event #{ev.i} ({ev.kind}) simultaneous lines {list(ev.lines)} "
                            f"skewed by {skew} samples (limit {simultaneous_tolerance_samples})"
                        ),
                    )
                )

        if event_samples:
            host_t = ev.t_fall_host_s if ev.kind == "level_off" else ev.t_rise_host_s
            if host_t is not None:
                host_times.append(host_t)
                ni_times.append(float(np.mean(event_samples)) / ni_rate_hz)

    # Check for extra edges on every mapped line.
    counts_per_line: dict[str, dict[str, int | None]] = {}
    for lname, mapped_bit in sorted(expected.lines.items()):
        if mapped_bit is None:
            counts_per_line[lname] = {
                "bit": None,
                "expected_rises": 0,
                "recorded_rises": 0,
                "expected_falls": 0,
                "recorded_falls": 0,
            }
            continue
        mapped_edges = scanned.get(mapped_bit)
        rises = mapped_edges.rises if mapped_edges is not None else np.empty(0, dtype=np.int64)
        falls = mapped_edges.falls if mapped_edges is not None else np.empty(0, dtype=np.int64)
        for extra_idx in range(rise_cursor[lname], int(rises.size)):
            mismatches.append(
                EventMismatch(
                    kind="extra_edge",
                    event=lname,
                    bit=mapped_bit,
                    ni_sample=int(rises[extra_idx]),
                    detail=(
                        f"extra rising edge on line {lname!r} (bit {mapped_bit}) at NI sample "
                        f"{int(rises[extra_idx])}"
                    ),
                )
            )
        for extra_idx in range(fall_cursor[lname], int(falls.size)):
            mismatches.append(
                EventMismatch(
                    kind="extra_edge",
                    event=lname,
                    bit=mapped_bit,
                    ni_sample=int(falls[extra_idx]),
                    detail=(
                        f"extra falling edge on line {lname!r} (bit {mapped_bit}) at NI sample "
                        f"{int(falls[extra_idx])}"
                    ),
                )
            )
        counts_per_line[lname] = {
            "bit": mapped_bit,
            "expected_rises": expected_rises[lname],
            "recorded_rises": int(rises.size),
            "expected_falls": expected_falls[lname],
            "recorded_falls": int(falls.size),
        }

    # Optional host-to-NI clock fit if >= 3 events carried host timestamps.
    fit: sync_mod.AlignmentFit | None = None
    if len(host_times) >= 3 and len(set(host_times)) >= 3:
        h = np.asarray(host_times, dtype=float)
        n = np.asarray(ni_times, dtype=float)
        t0 = float(h[0])
        rel = h - t0
        if rel[-1] > rel[0]:
            design = np.column_stack([np.ones_like(rel), rel])
            (offset, scale), *_ = np.linalg.lstsq(design, n, rcond=None)
            res_ms = (n - (offset + scale * rel)) * 1000.0
            fit = sync_mod.AlignmentFit(
                event="sync_bench",
                offset_s=float(offset),
                scale=float(scale),
                t0_behavior_s=t0,
                n_behavior=len(h),
                n_pulses=len(n),
                n_matched=len(h),
                residual_rms_ms=float(np.sqrt(np.mean(res_ms**2))),
                residual_max_ms=float(np.max(np.abs(res_ms))),
                residuals_ms=res_ms,
            )

    pulse_stats: dict[str, float] | None = None
    if observed_pulse_widths_ms:
        arr = np.asarray(observed_pulse_widths_ms, dtype=float)
        pulse_stats = {
            "min_ms": float(np.min(arr)),
            "median_ms": float(np.median(arr)),
            "max_ms": float(np.max(arr)),
        }

    skew_max = max(skew_samples) if skew_samples else None

    limit_violations: list[str] = []
    if limits is not None and limits.has_any:
        limit_violations = limits.check_metrics(
            residual_rms_ms=fit.residual_rms_ms if fit is not None else None,
            residual_max_ms=fit.residual_max_ms if fit is not None else None,
            drift_ppm=fit.drift_ppm if fit is not None else None,
            unsupported=(
                "max_latency_p95_ms",
                "max_latency_max_ms",
                "max_stream_residual_rms_ms",
                "max_stream_residual_max_ms",
                "max_stream_drift_ppm",
            ),
        )

    if mismatches or limit_violations:
        verdict = "FAIL"
    elif limits is None or not limits.has_any:
        verdict = "NO_LIMITS"
    else:
        verdict = "PASS"

    return SyncBenchReport(
        verdict=verdict,
        expected_file=Path(expected_path).name,
        ni_file=ni_bin.name,
        ni_rate_hz=ni_rate_hz,
        expected_pulse_ms=expected.pulse_ms,
        counts_per_line=counts_per_line,
        pulse_width_ms=pulse_stats,
        simultaneous_skew_samples_max=skew_max,
        fit=fit,
        mismatches=tuple(mismatches),
        limits=limits,
        limit_violations=tuple(limit_violations),
    )
