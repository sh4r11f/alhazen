"""Reading a rig test's run back: what was commanded next to what was observed.

One analyser per test, each taking the run directory (and a SpikeGLX run when
there is one) and returning :class:`~alhazen.rigtests.report.Check` objects.
Everything is read from the files the session wrote (events, frames, trials,
journal, session.json, recording pointer), the same files an experiment's
analysis reads; the recording is read with alhazen's own verification
(analysis.verify_recording, analysis.report). Nothing here opens a device.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import yaml

from alhazen.rigtests.report import (
    BLOCKED,
    ERROR,
    FAILED,
    MEASURED,
    PASSED,
    UNAVAILABLE,
    Check,
)
from alhazen.rigtests.tasks import FLASH, LINE_TEST

log = logging.getLogger(__name__)

# Pass rules. Written here, once, so a report can be read against them.
REFRESH_TOLERANCE_HZ = 0.1
DIODE_MAD_LIMIT_MS = 1.0
REWARD_TIMING_TOLERANCE_MS = 2.0
TRACKER_CORRECT_FRACTION = 0.8
SETTLE_S = 1.0  # frames in the first second of the timing trial are not judged


# ------------------------------------------------------------------ reading


class Run:
    """A run directory, read once."""

    def __init__(self, run_dir: Path | str) -> None:
        self.dir = Path(run_dir)
        self.events = _table(self.dir, "_events.csv")
        self.frames = _table(self.dir, "_frames.csv")
        self.trials = _table(self.dir, "_trials.csv")
        self.session = _json(self.dir / "session.json")
        self.pointer = _yaml(self.dir / "recording_pointer.yaml")
        self.rig = _yaml(self.dir / "rig.yaml")

    def payloads(self, name: str) -> list[tuple[int, float, dict[str, Any]]]:
        if self.events.empty:
            return []
        rows = self.events[self.events["event"] == name]
        out = []
        for _, row in rows.iterrows():
            try:
                payload = json.loads(row.get("payload_json") or "{}")
            except (TypeError, ValueError):
                payload = {}
            out.append((int(row["trial_index"]), float(row["t"]), payload))
        return out

    def times(self, name: str) -> list[float]:
        return [t for _, t, _ in self.payloads(name)]

    def role(self, device: str) -> str | None:
        return ((self.session.get("devices") or {}).get(device) or {}).get("role")

    def is_real(self, device: str) -> bool:
        return self.role(device) not in (None, "absent", "stand-in")

    def refresh_hz(self) -> float | None:
        monitor = self.rig.get("monitor") or {}
        value = monitor.get("refresh_rate_hz")
        return float(value) if value else None

    def gaze(self) -> pd.DataFrame:
        """The journal's gaze records, when the session kept gaze traces."""
        rows: list[list[Any]] = []
        journals = sorted(self.dir.glob("*_journal.jsonl"))
        for path in journals:
            with path.open(encoding="utf-8") as fh:
                for line in fh:
                    if '"type":"gaze"' not in line:
                        continue
                    try:
                        rows.extend(json.loads(line).get("records") or [])
                    except ValueError:
                        continue
        if not rows:
            return pd.DataFrame()
        cols = ["trial_index", "frame", "t_flip", "t_sample", "valid"]
        return pd.DataFrame([r[:5] for r in rows], columns=cols)


def _table(run_dir: Path, suffix: str) -> pd.DataFrame:
    found = sorted(run_dir.glob(f"*{suffix}"))
    return pd.read_csv(found[0]) if found else pd.DataFrame()


def _json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _yaml(path: Path) -> dict[str, Any]:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}


def _ms(x: float) -> float:
    return round(1000.0 * float(x), 3)


def _stand_in(run: Run, device: str) -> str:
    role = run.role(device)
    return (
        "not configured on this rig" if role in (None, "absent") else "a stand-in, not the device"
    )


# ------------------------------------------------------------------ shared


def session_check(run: Run) -> Check:
    status = run.session.get("status")
    trials = 0 if run.trials.empty else len(run.trials)
    devices = {
        name: (info or {}).get("role") for name, info in (run.session.get("devices") or {}).items()
    }
    real = sorted(
        name for name, role in devices.items() if role not in (None, "absent", "stand-in")
    )
    stand_ins = sorted(name for name, role in devices.items() if role == "stand-in")
    state = PASSED if status == "complete" and trials else FAILED
    return Check(
        "session",
        "Session",
        state,
        f"{status or 'no status'}, {trials} trial rows; real devices: {', '.join(real) or 'none'}"
        f"; stand-ins: {', '.join(stand_ins) or 'none'}",
        {"status": status, "trials": trials, "devices": devices},
        "a stand-in device was not tested; only the real ones were",
    )


def find_recording(run: Run, given: Path | str | None) -> Path | None:
    """The SpikeGLX run to read: the one given, else the one the run's pointer
    names when it is a folder that exists."""
    if given:
        return Path(given)
    if run.pointer.get("system") != "spikeglx":
        return None
    expected = Path(str(run.pointer.get("expected") or ""))
    return expected if expected.is_dir() else None


def verify(run: Run, recording: Path, sync_bits: dict[str, int] | None) -> Any:
    from alhazen.analysis.verify_recording import verify_recording

    return verify_recording(run.dir, recording, sync_bits=sync_bits or None)


def recording_checks(
    run: Run,
    recording: Path | None,
    sync_bits: dict[str, int] | None,
    only: list[str] | None = None,
) -> tuple[list[Check], Any]:
    """Every mapped event in the run against the recording's NI word."""
    if recording is None:
        why = (
            "no recording: give --recording <SpikeGLX run folder>"
            if run.is_real("recording") or run.pointer.get("system") == "spikeglx"
            else "no recorder on this run (" + _stand_in(run, "recording") + ")"
        )
        return [
            Check(
                "recording.events",
                "Events in the recording",
                UNAVAILABLE,
                why,
                cannot_claim="that any pulse reached the recorder",
            )
        ], None
    try:
        rep = verify(run, recording, sync_bits)
    except Exception as e:  # noqa: BLE001 - a report records the error
        return [Check("recording.events", "Events in the recording", ERROR, str(e))], None
    counts = rep.counts_per_event or {}
    if only:
        counts = {k: v for k, v in counts.items() if k in only}
    lines = []
    for name, c in sorted(counts.items()):
        extra = f", {c['extra']} extra" if c.get("extra") else ""
        missing = f", {c['missing']} missing" if c.get("missing") else ""
        lines.append(
            f"{name} (bit {c.get('bit')}) {c.get('matched', '?')}/{c.get('logged', '?')}"
            f"{missing}{extra}"
        )
    state = PASSED if rep.ok and not rep.mismatches else FAILED
    detail = "; ".join(f"{m.kind}: {m.detail}" for m in rep.mismatches[:5])
    checks = [
        Check(
            "recording.events",
            "Events in the recording",
            state,
            f"verdict {rep.verdict}; "
            + (", ".join(lines) or "no mapped events")
            + (f". {detail}" if detail else ""),
            {
                "verdict": rep.verdict,
                "counts": counts,
                "ni_rate_hz": rep.ni_rate_hz,
                "stream_rates_hz": rep.stream_rates_hz,
                "identity": rep.identity_status,
            },
            "what the line does between pulses, and anything on an unmapped bit",
        )
    ]
    if rep.latency is not None:
        lat = rep.latency
        checks.append(
            Check(
                "recording.latency",
                "Event to recorded edge",
                MEASURED,
                f"median {lat.median_ms:.3f} ms, max {lat.max_ms:.3f} ms over "
                f"{lat.n_events} events (worst: {lat.worst_event}, trial {lat.worst_trial})",
                _asdict(lat),
            )
        )
    return checks, rep


def _asdict(obj: Any) -> dict[str, Any]:
    if hasattr(obj, "to_dict"):
        return obj.to_dict()
    if hasattr(obj, "__dataclass_fields__"):
        from dataclasses import asdict

        return asdict(obj)
    return {"value": str(obj)}


# ------------------------------------------------------------------ RT1


def frame_checks(run: Run) -> list[Check]:
    if run.frames.empty:
        return [Check("display.refresh", "Refresh rate", ERROR, "the run has no frame log")]
    if not run.is_real("display"):
        return [
            Check(
                "display.refresh",
                "Refresh rate",
                UNAVAILABLE,
                "the display was " + _stand_in(run, "display"),
                cannot_claim="anything about the monitor",
            )
        ]
    timing = (
        run.trials[run.trials.get("rt_kind", pd.Series(dtype=str)) == "timing"]
        if "rt_kind" in run.trials
        else run.trials.head(1)
    )
    trial = (
        int(timing["trial_index"].iloc[0])
        if not timing.empty
        else int(run.frames["trial_index"].iloc[0])
    )
    fr = run.frames[run.frames["trial_index"] == trial]
    t0 = float(fr["t"].iloc[0])
    judged = fr[fr["t"] - t0 >= SETTLE_S]
    intervals = judged["interval_s"].to_numpy(dtype=float)
    expected = run.refresh_hz()
    checks = []
    if len(intervals) == 0:
        checks.append(
            Check(
                "display.refresh",
                "Refresh rate",
                BLOCKED,
                "the timing trial was shorter than the settle time",
            )
        )
        return checks
    rate = 1.0 / float(np.median(intervals))
    ok = expected is not None and abs(rate - expected) <= REFRESH_TOLERANCE_HZ
    checks.append(
        Check(
            "display.refresh",
            "Refresh rate",
            PASSED if ok else FAILED,
            f"{rate:.3f} Hz measured, {expected} Hz in the rig file "
            f"(limit ±{REFRESH_TOLERANCE_HZ})",
            {
                "measured_hz": round(rate, 4),
                "rig_hz": expected,
                "interval_ms": {
                    "median": _ms(np.median(intervals)),
                    "min": _ms(intervals.min()),
                    "max": _ms(intervals.max()),
                    "sd": _ms(intervals.std()),
                },
            },
            "when photons changed: that is the photodiode's check",
        )
    )
    dropped = int(judged["dropped"].astype(bool).sum()) if "dropped" in judged else 0
    all_dropped = int(run.frames["dropped"].astype(bool).sum()) if "dropped" in run.frames else 0
    checks.append(
        Check(
            "display.dropped",
            "Dropped frames",
            PASSED if dropped == 0 else FAILED,
            f"{dropped} in the timing trial after its first second; {all_dropped} in the whole run",
            {"timing_trial": dropped, "run": all_dropped, "frames": int(len(run.frames))},
            "a frame the driver repeated without telling the flip",
        )
    )
    return checks


def find_diode_channel(
    recording: Path, codes: list[int], gap_s: float = 0.35, threshold: float | None = None
) -> dict[str, Any]:
    """Which NI analog input carried RT1's coded flashes.

    Each analog channel's rising edges are grouped into bursts (edges closer
    than ``gap_s``); the channel whose burst sizes, in order, contain the
    run's code sequence is the diode's. A channel that is noise gives
    hundreds of edges and no such sequence, so it cannot be chosen by
    accident.
    """
    from alhazen.analysis.io import spikeglx
    from alhazen.analysis.photodiode import find_edges

    files = spikeglx.find_run_files(recording)
    meta = spikeglx.parse_meta(files["meta_path"])
    layout = spikeglx.stream_layout(meta, files["meta_path"])
    analog = (
        [c for name in ("MN", "MA", "XA") for c in getattr(layout, "ranges", {}).get(name, [])]
        if hasattr(layout, "ranges")
        else []
    )
    if not analog:
        analog = list(
            range(int(meta.get("nSavedChans", 0)) - (1 if spikeglx.has_digital_word(meta) else 0))
        )
    rows = []
    for ch in analog:
        try:
            trace, rate = spikeglx.analog_channel(files["bin_path"], files["meta_path"], channel=ch)
            edges = np.asarray(find_edges(trace, rate), dtype=float)
        except Exception as e:  # noqa: BLE001
            rows.append({"channel": ch, "error": str(e)})
            continue
        bursts: list[int] = []
        if len(edges):
            count = 1
            for a, b in zip(edges[:-1], edges[1:], strict=True):
                if b - a < gap_s:
                    count += 1
                else:
                    bursts.append(count)
                    count = 1
            bursts.append(count)
        rows.append(
            {
                "channel": ch,
                "edges": int(len(edges)),
                "bursts": bursts[:40],
                "matches": _contains(bursts, codes),
            }
        )
    found = [r for r in rows if r.get("matches")]
    return {
        "channel": found[0]["channel"] if len(found) == 1 else None,
        "candidates": [r["channel"] for r in found],
        "channels": rows,
    }


def _contains(seq: list[int], sub: list[int]) -> bool:
    if not sub or len(sub) > len(seq):
        return False
    return any(seq[i : i + len(sub)] == sub for i in range(len(seq) - len(sub) + 1))


def analyze_display(
    run: Run, recording: Path | None, diode_channel: int | None, sync_bits: dict[str, int] | None
) -> list[Check]:
    checks = [session_check(run), *frame_checks(run)]
    flash = (
        str(run.trials["rt_flash"].iloc[0])
        if "rt_flash" in run.trials and not run.trials.empty
        else FLASH
    )
    planned = len(run.times(flash))
    codes = (
        []
        if run.trials.empty or "rt_code" not in run.trials
        else [int(c) for c in run.trials["rt_code"] if int(c) > 0]
    )
    armed = (run.rig.get("display") or {}).get("photodiode") or {}
    if flash not in (armed.get("events") or []):
        checks.append(
            Check(
                "display.photodiode",
                "Photodiode patch",
                UNAVAILABLE,
                "the rig has no display.photodiode block, so no patch was drawn; add "
                "one with the corner the sensor is on",
            )
        )
        return checks
    checks.append(
        Check(
            "display.photodiode",
            "Photodiode patch",
            MEASURED,
            f"{planned} flashes ({flash}) in the {armed.get('corner')} corner "
            f"({armed.get('size_px')} px); codes {codes[:6]}...",
            {"flashes": planned, "codes": codes, "corner": armed.get("corner")},
        )
    )
    if recording is None:
        checks.append(
            Check(
                "display.diode_input",
                "Diode's input",
                UNAVAILABLE,
                "no recording: give --recording to find which input the diode is on",
            )
        )
        return checks
    try:
        found = find_diode_channel(recording, codes[: min(len(codes), 6)])
    except Exception as e:  # noqa: BLE001
        checks.append(Check("display.diode_input", "Diode's input", ERROR, str(e)))
        found = {"channel": None, "candidates": []}
    else:
        ch = found["channel"]
        if ch is None:
            state = FAILED
            summary = (
                f"no single analog input followed the flash codes "
                f"(candidates {found['candidates']}): check the sensor's corner and cable"
            )
        else:
            state = PASSED if diode_channel in (None, ch) else FAILED
            summary = f"analog channel {ch} follows the flash codes"
            if diode_channel is not None and diode_channel != ch:
                summary += f", not channel {diode_channel} as given"
        checks.append(
            Check(
                "display.diode_input",
                "Diode's input",
                state,
                summary,
                found,
                "the sensor's position on the patch",
            )
        )
    channel = diode_channel if diode_channel is not None else found.get("channel")
    if channel is None:
        checks.append(
            Check("display.photon", "Flip to photodiode", BLOCKED, "the diode's input is not known")
        )
        return checks
    try:
        from alhazen.analysis.report import build_report

        rep = build_report(
            run.dir, recording, analog_channel=int(channel), sync_bits=sync_bits or None
        )
    except Exception as e:  # noqa: BLE001
        checks.append(Check("display.photon", "Flip to photodiode", ERROR, str(e)))
        return checks
    if rep.photodiode is None:
        checks.append(
            Check(
                "display.photon",
                "Flip to photodiode",
                BLOCKED,
                "; ".join(rep.problems) or "no alignment to the recording",
            )
        )
        return checks
    d = rep.photodiode.to_dict()
    mad = d.get("mad_ms") or d.get("latency_mad_ms")
    state = MEASURED if mad is None else (PASSED if float(mad) <= DIODE_MAD_LIMIT_MS else FAILED)
    checks.append(
        Check(
            "display.photon",
            "Flip to photodiode",
            state,
            f"median {d.get('median_ms', d.get('latency_median_ms'))} ms, MAD {mad} ms "
            f"(limit {DIODE_MAD_LIMIT_MS} ms)",
            d,
            "the panel's response at other luminances or screen positions",
        )
    )
    return checks


# ------------------------------------------------------------------ RT2


def analyze_tracker(run: Run) -> list[Check]:
    checks = [session_check(run)]
    if run.trials.empty:
        return checks
    outcomes = run.trials["outcome"].value_counts().to_dict()
    n = int(len(run.trials))
    correct = int(outcomes.get("CORRECT", 0))
    frac = correct / n if n else 0.0
    gaze_source = (run.session.get("simulated") or {}).get("gaze")
    who = f"the {gaze_source}" if gaze_source else "the tracker"
    checks.append(
        Check(
            "tracker.trials",
            "Fixate, saccade, land",
            PASSED if frac >= TRACKER_CORRECT_FRACTION else FAILED,
            f"{correct}/{n} attempts CORRECT ({frac:.0%}, "
            f"limit {TRACKER_CORRECT_FRACTION:.0%}) with gaze from {who}; {outcomes}",
            {"outcomes": outcomes, "attempts": n, "gaze": gaze_source or "tracker"},
            "accuracy in degrees: that is tracker.accuracy in --mode measure",
        )
    )
    onsets = {tr: t for tr, t, _ in run.payloads("STIM_ON")}
    lat = [1000.0 * (t - onsets[tr]) for tr, t, _ in run.payloads("SACCADE_ONSET") if tr in onsets]
    if lat:
        a = np.asarray(lat)
        checks.append(
            Check(
                "tracker.latency",
                "Target on to gaze leaving fixation",
                MEASURED,
                f"median {np.median(a):.1f} ms, range {a.min():.1f} to {a.max():.1f} ms "
                f"over {len(a)} trials",
                {
                    "median_ms": round(float(np.median(a)), 2),
                    "min_ms": round(float(a.min()), 2),
                    "max_ms": round(float(a.max()), 2),
                    "n": len(a),
                },
                "the eye's own latency without the tracker's: they are summed here",
            )
        )
    g = run.gaze()
    if g.empty:
        checks.append(
            Check(
                "tracker.samples",
                "Gaze samples",
                UNAVAILABLE,
                "the run kept no gaze trace (rig live_monitor.gaze_traces off)",
            )
        )
    elif not run.is_real("eyetracker"):
        checks.append(
            Check(
                "tracker.samples",
                "Gaze samples",
                UNAVAILABLE,
                "gaze came from " + (gaze_source or "a stand-in") + ", not the tracker",
            )
        )
    else:
        ts = g["t_sample"].dropna().to_numpy(dtype=float)
        fresh = np.diff(np.unique(ts)) if len(ts) > 1 else np.array([])
        valid = float(g["valid"].astype(bool).mean())
        checks.append(
            Check(
                "tracker.samples",
                "Gaze samples",
                MEASURED,
                f"{valid:.1%} valid; newest-sample age per frame median "
                f"{_ms(np.median(g['t_flip'] - g['t_sample']))} ms; "
                f"longest gap between new samples {_ms(fresh.max()) if len(fresh) else 'n/a'} ms",
                {
                    "valid_fraction": round(valid, 4),
                    "max_gap_ms": _ms(fresh.max()) if len(fresh) else None,
                },
                "the tracker's native rate: frames poll the newest sample only",
            )
        )
    tracker_info = run.session.get("eyetracker") or {}
    sent = tracker_info.get("messages") or tracker_info.get("messages_sent")
    events = 0 if run.events.empty else int(len(run.events))
    checks.append(
        Check(
            "tracker.messages",
            "Tracker messages",
            MEASURED if sent is not None else UNAVAILABLE,
            f"{sent} messages sent for {events} events"
            if sent is not None
            else "session.json does not count them; read the EDF or TRACKPixx file",
            {"sent": sent, "events": events},
            "that the tracker's file holds them: open it to check",
        )
    )
    return checks


# ------------------------------------------------------------------ RT3


def analyze_reward(
    run: Run,
    recording: Path | None = None,
    sync_bits: dict[str, int] | None = None,
    pay_outcome: str = "PAID",
) -> list[Check]:
    checks = [session_check(run)]
    if run.trials.empty:
        return checks
    paid = run.trials[run.trials["outcome"] == pay_outcome]
    rewards = run.payloads("REWARD")
    by_trial: dict[int, list[dict[str, Any]]] = {}
    for tr, _, p in rewards:
        if not p.get("manual"):
            by_trial.setdefault(tr, []).append(p)
    wrong = []
    trains = set()
    for _, row in run.trials.iterrows():
        tr = int(row["trial_index"])
        got = by_trial.get(tr, [])
        should = row["outcome"] == pay_outcome
        if should and len(got) != 1:
            wrong.append(f"trial {tr} paid {len(got)} times")
        if not should and got:
            wrong.append(f"trial {tr} ({row['outcome']}) was paid")
        for p in got:
            trains.add(json.dumps(p.get("pulses"), sort_keys=True))
    checks.append(
        Check(
            "reward.requests",
            "Paid and unpaid trials",
            PASSED if not wrong else FAILED,
            f"{len(paid)} {pay_outcome} trials, {sum(map(len, by_trial.values()))} rewards; "
            + ("; ".join(wrong[:5]) if wrong else "every one where it should be"),
            {
                "paid_trials": int(len(paid)),
                "rewards": sum(map(len, by_trial.values())),
                "trains": [json.loads(t) for t in sorted(trains)],
                "problems": wrong,
            },
            "that fluid moved: that needs the beaker (reward.volume)",
        )
    )
    bad = {
        name: len(run.payloads(name))
        for name in ("REWARD_FAILED", "REWARD_CANCELLED", "REWARD_FAULT_LATCHED")
    }
    checks.append(
        Check(
            "reward.faults",
            "Failed or cancelled rewards",
            PASSED if not any(bad.values()) else FAILED,
            ", ".join(f"{k} {v}" for k, v in bad.items()),
            bad,
        )
    )
    played = []
    for _, _, p in rewards:
        timing = p.get("timing") or {}
        start, end = timing.get("hardware_start"), timing.get("hardware_end")
        pulses = p.get("pulses") or {}
        if start is None or end is None or not pulses:
            continue
        n, w, gap = (
            pulses.get("n_pulses", 0),
            pulses.get("pulse_ms", 0),
            pulses.get("inter_pulse_ms", 0),
        )
        commanded = n * w + max(0, n - 1) * gap
        played.append((commanded, 1000.0 * (float(end) - float(start))))
    if not run.is_real("reward"):
        checks.append(
            Check(
                "reward.timing",
                "Commanded against played",
                UNAVAILABLE,
                "the reward was " + _stand_in(run, "reward"),
            )
        )
    elif not played:
        checks.append(
            Check(
                "reward.timing",
                "Commanded against played",
                UNAVAILABLE,
                "this reward backend reports no hardware start and end",
            )
        )
    else:
        err = [abs(b - a) for a, b in played]
        checks.append(
            Check(
                "reward.timing",
                "Commanded against played",
                PASSED if max(err) <= REWARD_TIMING_TOLERANCE_MS else FAILED,
                f"{len(played)} trains; worst difference {max(err):.2f} ms "
                f"(limit {REWARD_TIMING_TOLERANCE_MS} ms)",
                {"trains": [{"commanded_ms": a, "played_ms": round(b, 3)} for a, b in played]},
                "the pump's or valve's own response, and volume",
            )
        )
    delivered = (run.session.get("reward") or {}).get("delivered") or {}
    if delivered:
        n_req = sum(len(v) for v in by_trial.values())
        ok = int(delivered.get("deliveries", -1)) == n_req and not delivered.get("failed")
        checks.append(
            Check(
                "reward.totals",
                "Session totals",
                PASSED if ok else FAILED,
                f"{delivered.get('deliveries')} deliveries, {delivered.get('pulses')} pulses, "
                f"{delivered.get('open_ms')} ms open; {n_req} rewards in the events",
                {k: delivered.get(k) for k in ("deliveries", "pulses", "open_ms", "failed")},
            )
        )
    if recording is not None or run.pointer.get("system") == "spikeglx":
        rc, _ = recording_checks(run, recording, sync_bits, only=["REWARD"])
        checks.extend(rc)
    return checks


# ------------------------------------------------------------------ RT4 / RT5


def analyze_events(
    run: Run, recording: Path | None, sync_bits: dict[str, int] | None
) -> list[Check]:
    checks = [session_check(run)]
    lines = ((run.rig.get("devices") or {}).get("sync") or {}).get("event_lines") or {}
    n = 0 if run.trials.empty else len(run.trials)
    from alhazen.core.events import RESERVED_EVENTS

    sent = {}
    elsewhere = []
    for name in list(lines) or [LINE_TEST]:
        if name in RESERVED_EVENTS and name not in ("TRIAL_START", "TRIAL_END"):
            elsewhere.append(name)  # REWARD and the like: RT3 and RT6 send them
            continue
        sent[name] = len(run.times(name))
    short = {k: v for k, v in sent.items() if v < n}
    if not lines:
        checks.append(
            Check(
                "events.lines",
                "Lines",
                UNAVAILABLE,
                "the rig maps no events to sync lines (devices.sync.event_lines)",
            )
        )
    else:
        state = PASSED if not short else FAILED
        if not run.is_real("sync"):
            state = UNAVAILABLE
        checks.append(
            Check(
                "events.sent",
                "Events sent per line",
                state,
                ", ".join(f"{k} on {lines.get(k)}: {v}" for k, v in sent.items())
                + f" over {n} trials"
                + ("" if run.is_real("sync") else " (sync is " + _stand_in(run, "sync") + ")")
                + (
                    f"; not sent here: {', '.join(elsewhere)} (RT3 and RT6 send them)"
                    if elsewhere
                    else ""
                ),
                {"sent": sent, "lines": lines, "trials": n, "not_sent_here": elsewhere},
                "that a pulse left the connector: only a recording shows it",
            )
        )
    rc, _ = recording_checks(run, recording, sync_bits)
    checks.extend(rc)
    return checks


def analyze_recording(
    run: Run, recording: Path | None, sync_bits: dict[str, int] | None
) -> list[Check]:
    checks = [session_check(run)]
    system = run.pointer.get("system")
    checks.append(
        Check(
            "recording.pointer",
            "Recorder",
            MEASURED if system and system != "simulated" else UNAVAILABLE,
            f"{system or 'no pointer'}: {run.pointer.get('expected', '')}",
            dict(run.pointer),
        )
    )
    rc, rep = recording_checks(run, recording, sync_bits)
    checks.extend(rc)
    if rep is not None and rep.stream_rates_hz:
        checks.append(
            Check(
                "recording.streams",
                "Stream rates",
                MEASURED,
                ", ".join(f"{k} {v:.3f} Hz" for k, v in rep.stream_rates_hz.items()),
                {"rates_hz": rep.stream_rates_hz},
            )
        )
    return checks


# ------------------------------------------------------------------ RT6


def analyze_rehearsal(
    run: Run, recording: Path | None, diode_channel: int | None, sync_bits: dict[str, int] | None
) -> list[Check]:
    checks = analyze_tracker(run)
    checks += [
        c for c in analyze_reward(run, None, None, pay_outcome="CORRECT") if c.key != "session"
    ]
    rc, rep = recording_checks(run, recording, sync_bits)
    checks.extend(rc)
    photon = None
    if recording is not None and diode_channel is not None:
        try:
            from alhazen.analysis.report import build_report

            photon = build_report(
                run.dir, recording, analog_channel=int(diode_channel), sync_bits=sync_bits or None
            ).photodiode
        except Exception as e:  # noqa: BLE001
            checks.append(Check("display.photon", "Target on screen", ERROR, str(e)))
    # The per-trial table: the three questions, answered for every trial.
    rewards = {tr: p for tr, _, p in run.payloads("REWARD") if not p.get("manual")}
    stim = {tr: t for tr, t, _ in run.payloads("STIM_ON")}
    samples: dict[int, dict[str, int]] = {}
    for ev in getattr(rep, "recovered", ()) or ():
        if ev.trial is not None and ev.ni_rise_sample is not None:
            row = samples.setdefault(int(ev.trial), {})
            row[ev.event] = int(ev.ni_rise_sample)
            for stream, s in (ev.imec_rise_samples or {}).items():
                row[f"{ev.event}@{stream}"] = int(s)
    table = []
    for _, row in run.trials.iterrows():
        tr = int(row["trial_index"])
        p = rewards.get(tr)
        timing = (p or {}).get("timing") or {}
        table.append(
            {
                "trial": tr,
                "outcome": row["outcome"],
                "reward_requested": (p or {}).get("pulses"),
                "reward_played_ms": (
                    round(1000.0 * (timing["hardware_end"] - timing["hardware_start"]), 3)
                    if timing.get("hardware_end") is not None
                    and timing.get("hardware_start") is not None
                    else None
                ),
                "stim_on_t": stim.get(tr),
                "recorded_samples": samples.get(tr),
            }
        )
    answered = sum(1 for r in table if r["recorded_samples"])
    checks.append(
        Check(
            "rehearsal.trials",
            "Per trial: reward, stimulus, samples",
            MEASURED,
            f"{len(table)} trials; recording samples for {answered}"
            + ("" if recording else " (no recording given)")
            + ("" if photon is None else "; diode latency measured"),
            {"trials": table, "photodiode": None if photon is None else photon.to_dict()},
            "fluid volume, and photon times unless the diode's input is given",
        )
    )
    return checks


ANALYSERS: dict[str, Callable[..., list[Check]]] = {
    "rt1": lambda run, rec, ch, bits: analyze_display(run, rec, ch, bits),
    "rt2": lambda run, rec, ch, bits: analyze_tracker(run),
    "rt3": lambda run, rec, ch, bits: analyze_reward(run, rec, bits),
    "rt4": lambda run, rec, ch, bits: analyze_events(run, rec, bits),
    "rt5": lambda run, rec, ch, bits: analyze_recording(run, rec, bits),
    "rt6": lambda run, rec, ch, bits: analyze_rehearsal(run, rec, ch, bits),
}


def analyze(
    test: str,
    run_dir: Path | str,
    recording: Path | str | None = None,
    diode_channel: int | None = None,
    sync_bits: dict[str, int] | None = None,
) -> list[Check]:
    run = Run(run_dir)
    rec = find_recording(run, recording)
    try:
        return ANALYSERS[test](run, rec, diode_channel, sync_bits)
    except Exception as e:  # noqa: BLE001 - the report says what raised
        log.exception("rig test %s analysis raised", test)
        return [Check("analysis", "Analysis", ERROR, f"{type(e).__name__}: {e}")]
