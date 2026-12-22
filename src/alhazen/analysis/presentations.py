"""Which item was each pulse: presentations recovered from a recording.

An NI-DAQ event line carries one event *name*, so every ``STIM_ON`` of a
session is the same pulse in the recording. A trial that shows several items
is told apart here by **order**: the session's ``<base>_presentations.csv``
lists every presentation that reached the screen, in the order of its flips,
and the recorded onset and offset edges of each trial are assigned to those
rows one to one. The result is a table of recording sample indices per
presentation.

It fails closed, per trial. Trials are anchored by the trial marker (the
recorded ``TRIAL_START`` edge, or the session clock's time of it mapped
through the host-to-recording fit when that line is not recorded), so a
fault in one trial cannot shift the rows of another. Within a trial, each
of these withholds every row of that trial:

- the number of recorded onsets differs from the table's rows (a missing,
  extra or merged pulse);
- the number of recorded offsets differs from the rows with an offset;
- the first onset does not sit where the session clock puts it after the
  trial's anchor, within ``anchor_tolerance_ms``;
- an inter-onset interval, or an onset-to-offset duration, disagrees with
  the session clock by more than ``tolerance_ms``;
- a strobed code word (``sync.code_word``), when the recording holds one,
  decodes to another code than the table's;
- the trial marker itself is not in the recording although its line is.

Nothing is interpolated and no row is emitted "probably right".
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from alhazen._recording_defaults import (
    DEFAULT_ANCHOR_TOLERANCE_MS,
    DEFAULT_PHOTODIODE_MAX_ABS_MS,
    DEFAULT_TOLERANCE_MS,
)
from alhazen.analysis import photodiode as photodiode_mod
from alhazen.analysis import streams as streams_mod
from alhazen.analysis import sync as sync_mod
from alhazen.analysis.io import spikeglx
from alhazen.analysis.io.session import RunData
from alhazen.errors import DataError

# Inter-onset intervals and durations: recorded against session clock. Both
# edges of an interval are written by the same output path after their flips,
# so what is left is that path's jitter; a frame at 120 Hz is 8.3 ms, and an
# edge assigned to the wrong flip is off by at least that: DEFAULT_TOLERANCE_MS.
# The first onset of a trial against the trial's anchor. Looser: the trial
# marker is not written on a flip, so the two marks do not share a latency:
# DEFAULT_ANCHOR_TOLERANCE_MS. (The values are in alhazen._recording_defaults.)
DEFAULT_SIMULTANEOUS_SAMPLES = 2

SAMPLES_SUFFIX = "_presentation_samples.csv"
TABLE_SUFFIX = "_presentations.csv"

# The shared contract's columns this module reads; the rest ride along.
REQUIRED_COLUMNS = (
    "trial_index",
    "attempt",
    "presentation",
    "item",
    "code",
    "onset_s",
    "offset_s",
)
_CARRIED = ("trial_index", "attempt", "presentation", "item", "code", "role", "onset_s", "offset_s")

# ``rule`` on a fault.
RULE_NO_WINDOW = "no_trial_window"
RULE_NO_MARKER = "no_trial_marker"
RULE_ONSET_COUNT = "onset_count"
RULE_OFFSET_COUNT = "offset_count"
RULE_ANCHOR = "anchor_interval"
RULE_INTERVAL = "inter_onset_interval"
RULE_DURATION = "duration"
RULE_WORD = "code_word"
RULE_TABLE = "table"
RULE_UNLISTED = "unlisted_edges"

# How a trial's window was placed.
ANCHOR_MARKER = "trial_marker"
ANCHOR_FIT = "clock_fit"


@dataclass(frozen=True)
class PresentationOptions:
    """What ``verify-recording --presentations`` was asked.

    ``table`` is the presentations file; None reads the run folder's own
    ``<base>_presentations.csv``. ``photodiode_channel`` is the NI analog
    channel the photodiode is recorded on; None reports no photodiode.
    """

    table: Path | None = None
    onset_event: str = "STIM_ON"
    offset_event: str = "STIM_OFF"
    trial_event: str = "TRIAL_START"
    tolerance_ms: float = DEFAULT_TOLERANCE_MS
    anchor_tolerance_ms: float = DEFAULT_ANCHOR_TOLERANCE_MS
    photodiode_channel: int | None = None
    photodiode_max_abs_ms: float = DEFAULT_PHOTODIODE_MAX_ABS_MS
    simultaneous_samples: int = DEFAULT_SIMULTANEOUS_SAMPLES

    def __post_init__(self) -> None:
        for name in ("tolerance_ms", "anchor_tolerance_ms", "photodiode_max_abs_ms"):
            value = getattr(self, name)
            if not math.isfinite(value) or value <= 0:
                raise DataError(f"{name} must be a positive number of milliseconds, got {value!r}")
        if self.simultaneous_samples < 0:
            raise DataError("simultaneous_samples must be 0 or more")

    def to_dict(self) -> dict[str, Any]:
        return {
            "table": str(self.table) if self.table is not None else None,
            "onset_event": self.onset_event,
            "offset_event": self.offset_event,
            "trial_event": self.trial_event,
            "tolerance_ms": self.tolerance_ms,
            "anchor_tolerance_ms": self.anchor_tolerance_ms,
            "photodiode_channel": self.photodiode_channel,
            "photodiode_max_abs_ms": self.photodiode_max_abs_ms,
            "simultaneous_samples": self.simultaneous_samples,
        }


@dataclass(frozen=True)
class PresentationFault:
    rule: str
    detail: str

    def to_dict(self) -> dict[str, str]:
        return {"rule": self.rule, "detail": self.detail}


@dataclass(frozen=True)
class TrialReconciliation:
    """One trial: what the table lists, what the recording holds, and
    whether the two reconcile. No row of a trial with a fault is emitted."""

    trial_index: int | None
    attempt: int | None
    n_table: int
    n_onsets: int
    n_offsets: int | None
    anchor: str
    faults: tuple[PresentationFault, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.faults

    def to_dict(self) -> dict[str, Any]:
        return {
            "trial_index": self.trial_index,
            "attempt": self.attempt,
            "n_table": self.n_table,
            "n_onsets": self.n_onsets,
            "n_offsets": self.n_offsets,
            "anchor": self.anchor,
            "ok": self.ok,
            "faults": [fault.to_dict() for fault in self.faults],
        }


@dataclass(frozen=True)
class PresentationRecovery:
    """The per-presentation sample table and the per-trial account of it."""

    options: PresentationOptions
    table_path: str
    onset_bit: int
    onset_source: str
    offset_source: str | None
    trial_bit: int | None
    streams: tuple[str, ...]
    rows: tuple[dict[str, Any], ...]
    trials: tuple[TrialReconciliation, ...]
    stray_onset_samples: tuple[int, ...] = ()
    # Offset pulses recorded outside every trial (pulse offsets only: a level's
    # fall belongs to its rise).
    stray_offset_samples: tuple[int, ...] = ()
    photodiode: dict[str, Any] | None = None
    code_word: dict[str, Any] | None = None
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def failed(self) -> tuple[TrialReconciliation, ...]:
        return tuple(trial for trial in self.trials if not trial.ok)

    @property
    def ok(self) -> bool:
        return not self.failed and not self.stray_onset_samples and not self.stray_offset_samples

    def columns(self) -> list[str]:
        columns = [*_CARRIED]
        for stream in ("nidq", *self.streams):
            for edge in ("onset", "offset"):
                columns += [f"{stream}_{edge}_sample", f"{stream}_{edge}_s"]
        if self.photodiode is not None:
            columns += [
                "photodiode_onset_sample",
                "photodiode_onset_s",
                "photodiode_minus_onset_ms",
            ]
        if self.code_word is not None and self.code_word.get("decoded"):
            columns += ["word"]
        return columns

    def frame(self) -> pd.DataFrame:
        """The sample table: one row per presentation of a reconciled trial."""
        return pd.DataFrame(list(self.rows), columns=self.columns())

    def write_table(self, out_dir: Path | str, base: str) -> Path:
        """Write ``<base>_presentation_samples.csv`` into ``out_dir``."""
        target = Path(out_dir)
        target.mkdir(parents=True, exist_ok=True)
        path = target / f"{base}{SAMPLES_SUFFIX}"
        self.frame().to_csv(path, index=False)
        return path

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "options": self.options.to_dict(),
            "table": self.table_path,
            "onset": {"bit": self.onset_bit, "edge": self.onset_source},
            "offset": self.offset_source,
            "trial_marker_bit": self.trial_bit,
            "streams": ["nidq", *self.streams],
            "n_trials": len(self.trials),
            "n_trials_reconciled": len(self.trials) - len(self.failed),
            "n_presentations_emitted": len(self.rows),
            "n_presentations_withheld": sum(trial.n_table for trial in self.failed),
            "stray_onset_samples": list(self.stray_onset_samples),
            "stray_offset_samples": list(self.stray_offset_samples),
            "photodiode": self.photodiode,
            "code_word": self.code_word,
            "notes": list(self.notes),
            "trials": [trial.to_dict() for trial in self.trials],
        }

    def render_markdown(self) -> list[str]:
        lines = [
            "## Presentations (recovery by order)",
            f"- **Table**: `{Path(self.table_path).name}`",
            f"- **Onset edge**: bit {self.onset_bit} ({self.onset_source})",
            f"- **Offset edge**: {self.offset_source or 'not recorded'}",
            "- **Trial anchor**: "
            + (
                f"recorded trial marker, bit {self.trial_bit}"
                if self.trial_bit is not None
                else "session clock through the host-to-NI fit (trial marker not recorded)"
            ),
            f"- **Tolerance**: {self.options.tolerance_ms:g} ms (intervals, durations), "
            f"{self.options.anchor_tolerance_ms:g} ms (first onset against the anchor)",
            f"- **Trials reconciled**: {len(self.trials) - len(self.failed)} / {len(self.trials)}",
            f"- **Presentations emitted**: {len(self.rows)} "
            f"(withheld: {sum(trial.n_table for trial in self.failed)})",
        ]
        if self.stray_onset_samples:
            lines.append(
                f"- **Onset edges outside every trial**: {len(self.stray_onset_samples)} "
                f"(first at NI sample {self.stray_onset_samples[0]})"
            )
        if self.stray_offset_samples:
            lines.append(
                f"- **Offset edges outside every trial**: {len(self.stray_offset_samples)} "
                f"(first at NI sample {self.stray_offset_samples[0]})"
            )
        if self.photodiode is not None:
            p = self.photodiode
            if p.get("n_matched"):
                lines.append(
                    f"- **Photodiode minus onset edge**: median {p['median_ms']:.3f} ms, "
                    f"MAD {p['mad_ms']:.3f} ms, range {p['min_ms']:.3f} to {p['max_ms']:.3f} ms "
                    f"({p['n_matched']} matched, {p['n_unmatched']} with no photodiode edge "
                    f"within {p['max_abs_ms']:g} ms)"
                )
            else:
                lines.append("- **Photodiode**: no photodiode edge matched an onset")
        if self.code_word is not None:
            w = self.code_word
            if w.get("decoded"):
                lines.append(
                    f"- **Code word**: {w['n_agree']} agree, {w['n_disagree']} disagree "
                    f"(bits {w['bits']}, low first"
                    + (f"; strobe bit {w['strobe_bit']}" if w.get("strobe_bit") is not None else "")
                    + ")"
                )
            else:
                lines.append(f"- **Code word**: not decoded: {w.get('why')}")
        for note in self.notes:
            lines.append(f"- {note}")
        if self.failed:
            lines += ["", "| Trial | Attempt | Table | Onsets | Offsets | Rule | Detail |"]
            lines.append("| ---: | ---: | ---: | ---: | ---: | --- | --- |")
            for trial in self.failed:
                for fault in trial.faults:
                    offsets = "" if trial.n_offsets is None else str(trial.n_offsets)
                    lines.append(
                        f"| {_blank(trial.trial_index)} | {_blank(trial.attempt)} | "
                        f"{trial.n_table} | {trial.n_onsets} | {offsets} | {fault.rule} | "
                        f"{fault.detail} |"
                    )
        lines.append("")
        return lines


def _blank(value: Any) -> str:
    return "" if value is None else str(value)


# ----------------------------------------------------------------- the table


def find_table(run: RunData, table: Path | str | None = None) -> Path:
    """The presentations file of ``run``: ``table`` when given, else the
    run folder's one ``*_presentations.csv``."""
    if table is not None:
        path = Path(table)
        if not path.is_file():
            raise DataError(f"no presentations table at {path}")
        return path
    path = run.run_dir / f"{run.base}{TABLE_SUFFIX}"
    if path.is_file():
        return path
    found = sorted(run.run_dir.glob(f"*{TABLE_SUFFIX}"))
    if len(found) == 1:
        return found[0]
    raise DataError(
        f"{run.run_dir} holds no {run.base}{TABLE_SUFFIX}: recovery by order needs the "
        f"session's presentation table (a task that queues its onset and offset events "
        f"with item payloads writes one). Give another file with --presentations-table"
    )


def read_table(path: Path | str) -> pd.DataFrame:
    """Read a presentations table, held to the contract's columns."""
    path = Path(path)
    try:
        table = pd.read_csv(path, dtype={"item": str, "role": str}, keep_default_na=True)
    except (OSError, ValueError, pd.errors.ParserError) as err:
        raise DataError(f"cannot read the presentations table {path}: {err}") from err
    missing = [name for name in REQUIRED_COLUMNS if name not in table.columns]
    if missing:
        raise DataError(
            f"{path} is not a presentations table: it has no column {', '.join(missing)}"
        )
    for name in ("trial_index", "attempt", "presentation", "code"):
        numbers = pd.to_numeric(table[name], errors="coerce")
        if numbers.isna().any() or (numbers != numbers.round()).any():
            raise DataError(f"{path}: column {name} must hold whole numbers in every row")
        table[name] = numbers.astype(int)
    for name in ("onset_s", "offset_s"):
        table[name] = pd.to_numeric(table[name], errors="coerce")
    if table["onset_s"].isna().any():
        raise DataError(f"{path}: every presentation needs an onset_s")
    if "role" not in table.columns:
        table["role"] = ""
    return table


# -------------------------------------------------------------- the recovery


@dataclass(frozen=True)
class _Window:
    trial: int | None
    host_start_s: float
    ni_start_s: float
    anchor: str
    marker_missing: bool


def _sync_config(run: RunData) -> dict[str, Any]:
    devices = run.config.get("rig", {}).get("devices") or {}
    return dict(devices.get("sync") or {})


def _event_bit(run: RunData, recorded: Mapping[str, tuple[int, str]], event: str) -> int | None:
    """The recorded bit of ``event``: a pulsed line or word bit (``recorded``),
    or a level's line through ``sync.recorded_bits``."""
    if event in recorded:
        return int(recorded[event][0])
    sync = _sync_config(run)
    if event in (sync.get("event_levels") or {}):
        bit = (sync.get("recorded_bits") or {}).get(event)
        return None if bit is None else int(bit)
    return None


def code_word_bits(run: RunData) -> dict[str, Any] | None:
    """``sync.code_word`` of the run with each line's recorded bit
    (``sync.lines``): ``{events, bits, strobe_bit, has_strobe}``, or None for
    a run without a code word. A bit is None where the line is not recorded."""
    sync = _sync_config(run)
    word = sync.get("code_word")
    if not word:
        return None
    lines = sync.get("lines") or {}
    strobe = word.get("strobe")
    return {
        "events": dict(word.get("events") or {}),
        "bits": [lines.get(line) for line in word.get("lines") or []],
        "has_strobe": strobe is not None,
        "strobe_bit": lines.get(strobe) if strobe is not None else None,
    }


def _rises(edges: spikeglx.BitEdges | None) -> np.ndarray:
    return edges.rises if edges is not None else np.empty(0, dtype=np.int64)


def _trial_windows(
    run: RunData,
    options: PresentationOptions,
    fit: sync_mod.AlignmentFit,
    marker_rises_s: np.ndarray | None,
    tolerance_s: float,
) -> list[_Window]:
    events = run.events
    if events.empty or "event" not in events or "t" not in events:
        raise DataError(f"{run.run_dir} has no events to anchor trials by")
    rows = events.loc[events["event"] == options.trial_event].sort_values("t", kind="stable")
    if rows.empty:
        raise DataError(
            f"{run.run_dir} recorded no {options.trial_event} event: trials cannot be anchored"
        )
    has_trial = "trial" in rows.columns
    used: set[int] = set()
    windows: list[_Window] = []
    for _, row in rows.iterrows():
        host = float(row["t"])
        trial = None
        if has_trial and not pd.isna(row["trial"]):
            trial = int(row["trial"])
        predicted = float(fit.to_neural(host))
        if marker_rises_s is None:
            windows.append(_Window(trial, host, predicted, ANCHOR_FIT, False))
            continue
        near = np.flatnonzero(np.abs(marker_rises_s - predicted) <= tolerance_s)
        near = np.asarray([i for i in near.tolist() if i not in used], dtype=int)
        if near.size == 0:
            windows.append(_Window(trial, host, predicted, ANCHOR_FIT, True))
            continue
        best = int(near[np.argmin(np.abs(marker_rises_s[near] - predicted))])
        used.add(best)
        windows.append(_Window(trial, host, float(marker_rises_s[best]), ANCHOR_MARKER, False))
    return windows


def _within(samples: np.ndarray, rate_hz: float, start_s: float, stop_s: float) -> np.ndarray:
    times = samples.astype(float) / rate_hz
    return np.flatnonzero((times >= start_s) & (times < stop_s))


def _ms(seconds: float) -> float:
    return seconds * 1000.0


def recover_presentations_from_edges(
    run: RunData,
    *,
    scanned: Mapping[int, spikeglx.BitEdges],
    fit: sync_mod.AlignmentFit,
    ni_rate_hz: float,
    recorded: Mapping[str, tuple[int, str]],
    options: PresentationOptions,
    stream_maps: Mapping[str, streams_mod.StreamMap] | None = None,
    stream_rates_hz: Mapping[str, float] | None = None,
    photodiode_edges_s: np.ndarray | None = None,
    tolerance_s: float = sync_mod.DEFAULT_TOLERANCE_S,
) -> PresentationRecovery:
    """Assign the recorded onset and offset edges to the table's rows.

    ``scanned`` are the NI digital word's edges per bit, ``fit`` the
    host-to-NI clock fit and ``recorded`` the event-to-bit map, all as
    ``verify_recording`` made them. ``photodiode_edges_s`` are the
    photodiode's rising edges in NI seconds, when it is recorded.
    """
    table_path = find_table(run, options.table)
    table = read_table(table_path)
    stream_maps = dict(stream_maps or {})
    stream_rates_hz = dict(stream_rates_hz or {})
    probes = tuple(sorted(name for name in stream_maps if name in stream_rates_hz))
    notes: list[str] = []
    sync = _sync_config(run)
    word = code_word_bits(run)
    word_for_onset = word is not None and options.onset_event in word["events"]

    # -- which edges are onsets and offsets ----------------------------
    onset_bit = _event_bit(run, recorded, options.onset_event)
    onset_source = f"rise of {options.onset_event}"
    if onset_bit is None and word_for_onset and word and word["strobe_bit"] is not None:
        onset_bit = int(word["strobe_bit"])
        onset_source = f"rise of the code word's strobe ({options.onset_event} has no line)"
    if onset_bit is None:
        raise DataError(
            f"{options.onset_event} is not in this run's recording: it has no recorded sync "
            f"line (sync.event_lines / sync.event_levels with sync.recorded_bits) and no "
            f"recorded code-word strobe. Name the onset event with --onset-event, or its "
            f"bit with --sync-bit {options.onset_event}=BIT"
        )
    onset_edges = scanned.get(onset_bit)
    onset_rises = _rises(onset_edges)
    onset_widths = onset_edges.widths if onset_edges is not None else np.empty(0, dtype=np.int64)

    level = (sync.get("event_levels") or {}).get(options.onset_event)
    offset_mode: str | None = None
    offset_rises = np.empty(0, dtype=np.int64)
    offset_source: str | None = None
    # A level another event also clears can fall with no offset flip stamped.
    other_clears: list[str] = []
    if level is not None and options.offset_event in (level.get("clear_on") or []):
        offset_mode = "level"
        other_clears = [
            str(name) for name in level.get("clear_on") or [] if name != options.offset_event
        ]
        if other_clears:
            notes.append(
                f"the {options.onset_event} level is also cleared by "
                f"{', '.join(other_clears)}: a fall inside the trial of a presentation with "
                f"no offset in the table is taken for that and is not an offset"
            )
        offset_source = (
            f"fall of the {options.onset_event} level (cleared by {options.offset_event})"
        )
    else:
        offset_bit = _event_bit(run, recorded, options.offset_event)
        if offset_bit is not None:
            offset_mode = "pulse"
            offset_rises = _rises(scanned.get(offset_bit))
            offset_source = f"rise of {options.offset_event} (bit {offset_bit})"
        else:
            notes.append(
                f"{options.offset_event} is not recorded: offsets are not checked and the "
                f"offset sample columns are empty"
            )

    # -- the trial windows ---------------------------------------------
    trial_bit = _event_bit(run, recorded, options.trial_event)
    marker_s = (
        _rises(scanned.get(trial_bit)).astype(float) / ni_rate_hz if trial_bit is not None else None
    )
    windows = _trial_windows(run, options, fit, marker_s, tolerance_s)
    last_host = float(pd.to_numeric(run.events["t"], errors="coerce").max())
    session_end_s = float(fit.to_neural(last_host)) + tolerance_s
    stops = [w.ni_start_s for w in windows[1:]] + [max(session_end_s, windows[-1].ni_start_s)]
    host_starts = np.asarray([w.host_start_s for w in windows], dtype=float)

    # -- the table's rows per window -----------------------------------
    groups: dict[int, list[pd.DataFrame]] = {}
    unplaced: list[pd.DataFrame] = []
    for _, group in table.groupby(["trial_index", "attempt"], sort=False):
        group = group.sort_values("presentation", kind="stable")
        first = float(group["onset_s"].iloc[0])
        index = int(np.searchsorted(host_starts, first, side="right")) - 1
        if index < 0:
            unplaced.append(group)
        else:
            groups.setdefault(index, []).append(group)

    # -- the code word and the photodiode ------------------------------
    word_report: dict[str, Any] | None = None
    decode = False
    if word is not None:
        word_report = {
            "events": word["events"],
            "bits": word["bits"],
            "strobe_bit": word["strobe_bit"],
            "decoded": False,
            "n_agree": 0,
            "n_disagree": 0,
        }
        if not word_for_onset:
            word_report["why"] = f"the word is not written with {options.onset_event}"
        elif any(bit is None for bit in word["bits"]):
            word_report["why"] = "a code line is not recorded (sync.lines gives it no bit)"
        elif word["has_strobe"] and word["strobe_bit"] is None:
            word_report["why"] = "the strobe line is not recorded (sync.lines gives it no bit)"
        else:
            decode = True
            word_report["decoded"] = True
    code_rises = [_rises(scanned.get(int(bit))) for bit in word["bits"]] if decode and word else []
    strobe_rises = (
        _rises(scanned.get(int(word["strobe_bit"])))
        if decode and word and word["strobe_bit"] is not None
        else None
    )
    near = options.simultaneous_samples

    def has_rise(rises: np.ndarray, sample: int) -> bool:
        lo = int(np.searchsorted(rises, sample - near, side="left"))
        return lo < rises.size and int(rises[lo]) <= sample + near

    diode_s = (
        np.sort(np.asarray(photodiode_edges_s, dtype=float))
        if photodiode_edges_s is not None
        else None
    )
    diode_bound_s = options.photodiode_max_abs_ms / 1000.0
    diode_lags: list[float] = []
    diode_unmatched = 0

    median_width = (
        float(np.median(onset_widths[onset_widths > 0])) if np.any(onset_widths > 0) else 0.0
    )
    tol_s = options.tolerance_ms / 1000.0
    anchor_tol_s = options.anchor_tolerance_ms / 1000.0

    def span(a_s: float, b_s: float) -> float:
        """A session-clock interval in recording seconds."""
        return float(fit.to_neural(b_s) - fit.to_neural(a_s))

    rows: list[dict[str, Any]] = []
    trials: list[TrialReconciliation] = []
    claimed = np.zeros(onset_rises.size, dtype=bool)
    offset_claimed = np.zeros(offset_rises.size, dtype=bool)

    for index, (window, stop_s) in enumerate(zip(windows, stops, strict=True)):
        in_window = _within(onset_rises, ni_rate_hz, window.ni_start_s, stop_s)
        claimed[in_window] = True
        offsets_in_window = _within(offset_rises, ni_rate_hz, window.ni_start_s, stop_s)
        offset_claimed[offsets_in_window] = True
        listed = groups.get(index, [])
        faults: list[PresentationFault] = []
        if not listed:
            # A trial with no presentation in the table records no onset and
            # no offset pulse. (A level's fall has a rise, which is counted.)
            if in_window.size or offsets_in_window.size:
                found_here = [
                    f"{count} {kind} edge(s)"
                    for count, kind in (
                        (int(in_window.size), "onset"),
                        (int(offsets_in_window.size), "offset"),
                    )
                    if count
                ]
                trials.append(
                    TrialReconciliation(
                        trial_index=window.trial,
                        attempt=None,
                        n_table=0,
                        n_onsets=int(in_window.size),
                        n_offsets=int(offsets_in_window.size) if offset_mode == "pulse" else None,
                        anchor=window.anchor,
                        faults=(
                            PresentationFault(
                                RULE_UNLISTED,
                                f"{' and '.join(found_here)} recorded in a trial the "
                                f"table lists no presentation for",
                            ),
                        ),
                    )
                )
            continue
        group = listed[0] if len(listed) == 1 else pd.concat(listed)
        trial_index = int(group["trial_index"].iloc[0])
        attempt = int(group["attempt"].iloc[0])
        n = len(group)
        if len(listed) > 1:
            faults.append(
                PresentationFault(
                    RULE_TABLE,
                    f"{len(listed)} (trial_index, attempt) groups of the table start inside "
                    f"one {options.trial_event} of the events table",
                )
            )
        if window.marker_missing:
            faults.append(
                PresentationFault(
                    RULE_NO_MARKER,
                    f"no {options.trial_event} edge on bit {trial_bit} within "
                    f"{_ms(tolerance_s):g} ms of where the session clock puts it",
                )
            )
        onset_host = group["onset_s"].to_numpy(dtype=float)
        offset_host = group["offset_s"].to_numpy(dtype=float)
        if np.any(np.diff(onset_host) < 0):
            faults.append(
                PresentationFault(RULE_TABLE, "the table's onsets are not in presentation order")
            )
        onsets = onset_rises[in_window]
        onset_s = onsets.astype(float) / ni_rate_hz
        widths = onset_widths[in_window]

        if onsets.size != n:
            if onsets.size > n:
                what = f"{onsets.size - n} extra"
            else:
                merged = (
                    offset_mode != "level"
                    and median_width > 0
                    and bool(np.any(widths >= 1.5 * median_width))
                )
                what = f"{n - onsets.size} missing" + (
                    ", and a pulse wider than the session's others: two may have merged"
                    if merged
                    else ""
                )
            faults.append(
                PresentationFault(
                    RULE_ONSET_COUNT,
                    f"the table lists {n} presentation(s), the recording holds "
                    f"{onsets.size} onset edge(s) in this trial ({what})",
                )
            )

        n_offsets: int | None = None
        offsets = np.full(n, -1, dtype=np.int64)
        expects_offset = ~np.isnan(offset_host)
        if offset_mode == "level" and onsets.size == n:
            # A fall is this trial's offset only when it is recorded before the
            # trial's window ends. A later one (the level cleared by the next
            # trial, or at the session's end) is no offset of this trial.
            falls = np.where(widths >= 0, onsets + widths, -1)
            in_trial = (falls >= 0) & (falls.astype(float) / ni_rate_hz < stop_s)
            n_offsets = int(np.sum(in_trial))
            for i in range(n):
                if expects_offset[i] and in_trial[i]:
                    offsets[i] = falls[i]
                elif expects_offset[i]:
                    faults.append(
                        PresentationFault(
                            RULE_OFFSET_COUNT,
                            f"presentation {i + 1} has an offset in the table, and its level "
                            + (
                                "falls only after the trial's window ends"
                                if falls[i] >= 0
                                else "never falls in the recording"
                            ),
                        )
                    )
                elif in_trial[i] and not other_clears:
                    faults.append(
                        PresentationFault(
                            RULE_OFFSET_COUNT,
                            f"presentation {i + 1} has no offset in the table, and its level "
                            f"falls inside the trial (NI sample {int(falls[i])}): an extra "
                            f"offset edge",
                        )
                    )
        elif offset_mode == "pulse":
            found = offset_rises[offsets_in_window]
            n_offsets = int(found.size)
            wanted = int(np.sum(expects_offset))
            if found.size != wanted:
                faults.append(
                    PresentationFault(
                        RULE_OFFSET_COUNT,
                        f"the table lists {wanted} offset(s), the recording holds "
                        f"{found.size} offset edge(s) in this trial",
                    )
                )
            else:
                offsets[np.flatnonzero(expects_offset)] = found

        if not faults:
            expected = span(window.host_start_s, float(onset_host[0]))
            if window.anchor == ANCHOR_MARKER:
                got = float(onset_s[0]) - window.ni_start_s
            else:
                got = float(onset_s[0]) - float(fit.to_neural(window.host_start_s))
            if abs(got - expected) > anchor_tol_s:
                faults.append(
                    PresentationFault(
                        RULE_ANCHOR,
                        f"the first onset is {_ms(got):.3f} ms after the trial's anchor in the "
                        f"recording and {_ms(expected):.3f} ms on the session clock "
                        f"(tolerance {options.anchor_tolerance_ms:g} ms)",
                    )
                )
            for i in range(n - 1):
                got = float(onset_s[i + 1] - onset_s[i])
                expected = span(float(onset_host[i]), float(onset_host[i + 1]))
                if abs(got - expected) > tol_s:
                    faults.append(
                        PresentationFault(
                            RULE_INTERVAL,
                            f"onset {i + 1} to {i + 2}: {_ms(got):.3f} ms in the recording, "
                            f"{_ms(expected):.3f} ms on the session clock "
                            f"(tolerance {options.tolerance_ms:g} ms)",
                        )
                    )
            for i in range(n):
                if offsets[i] < 0:
                    continue
                got = float(offsets[i]) / ni_rate_hz - float(onset_s[i])
                expected = span(float(onset_host[i]), float(offset_host[i]))
                if abs(got - expected) > tol_s:
                    faults.append(
                        PresentationFault(
                            RULE_DURATION,
                            f"presentation {i + 1}: up for {_ms(got):.3f} ms in the recording, "
                            f"{_ms(expected):.3f} ms on the session clock "
                            f"(tolerance {options.tolerance_ms:g} ms)",
                        )
                    )

        words: list[int | None] = [None] * n
        if decode and not faults and word_report is not None:
            codes = group["code"].to_numpy(dtype=int)
            for i in range(n):
                sample = int(onsets[i])
                if strobe_rises is not None and not has_rise(strobe_rises, sample):
                    word_report["n_disagree"] += 1
                    faults.append(
                        PresentationFault(
                            RULE_WORD,
                            f"presentation {i + 1}: no strobe within {near} sample(s) of its "
                            f"onset edge",
                        )
                    )
                    continue
                value = sum(
                    1 << position
                    for position, rises in enumerate(code_rises)
                    if has_rise(rises, sample)
                )
                words[i] = value
                if value == int(codes[i]):
                    word_report["n_agree"] += 1
                else:
                    word_report["n_disagree"] += 1
                    faults.append(
                        PresentationFault(
                            RULE_WORD,
                            f"presentation {i + 1}: the recorded word is {value}, the table's "
                            f"code is {int(codes[i])}",
                        )
                    )

        trials.append(
            TrialReconciliation(
                trial_index=trial_index,
                attempt=attempt,
                n_table=n,
                n_onsets=int(onsets.size),
                n_offsets=n_offsets,
                anchor=window.anchor,
                faults=tuple(faults),
            )
        )
        if faults:
            continue  # fail closed: no identity is emitted for this trial

        on_streams = _to_streams(onsets, ni_rate_hz, probes, stream_maps, stream_rates_hz)
        off_streams = _to_streams(
            np.where(offsets >= 0, offsets, 0), ni_rate_hz, probes, stream_maps, stream_rates_hz
        )
        for i, (_, source) in enumerate(group.iterrows()):
            row: dict[str, Any] = {name: source.get(name) for name in _CARRIED}
            has_offset = offsets[i] >= 0
            row["nidq_onset_sample"] = int(onsets[i])
            row["nidq_onset_s"] = float(onset_s[i])
            row["nidq_offset_sample"] = int(offsets[i]) if has_offset else None
            row["nidq_offset_s"] = float(offsets[i]) / ni_rate_hz if has_offset else None
            for probe in probes:
                rate = stream_rates_hz[probe]
                row[f"{probe}_onset_sample"] = int(on_streams[probe][i])
                row[f"{probe}_onset_s"] = float(on_streams[probe][i]) / rate
                row[f"{probe}_offset_sample"] = int(off_streams[probe][i]) if has_offset else None
                row[f"{probe}_offset_s"] = (
                    float(off_streams[probe][i]) / rate if has_offset else None
                )
            if diode_s is not None:
                t = float(onset_s[i])
                lo = int(np.searchsorted(diode_s, t - diode_bound_s, side="left"))
                hi = int(np.searchsorted(diode_s, t + diode_bound_s, side="right"))
                if hi > lo:
                    best = lo + int(np.argmin(np.abs(diode_s[lo:hi] - t)))
                    lag = _ms(float(diode_s[best]) - t)
                    row["photodiode_onset_sample"] = int(round(float(diode_s[best]) * ni_rate_hz))
                    row["photodiode_onset_s"] = float(diode_s[best])
                    row["photodiode_minus_onset_ms"] = lag
                    diode_lags.append(lag)
                else:
                    row["photodiode_onset_sample"] = None
                    row["photodiode_onset_s"] = None
                    row["photodiode_minus_onset_ms"] = None
                    diode_unmatched += 1
            if decode:
                row["word"] = words[i]
            rows.append(row)

    for group in unplaced:
        trials.append(
            TrialReconciliation(
                trial_index=int(group["trial_index"].iloc[0]),
                attempt=int(group["attempt"].iloc[0]),
                n_table=len(group),
                n_onsets=0,
                n_offsets=None,
                anchor=ANCHOR_FIT,
                faults=(
                    PresentationFault(
                        RULE_NO_WINDOW,
                        f"its first onset is before the session's first {options.trial_event}",
                    ),
                ),
            )
        )

    photodiode: dict[str, Any] | None = None
    if diode_s is not None:
        lags = np.asarray(diode_lags, dtype=float)
        measured = lags.size > 0
        median = float(np.median(lags)) if measured else None
        photodiode = {
            "channel": options.photodiode_channel,
            "n_edges": int(diode_s.size),
            "n_matched": int(lags.size),
            "n_unmatched": diode_unmatched,
            "max_abs_ms": options.photodiode_max_abs_ms,
            "median_ms": median,
            "mad_ms": float(np.median(np.abs(lags - median))) if measured else None,
            "min_ms": float(lags.min()) if measured else None,
            "max_ms": float(lags.max()) if measured else None,
        }

    return PresentationRecovery(
        options=options,
        table_path=str(table_path),
        onset_bit=onset_bit,
        onset_source=onset_source,
        offset_source=offset_source,
        trial_bit=trial_bit,
        streams=probes,
        rows=tuple(rows),
        trials=tuple(trials),
        stray_onset_samples=tuple(int(s) for s in onset_rises[~claimed].tolist()),
        stray_offset_samples=tuple(int(s) for s in offset_rises[~offset_claimed].tolist()),
        photodiode=photodiode,
        code_word=word_report,
        notes=tuple(notes),
    )


def _to_streams(
    ni_samples: np.ndarray,
    ni_rate_hz: float,
    probes: Sequence[str],
    stream_maps: Mapping[str, streams_mod.StreamMap],
    stream_rates_hz: Mapping[str, float],
) -> dict[str, np.ndarray]:
    return {
        probe: stream_maps[probe].reference_samples_to_stream_samples(
            np.asarray(ni_samples, dtype=np.int64),
            reference_rate_hz=ni_rate_hz,
            stream_rate_hz=stream_rates_hz[probe],
        )
        for probe in probes
    }


def photodiode_edges(ni_bin: Path | str, ni_meta_path: Path | str, channel: int) -> np.ndarray:
    """The photodiode's rising edges on NI analog ``channel``, in NI seconds."""
    trace, rate = spikeglx.analog_channel(ni_bin, ni_meta_path, channel=channel)
    return photodiode_mod.find_edges(trace, rate)
