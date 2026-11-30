"""Recording the TRACKPixx3's samples through the schedule calls.

pypixxlib's ``TRACKPixx3.setUpDataRecording`` and ``saveBufferedData`` print
"Recording data is not yet directly implemented in the TRACKPixx3 -- Please
use the schedule method" and then write the file with ``TPxSaveToCSV``. The
schedule method is the one VPixx documents: ``TPxSetupSchedule`` allocates a
ring of DATAPixx3 RAM, ``TPxStartSchedule`` starts the device filling it,
and ``TPxReadTPxData`` returns frames from it, each 22 numbers led by the
sample's DATAPixx time. :class:`ScheduleRecorder` does that and writes the
frames to the run's ``_gaze.csv`` in the layout the device's own writer
uses, so one reader reads both.

What the vendor's writer never said, and this does (:class:`Continuity`):
how many frames were written, whether any are missing between two that were
read, and whether the ring was overwritten before it was drained. All of it
comes from the frames' own timestamps. The sample period is the median step
between them, not a rate assumed here: the TRACKPixx3 runs at whatever rate
VPixx's tools left it at.

Not verified against hardware: the suite runs this against a stand-in
(tests/fake_sdk.py) written from pypixxlib's source. ``eyetracker.
recording_path: legacy_csv`` keeps the old writer for a rig where this one
is refused at session start.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import numpy as np

from alhazen.errors import TrackerError

log = logging.getLogger(__name__)

# The device's own header (analysis/io/viewpixx.py REAL_HEADER, which a test
# holds equal to this), written joined by commas exactly as its writer does.
CSV_HEADER: tuple[str, ...] = (
    "Timestamp",
    "\tLeft Screen X",
    " Left Screen Y",
    " Left Pupil Diameter",
    " Right Screen X",
    " Right Screen Y",
    " Right Pupil Diameter",
    " Digital In",
    " Left Blink",
    " Right Blink",
    " Digital Out",
    " Left Fixation",
    " Right Fixaion",
    " Left Eye Saccade",
    " Right Eye Saccade",
    " MessageCode",
    " Left X Vector",
    " Left Y Vector",
    " Right X Vector",
    " Right Y Vector",
    " SoftState",
    " SoftStateStart",
)
# Numbers per frame from TPxReadTPxData (pypixxlib: "22 being the number of
# elements per frame"), one per column above.
FRAME_VALUES = len(CSV_HEADER)
_ROW_FORMAT = "%.9f," + ",".join(["%.10g"] * (FRAME_VALUES - 1)) + "\n"

# What the schedule path calls. Looked for before the session starts, so a
# pypixxlib without one of them is refused there and not at the first drain.
SCHEDULE_CALLS = (
    "TPxSetupSchedule",
    "TPxStartSchedule",
    "TPxReadTPxData",
    "TPxGetBuffWriteAddr",
    "TPxGetTrackerScheduleFrameLength",
    "DPxGetFirmwareRev",
)
# Frames per TPxReadTPxData call. The call builds a Python list of every
# number it returns, so one call for half an hour of samples would be
# gigabytes; ten seconds at 2 kHz is a few megabytes.
READ_CHUNK_FRAMES = 20_000
# A step between two frames longer than this many periods is a gap.
GAP_FACTOR = 1.5
# Steps needed before the period is taken from them.
PERIOD_MIN_STEPS = 50
# The gaps listed one by one in the record; the totals count them all.
MAX_LISTED = 200
# The ring this full at a drain is said at WARNING: drains are too far apart.
RING_WARN_FRACTION = 0.5

LEGACY_FALLBACK = (
    "Set eyetracker.recording_path: legacy_csv in the rig file to record through "
    "pypixxlib's TRACKPixx3.saveBufferedData() as before."
)


def missing_schedule_calls(libdpx: Any) -> list[str]:
    return [name for name in SCHEDULE_CALLS if not callable(getattr(libdpx, name, None))]


class Continuity:
    """Whether the frames read form an unbroken run, from their timestamps.

    ``accept`` takes one batch's timestamps and says which rows to keep: a
    row with no time (zero, NaN: memory the device never wrote) or a time not
    after the row before it is left out and counted. A step longer than
    GAP_FACTOR periods between two kept rows is a gap, and the samples
    missing in it are counted from the period. ``new_segment`` is called
    when the recording was stopped and started on purpose (a calibration),
    so the time it was off is not counted as loss.
    """

    def __init__(self) -> None:
        self.period_s: float | None = None
        # How many intervals between frames ``period_s`` is the median of.
        self.period_intervals = 0
        self._last_t: float | None = None
        self._pending_steps: list[np.ndarray] = []
        self.frames = 0
        self.invalid = 0
        self.out_of_order = 0
        self.n_gaps = 0
        self.lost = 0
        self.gaps: list[dict[str, float]] = []
        self.segments: list[dict[str, Any]] = []

    def new_segment(self, reason: str) -> None:
        self._last_t = None
        self.segments.append({"reason": reason, "frames": 0, "first_s": None, "last_s": None})

    def accept(self, timestamps: np.ndarray) -> np.ndarray:
        t = np.asarray(timestamps, dtype=float)
        keep = np.isfinite(t) & (t > 0)
        self.invalid += int((~keep).sum())
        # In order: after the last kept row, and after every kept row before
        # it in this batch.
        floor = -np.inf if self._last_t is None else self._last_t
        running = np.maximum.accumulate(np.where(keep, t, -np.inf))
        before = np.concatenate(([floor], np.maximum(running[:-1], floor))) if len(t) else running
        in_order = keep & (t > before)
        self.out_of_order += int((keep & ~in_order).sum())
        kept = t[in_order]
        if not len(kept):
            return in_order
        steps = np.diff(kept if self._last_t is None else np.concatenate(([self._last_t], kept)))
        starts = kept[:-1] if self._last_t is None else np.concatenate(([self._last_t], kept[:-1]))
        if self.period_s is None:
            self._pending_steps.append(np.column_stack((starts, steps)))
            held = np.concatenate(self._pending_steps)
            if len(held) >= PERIOD_MIN_STEPS:
                self.period_s = float(np.median(held[:, 1]))
                self.period_intervals = len(held)
                self._pending_steps = []
                self._count_gaps(held[:, 0], held[:, 1])
        else:
            self._count_gaps(starts, steps)
        if not self.segments:
            self.segments.append({"reason": "start", "frames": 0, "first_s": None, "last_s": None})
        segment = self.segments[-1]
        if segment["first_s"] is None:
            segment["first_s"] = float(kept[0])
        segment["last_s"] = float(kept[-1])
        segment["frames"] += len(kept)
        self.frames += len(kept)
        self._last_t = float(kept[-1])
        return in_order

    def rate_estimate(self) -> dict[str, Any] | None:
        """The sampling rate as the recorded samples' own timestamps give
        it, or None before there are any intervals to measure.

        ``period_s`` is the median step between the device timestamps of
        the first frames read (the first batches, once they hold
        PERIOD_MIN_STEPS steps): measured once, early, and then held as the
        period gaps are counted against. The estimate says so, and how many
        intervals it rests on; before the period is fixed it is the median
        of the intervals read so far.
        """
        if self.period_s is not None:
            intervals = self.period_intervals
            period = self.period_s
        else:
            if not self._pending_steps:
                return None
            held = np.concatenate(self._pending_steps)
            if len(held) < 2:
                return None
            intervals = len(held)
            period = float(np.median(held[:, 1]))
        if not period > 0:
            return None
        return {
            "value": round(1.0 / period, 3),
            "method": "1 / median interval between consecutive recorded samples' device timestamps",
            "intervals": int(intervals),
            "from": "the first samples of the schedule recording",
        }

    def _count_gaps(self, starts: np.ndarray, steps: np.ndarray) -> None:
        period = self.period_s
        assert period is not None
        for index in np.flatnonzero(steps > GAP_FACTOR * period):
            missing = int(round(float(steps[index]) / period)) - 1
            self.n_gaps += 1
            self.lost += missing
            if len(self.gaps) < MAX_LISTED:
                self.gaps.append(
                    {
                        "after_device_time_s": float(starts[index]),
                        "step_ms": float(steps[index]) * 1000,
                        "missing": missing,
                    }
                )

    def summary(self) -> dict[str, Any]:
        if self.period_s is None and self._pending_steps:
            # A recording too short for PERIOD_MIN_STEPS: the period from
            # what there is, so that its gaps are counted too.
            held = np.concatenate(self._pending_steps)
            if len(held) >= 2:
                self.period_s = float(np.median(held[:, 1]))
                self.period_intervals = len(held)
                self._pending_steps = []
                self._count_gaps(held[:, 0], held[:, 1])
        period = self.period_s
        segments = []
        for segment in self.segments:
            expected = None
            if period and segment["frames"]:
                expected = int(round((segment["last_s"] - segment["first_s"]) / period)) + 1
            segments.append({**segment, "expected_frames": expected})
        return {
            "frames_written": self.frames,
            "period_s": period,
            "rate_hz": None if not period else 1.0 / period,
            "gaps": self.n_gaps,
            "lost_samples": self.lost,
            "frames_without_a_time": self.invalid,
            "frames_out_of_order": self.out_of_order,
            "segments": segments,
            "gap_list": self.gaps,
            "gap_list_complete": self.n_gaps <= MAX_LISTED,
        }


class ScheduleRecorder:
    """The schedule calls around one ring of DATAPixx3 RAM and one CSV.

    Every method that touches the device is called with the device lock
    held, by the backend; ``write`` touches only the file and is called
    without it, so formatting a trial's samples does not hold up the gaze
    reader. The read address is kept here: pypixxlib's own (TPxReadData's
    dictionary) runs past the end of the ring when a read crosses it.
    """

    def __init__(self, libdpx: Any, path: Path, base: int, size: int) -> None:
        self._libdpx = libdpx
        self.path = path
        self._base = int(base)
        self._ring_bytes = int(size)
        self._frame_bytes = 0
        self._capacity = 0
        self._read = self._base
        self.continuity = Continuity()
        self.drains = 0
        self.ring_wraps = 0
        self.vendor_underflows = 0
        self.rearms: list[str] = []
        self.overflows: list[dict[str, Any]] = []
        self.problems: list[str] = []
        self.max_fill = 0.0

    def start(self) -> None:
        """Allocate the ring, start the schedule and write the file's header.
        Raises TrackerError for a library without the calls or a ring that
        cannot hold a frame; whatever the library raises goes up as it is."""
        missing = missing_schedule_calls(self._libdpx)
        if missing:
            raise TrackerError(
                f"this pypixxlib has no {', '.join(missing)}, which recording the TRACKPixx3 "
                f"through its schedule needs. {LEGACY_FALLBACK}"
            )
        self._arm()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("w", encoding="utf-8", newline="") as f:
            f.write(",".join(CSV_HEADER) + "\n")

    def _arm(self) -> None:
        libdpx = self._libdpx
        frame = int(libdpx.TPxGetTrackerScheduleFrameLength(libdpx.DPxGetFirmwareRev()))
        capacity = self._ring_bytes // frame if frame > 0 else 0
        if capacity < 2:
            raise TrackerError(
                f"the TRACKPixx3 reports a schedule frame of {frame} bytes, which does not "
                f"fit the {self._ring_bytes}-byte ring. {LEGACY_FALLBACK}"
            )
        self._frame_bytes, self._capacity = frame, capacity
        libdpx.TPxSetupSchedule(self._base, capacity)
        libdpx.TPxStartSchedule()
        libdpx.DPxUpdateRegCache()
        self._read = self._base

    def rearm(self, reason: str) -> None:
        """Point the device back at the ring and start it again, after
        something else moved or stopped it. What was buffered and not yet
        read is gone; the record says so."""
        self._arm()
        self.rearms.append(reason)
        self.continuity.new_segment(f"re-armed: {reason}")

    def pending(self) -> int:
        """Frames written and not yet read, from the register cache as it
        stands (the caller refreshes it)."""
        write = int(self._libdpx.TPxGetBuffWriteAddr())
        size = self._capacity * self._frame_bytes
        if not self._base <= write < self._base + size:
            self._problem(
                f"the device's write address {write:#x} is outside the ring "
                f"({self._base:#x}, {size} bytes); nothing read"
            )
            return 0
        return ((write - self._read) % size) // self._frame_bytes

    def read(self) -> list[np.ndarray]:
        """Everything written since the last read, as arrays of frames. A
        read never crosses the end of the ring: the frames up to it, then
        the ones from its start."""
        self._libdpx.DPxUpdateRegCache()
        pending = self.pending()
        self.drains += 1
        fill = pending / self._capacity
        self.max_fill = max(self.max_fill, fill)
        if fill >= RING_WARN_FRACTION:
            log.warning(
                "the TRACKPixx3's sample ring was %.0f%% full at this drain; drained less "
                "often than that it overwrites samples before they are saved",
                fill * 100,
            )
        batches: list[np.ndarray] = []
        size = self._capacity * self._frame_bytes
        while pending:
            to_end = (self._base + size - self._read) // self._frame_bytes
            count = min(pending, to_end, READ_CHUNK_FRAMES)
            answer = self._libdpx.TPxReadTPxData(self._read, count)
            values = np.asarray(answer[0], dtype=float)
            if len(values) != count * FRAME_VALUES:
                self._problem(
                    f"TPxReadTPxData returned {len(values)} numbers for {count} frames "
                    f"(expected {count * FRAME_VALUES}); {pending} buffered frames not read"
                )
                # Skipped, not retried: the same read would answer the same.
                self._read = (
                    self._base + (self._read - self._base + pending * self._frame_bytes) % size
                )
                break
            if len(answer) > 2 and answer[2]:
                self.vendor_underflows += 1
            batches.append(values.reshape(count, FRAME_VALUES))
            self._read += count * self._frame_bytes
            if self._read >= self._base + size:
                self._read = self._base
                self.ring_wraps += 1
            pending -= count
        return batches

    def write(self, batches: list[np.ndarray]) -> int:
        """Append the frames to the CSV, counting what is missing between
        them. Returns the frames written."""
        written = 0
        lost_before = self.continuity.lost
        with self.path.open("a", encoding="utf-8", newline="") as f:
            for batch in batches:
                keep = self.continuity.accept(batch[:, 0])
                rows = batch[keep]
                f.writelines(_ROW_FORMAT % tuple(row) for row in rows.tolist())
                written += len(rows)
        lost = self.continuity.lost - lost_before
        if lost:
            period = self.continuity.period_s or 0.0
            overflowed = lost >= self._capacity // 2
            if overflowed:
                self.overflows.append({"drain": self.drains, "lost_samples": lost})
            log.warning(
                "the TRACKPixx3 recording is missing %d samples (%.1f ms) before or within "
                "this drain%s",
                lost,
                lost * period * 1000,
                ": the ring was overwritten before it was drained" if overflowed else "",
            )
        return written

    def _problem(self, text: str) -> None:
        log.error("TRACKPixx3 recording: %s", text)
        if len(self.problems) < MAX_LISTED:
            self.problems.append(text)

    def report(self) -> dict[str, Any]:
        return {
            "path": "schedule",
            "ring": {
                "base_address": self._base,
                "frame_bytes": self._frame_bytes,
                "capacity_frames": self._capacity,
                "fullest_at_a_drain": self.max_fill,
                "wraps": self.ring_wraps,
            },
            "drains": self.drains,
            "rearms": self.rearms,
            "overflows": self.overflows,
            "vendor_underflow_flags": self.vendor_underflows,
            "problems": self.problems,
            **self.continuity.summary(),
        }
