"""Reading EyeLink recordings: the ASC text form, and getting there from EDF.

The tracker writes a binary ``.edf`` on its Host PC. SR Research's
``edf2asc`` converts it to text; nothing else can read the binary, and
alhazen does not try. Two things this module does:

- find ``edf2asc`` and convert, with an error that says what to install if it
  is missing rather than a bare "command not found";
- parse the resulting text into samples, messages and the tracker's own
  saccade and blink events.

A ``.asc`` sitting beside the ``.edf`` is used as-is. Re-converting a file
someone already converted wastes minutes per session and can silently differ
if their converter had different flags.

**Float time.** ``edf2asc`` writes sample times as whole milliseconds unless
asked otherwise, and a 2000 Hz recording has two samples in each: converted
that way, every pair shares a stamp and half a millisecond of every latency
is gone. ``ensure_asc`` therefore converts with ``-ftime``. An ASC that was
converted without it is still read, with ``float_time`` False and, at a rate
above 1000 Hz, a warning; the saccade analysis measures no trial in such a
block.

**What is kept.** Every eye the file recorded (``eye_samples``), the
coordinate type its samples are in (``coordinates``: gaze, HREF or raw pupil,
from the ``SAMPLES`` line), what its pupil column measures (``pupil_units``:
area or diameter, from the ``PUPIL`` line), its sample rate, and the
``ESACC`` and ``EBLINK`` events of the tracker's own parser. Nothing here
converts between coordinate types or pupil units: they are reported so that
an analysis does not have to assume them.

**Recording blocks.** The tracker starts a new block every time recording
starts (each trial, usually), and a long session can change eye, rate or
coordinates between two of them, at a recalibration say. Such a file is read
like any other. What each block is goes in ``blocks``, one row a block, and
``sample_block`` says which block every sample is in; the recording's own
``eyes``, ``coordinates``, ``pupil_units`` and ``sample_rate_hz`` are the
first block's, and ``uniform`` says whether every block agrees with it.
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from alhazen.analysis.io.drift import correction_at, correction_timeline
from alhazen.devices.eyetracker.messages import split_tag
from alhazen.errors import DataError

log = logging.getLogger(__name__)

# EyeLink writes MISSING_DATA coordinates for a blink; the ASC form writes
# a dot. Either way it is "no eye", not a position at the origin.
# A sample line's time: whole or fractional milliseconds (``-ftime``),
# digits only. Not an exponent form (``1.2345e+02``): those are the numbers
# of a calibration's coefficient lines.
SAMPLE_TIME = re.compile(r"\d+(\.\d+)?")

MISSING_MARKERS = {".", "-32768", "-32768.0"}

SACCADE_COLUMNS = (
    "eye",
    "start_ms",
    "end_ms",
    "duration_ms",
    "start_x",
    "start_y",
    "end_x",
    "end_y",
    "amplitude_deg",
    "peak_velocity_deg_s",
)
BLINK_COLUMNS = ("eye", "start_ms", "end_ms", "duration_ms")
EVENT_TIME_COLUMNS = (
    "trial_index",
    "event_index",
    "t_ms",
    "t_message_ms",
    "offset_ms",
    "time_base",
)
BLOCK_COLUMNS = (
    "block",
    "start_ms",
    "end_ms",
    "first_sample",
    "n_samples",
    "eyes",
    "coordinates",
    "pupil_units",
    "sample_rate_hz",
    "float_time",
)
_EYE_NAMES = {"L": "left", "R": "right"}


@dataclass
class EyeSamples:
    """One eye's samples, each array as long as the recording's ``times_ms``.

    Positions are in the recording's ``coordinates`` (screen px for gaze),
    NaN where the eye was not seen; ``pupil`` is in its ``pupil_units``.
    """

    x: np.ndarray
    y: np.ndarray
    pupil: np.ndarray


def _empty(columns: tuple[str, ...]) -> pd.DataFrame:
    return pd.DataFrame(columns=list(columns))


@dataclass
class CorrectedGaze:
    """A recording's gaze with the session's drift corrections applied
    (``EyeLinkRecording.drift_corrected``), each array as long as the
    recording's ``times_ms``.

    ``x``/``y`` are what the session acted on, in the EDF's screen pixels
    (y down); ``x_raw``/``y_raw`` what the EDF holds; ``offset_x_px``/
    ``offset_y_px`` what was added on each row, in those same pixels, so
    ``x == x_raw + offset_x_px``. ``timeline`` is the corrections
    (analysis/io/drift.py) with ``t_ms``, each one's time on the tracker
    clock.
    """

    times_ms: np.ndarray
    x: np.ndarray
    y: np.ndarray
    x_raw: np.ndarray
    y_raw: np.ndarray
    offset_x_px: np.ndarray
    offset_y_px: np.ndarray
    timeline: pd.DataFrame


@dataclass
class EyeLinkRecording:
    """One recording's samples and messages, on the tracker's own clock.

    ``gaze_x``, ``gaze_y`` and ``pupil`` are the first eye the file recorded
    (the left eye of a binocular recording; block by block, where blocks
    differ), as they were when this reader kept one eye; ``eye_samples``
    holds every eye by name, NaN in a block that did not record it.

    ``blocks`` has one row per recording block: ``block`` (from 0),
    ``start_ms`` and ``end_ms`` (its first and last sample, tracker clock),
    ``first_sample`` and ``n_samples`` (its rows of the sample arrays),
    ``eyes`` (``"left"``, ``"right"`` or ``"left+right"``), ``coordinates``,
    ``pupil_units``, ``sample_rate_hz`` and ``float_time``. ``sample_block``
    is each sample's ``block``, so the table joins to the samples by index
    and to a trial by its times (``blocks_between``).

    ``saccades`` and ``blinks`` are the tracker's own parser events, one row
    per ``ESACC``/``EBLINK`` line, times on the tracker clock in ms. A
    saccade's amplitude and peak velocity are the parser's figures, in
    degrees and degrees a second. The parser wraps a blink in a saccade: a
    saccade whose span holds a blink is the eyelid, not an eye movement.
    """

    times_ms: np.ndarray  # tracker clock, milliseconds
    gaze_x: np.ndarray  # screen px; NaN where the eye was not seen
    gaze_y: np.ndarray
    pupil: np.ndarray
    messages: list[tuple[float, str]]  # (tracker ms, text)
    # The eyes recorded, in the file's column order; ("unknown",) for an ASC
    # with no SAMPLES line to say.
    eyes: tuple[str, ...] = ()
    eye_samples: dict[str, EyeSamples] = field(default_factory=dict)
    coordinates: str | None = None  # "gaze", "href" or "pupil"; None if not stated
    pupil_units: str | None = None  # "area" or "diameter"; None if not stated
    sample_rate_hz: float | None = None  # as the file's SAMPLES line states it
    # Whether sample times carry fractions of a millisecond (edf2asc -ftime).
    float_time: bool = False
    saccades: pd.DataFrame = field(default_factory=lambda: _empty(SACCADE_COLUMNS))
    blinks: pd.DataFrame = field(default_factory=lambda: _empty(BLINK_COLUMNS))
    blocks: pd.DataFrame = field(default_factory=lambda: _empty(BLOCK_COLUMNS))
    sample_block: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=int))

    @property
    def n_samples(self) -> int:
        return int(self.times_ms.size)

    @property
    def uniform(self) -> bool:
        """Whether every block records the same eyes, in the same
        coordinates and pupil units, at the same rate."""
        described = self.blocks[["eyes", "coordinates", "pupil_units", "sample_rate_hz"]]
        return len(described.drop_duplicates()) <= 1

    def blocks_between(self, t0_ms: float, t1_ms: float) -> pd.DataFrame:
        """The blocks with a sample in ``t0_ms <= t < t1_ms``: the blocks a
        trial spans."""
        inside = (self.blocks["end_ms"] >= t0_ms) & (self.blocks["start_ms"] < t1_ms)
        return self.blocks[inside]

    def message_times(self, text: str) -> list[float]:
        """Tracker-clock times of every message with exactly this text: when
        each was written, not when the event it reports happened
        (``event_times``). A message's tag is not part of its text."""
        return [time for time, message in self.messages if split_tag(message)[0] == text]

    def messages_starting(self, prefix: str) -> list[tuple[float, str]]:
        """Every message beginning with ``prefix`` — how ``TRIALID 7`` and
        friends are found without hardcoding the number."""
        return [(time, message) for time, message in self.messages if message.startswith(prefix)]

    def drift_corrected(self, events: pd.DataFrame, eye: str | None = None) -> CorrectedGaze:
        """This recording's gaze as the session acted on it: the EDF's
        positions plus the drift correction in force at each sample.

        The EDF holds what the Host PC reported; the session's own drift
        corrections (devices/eyetracker/procedures.py) are in the run's
        events table, ``events`` (``load_run(...).events``), on the session
        clock. Each change is placed on the tracker clock by the message
        its event wrote into the EDF (``drift_correction``, ``calibration``;
        ``event_times``), the k-th event to the k-th message, less the time
        between the correction taking effect and its event. A run whose
        messages and events do not pair off (a ``message_map`` that renames
        them, a message lost with the link) is refused rather than guessed
        at. ``gaze_x``/``gaze_y`` stay the EDF's own.

        ``eye`` names one of ``eye_samples``; left out, it is the first eye
        (``gaze_x``/``gaze_y``). The correction was measured on the eye the
        session tracked online, and is the caller's to apply to that eye.
        """
        if self.coordinates not in (None, "gaze"):
            raise DataError(
                f"drift corrections are offsets in screen pixels; this recording's samples "
                f"are in {self.coordinates!r} coordinates"
            )
        if eye is None:
            x_raw, y_raw = self.gaze_x, self.gaze_y
        elif eye in self.eye_samples:
            x_raw, y_raw = self.eye_samples[eye].x, self.eye_samples[eye].y
        else:
            raise DataError(f"this recording has no {eye!r} eye (it has {list(self.eye_samples)})")
        timeline = correction_timeline(events).copy()
        t_ms = np.full(len(timeline), np.nan)
        for name in ("DRIFT_CORRECTION", "CALIBRATION"):
            rows = np.flatnonzero(timeline["event"].to_numpy() == name)
            if not len(rows):
                continue
            written = self.event_times(name)["t_ms"].to_numpy(dtype=float)
            n_events = int((events["event"] == name).sum())
            if len(written) != n_events:
                raise DataError(
                    f"the run has {n_events} {name} event(s) and the EDF {len(written)} "
                    f"message(s) for them: the drift corrections cannot be placed on the "
                    f"tracker clock"
                )
            ordinal = timeline["ordinal"].to_numpy(dtype=int)[rows]
            lead_s = (timeline["t_event"] - timeline["t"]).to_numpy(dtype=float)[rows]
            t_ms[rows] = written[ordinal] - lead_s * 1000.0
        timeline["t_ms"] = t_ms
        timeline = timeline.sort_values("t_ms", kind="stable", ignore_index=True)
        dx, dy = correction_at(timeline.assign(t=timeline["t_ms"]), self.times_ms)
        # The session's frame is y up, the EDF's pixels y down.
        offset_x, offset_y = dx, -dy
        return CorrectedGaze(
            times_ms=self.times_ms,
            x=x_raw + offset_x,
            y=y_raw + offset_y,
            x_raw=x_raw,
            y_raw=y_raw,
            offset_x_px=offset_x,
            offset_y_px=offset_y,
            timeline=timeline,
        )

    def event_times(self, event: str) -> pd.DataFrame:
        """When one task event happened, on the tracker clock, one row per
        message whose text is the event's (its name lowercased, as the
        message subscriber writes it, or the name as given).

        ``t_ms`` is the event's own time — the flip's, for an event queued
        on a flip — where the message carries a tag
        (devices/eyetracker/messages.py): the message's time less the offset
        the tag states, with ``time_base`` ``"event"``. A message without a
        tag has only the time it was written, later than the event by an
        amount nobody recorded: ``t_ms`` is then that time and ``time_base``
        is ``"message"``. ``t_message_ms`` is the message's time either way;
        ``trial_index`` and ``event_index`` come from the tag and are
        missing without one.

        The offset was read on the session clock before the message was
        sent, and the tracker stamped the message on arrival: the link's
        delay between the two is not in it.
        """
        wanted = {event, event.lower()}
        rows = []
        for time_ms, message in self.messages:
            text, tag = split_tag(message)
            if text not in wanted:
                continue
            if tag is None:
                rows.append((pd.NA, pd.NA, time_ms, time_ms, np.nan, "message"))
            else:
                rows.append(
                    (
                        tag.trial_index,
                        tag.event_index,
                        time_ms - tag.offset_ms,
                        time_ms,
                        tag.offset_ms,
                        "event",
                    )
                )
        frame = pd.DataFrame(rows, columns=list(EVENT_TIME_COLUMNS))
        return frame.astype({"trial_index": "Int64", "event_index": "Int64"})


def ensure_asc(edf_path: Path | str, force: bool = False) -> Path:
    """The ASC form of an EDF, converting only if needed.

    Raises with the actual remedy when the converter is missing: ``edf2asc``
    ships with SR Research's EyeLink Developer's Kit, and nobody guesses that
    from "No such file or directory".
    """
    edf_path = Path(edf_path)
    asc_path = edf_path.with_suffix(".asc")
    if asc_path.exists() and not force:
        log.info("using the existing %s rather than re-converting", asc_path.name)
        return asc_path
    if not edf_path.exists():
        raise DataError(f"EDF not found: {edf_path}")

    converter = shutil.which("edf2asc")
    if converter is None:
        raise DataError(
            f"edf2asc is not on PATH, so {edf_path.name} cannot be converted. It ships "
            f"with SR Research's EyeLink Developer's Kit (the same install that provides "
            f"pylink). If someone has already converted this recording, put the .asc "
            f"beside the .edf and it will be used as it is."
        )
    log.info("converting %s with %s", edf_path.name, converter)
    result = subprocess.run(
        # -y: overwrite; -ftime: sample times with their fractions of a
        # millisecond, which a recording above 1000 Hz needs (module docstring).
        [converter, "-y", "-ftime", str(edf_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0 or not asc_path.exists():
        raise DataError(
            f"edf2asc failed on {edf_path.name} (exit {result.returncode}): "
            f"{result.stderr.strip() or result.stdout.strip()}"
        )
    return asc_path


def read_asc(asc_path: Path | str) -> EyeLinkRecording:
    """Parse an ASC file into samples, messages and the tracker's events.

    ASC is line-oriented: ``MSG <time> <text>`` for a message, a sample line
    starting with a number, and the tracker's own parse as ``ESACC`` and
    ``EBLINK`` lines. The ``SAMPLES`` line that opens each recording block
    says which eyes the sample lines hold, in what coordinates and at what
    rate, and ``PUPIL`` what the pupil column measures. A sample line is
    ``time x y pupil`` for one eye and ``time xl yl pl xr yr pr`` for two,
    with whatever flags the converter was asked for after them.

    Sample lines are read only inside a recording block, between its
    ``START`` and its ``END``, in a file that has ``START`` lines. Between
    blocks the tracker writes other lines that start with a number: the
    coefficients that follow a calibration's ``!CAL`` messages. Those are
    not samples, and neither is any line whose first field is not a plain
    decimal time. A file with no ``START`` line at all (a hand-cut one) is
    read as before, every numeric line a sample.

    Blocks may differ (the module docstring): each sample line is read by
    its own block's ``SAMPLES`` line. An ASC with no ``SAMPLES`` line (a
    hand-cut file) is read as one eye of unknown name, as this reader always
    read it.
    """
    asc_path = Path(asc_path)
    if not asc_path.exists():
        raise DataError(f"ASC file not found: {asc_path}")

    times: list[float] = []
    sample_block: list[int] = []
    # Each sample's values by eye slot: the first eye of its block, then the
    # second. Which eye a slot is depends on the block.
    slots: list[list[list[float]]] = [[], []]
    messages: list[tuple[float, str]] = []
    saccades: list[tuple] = []
    blinks: list[tuple] = []
    # One dict per block that has a sample; `layout` is the block being read.
    blocks: list[dict] = []
    layout: dict = {"eyes": ("unknown",), "coordinates": None, "sample_rate_hz": None}
    pupil_units: str | None = None
    opened = False  # whether `layout` has a row in `blocks` yet
    nan = float("nan")

    lines = asc_path.read_text(errors="replace", encoding="utf-8").splitlines()
    # Whether a recording block is open. A file with no START line has no
    # blocks to tell apart, and is all one.
    recording = not any(line.startswith("START") for line in lines)

    for line in lines:
        if line.startswith("MSG"):
            parts = line.split(maxsplit=2)
            if len(parts) >= 3:
                try:
                    messages.append((float(parts[1]), parts[2].strip()))
                except ValueError:
                    # A malformed MSG line is skipped rather than fatal: an
                    # ASC often ends mid-line if the recording was stopped
                    # abruptly, and one unusable line is not a reason to
                    # refuse a session's eye data.
                    log.debug("skipping unparseable message line: %r", line[:80])
            continue
        fields = line.split()
        if not fields:
            continue
        keyword = fields[0]
        if not keyword[0].isdigit():
            if keyword == "SAMPLES":
                eyes, coordinates, rate_hz = _samples_line(fields, asc_path)
                layout = {"eyes": eyes, "coordinates": coordinates, "sample_rate_hz": rate_hz}
                opened = False
            elif keyword == "START":
                # A block's own lines follow; a block with no SAMPLES line
                # of its own keeps the layout of the one before.
                opened = False
                recording = True
            elif keyword == "END":
                recording = False
            elif keyword == "PUPIL" and len(fields) > 1:
                pupil_units = fields[1].lower()
            elif keyword == "ESACC":
                event = _event_row(fields, 9)
                if event is not None:
                    saccades.append(event)
            elif keyword == "EBLINK":
                event = _event_row(fields, 3)
                if event is not None:
                    blinks.append(event)
            continue
        if not recording or SAMPLE_TIME.fullmatch(keyword) is None:
            continue
        time_ms = float(keyword)
        n_eyes = len(layout["eyes"])
        if len(fields) < 1 + 3 * n_eyes:
            continue
        if not opened:
            opened = True
            blocks.append(
                {
                    **layout,
                    "block": len(blocks),
                    "pupil_units": pupil_units,
                    "first_sample": len(times),
                    "float_time": False,
                }
            )
        block = blocks[-1]
        block["float_time"] = block["float_time"] or "." in keyword
        times.append(time_ms)
        sample_block.append(block["block"])
        for index in range(2):
            slots[index].append(
                [_coordinate(value) for value in fields[1 + 3 * index : 4 + 3 * index]]
                if index < n_eyes
                else [nan, nan, nan]
            )

    times_ms = np.asarray(times, dtype=float)
    block_of = np.asarray(sample_block, dtype=int)
    by_slot = [np.asarray(values, dtype=float).reshape(-1, 3) for values in slots]
    names = tuple(dict.fromkeys(name for block in blocks for name in block["eyes"])) or ("unknown",)
    values_by_eye = {name: np.full((times_ms.size, 3), nan) for name in names}
    for number, block in enumerate(blocks):
        rows = block_of == number
        block["n_samples"] = int(rows.sum())
        block["start_ms"] = float(times_ms[rows][0])
        block["end_ms"] = float(times_ms[rows][-1])
        for index, name in enumerate(block["eyes"]):
            values_by_eye[name][rows] = by_slot[index][rows]
        rate = block["sample_rate_hz"]
        if rate is not None and rate > 1000.0 and not block["float_time"]:
            log.warning(
                "%s: block %d was recorded at %g Hz and converted with whole-millisecond "
                "sample times: samples share a time stamp, and no time in it is better than "
                "a millisecond. Convert the EDF again with edf2asc -ftime "
                "(ensure_asc(edf, force=True))",
                asc_path.name,
                number,
                rate,
            )
        block["eyes"] = "+".join(block["eyes"])
    eye_samples = {
        name: EyeSamples(x=values[:, 0], y=values[:, 1], pupil=values[:, 2])
        for name, values in values_by_eye.items()
    }
    first = blocks[0] if blocks else {**layout, "eyes": "+".join(layout["eyes"])}

    log.info(
        "%s: %d samples in %d block(s), %d messages",
        asc_path.name,
        len(times),
        len(blocks),
        len(messages),
    )
    return EyeLinkRecording(
        times_ms=times_ms,
        # The first eye of each sample's own block, as this reader always
        # took the first three fields of a sample line.
        gaze_x=by_slot[0][:, 0],
        gaze_y=by_slot[0][:, 1],
        pupil=by_slot[0][:, 2],
        messages=messages,
        eyes=tuple(first["eyes"].split("+")),
        eye_samples=eye_samples,
        coordinates=first["coordinates"],
        pupil_units=first.get("pupil_units", pupil_units),
        sample_rate_hz=first["sample_rate_hz"],
        float_time=any(block["float_time"] for block in blocks),
        saccades=pd.DataFrame(saccades, columns=list(SACCADE_COLUMNS)),
        blinks=pd.DataFrame(blinks, columns=list(BLINK_COLUMNS)),
        blocks=pd.DataFrame(blocks, columns=list(BLOCK_COLUMNS)),
        sample_block=block_of,
    )


def _samples_line(
    fields: list[str], asc_path: Path
) -> tuple[tuple[str, ...], str | None, float | None]:
    """``SAMPLES GAZE LEFT RIGHT RATE 1000.00 ...`` as the eyes it names (in
    column order: left first), the coordinate type and the rate."""
    words = [word.upper() for word in fields[1:]]
    eyes = tuple(name.lower() for name in ("LEFT", "RIGHT") if name in words)
    if not eyes:
        raise DataError(
            f"{asc_path.name}: its SAMPLES line names no eye ({' '.join(fields)!r}), so its "
            "sample columns cannot be told apart"
        )
    coordinates = next((w.lower() for w in words if w in ("GAZE", "HREF", "PUPIL")), None)
    rate = None
    if "RATE" in words and words.index("RATE") + 1 < len(words):
        try:
            rate = float(words[words.index("RATE") + 1])
        except ValueError:
            rate = None
    return eyes, coordinates, rate


def _event_row(fields: list[str], n_values: int) -> tuple | None:
    """An ``ESACC``/``EBLINK`` line as ``(eye, value, ...)``, None for one
    that is cut short or names no eye."""
    if len(fields) < 2 + n_values or fields[1] not in _EYE_NAMES:
        return None
    return (_EYE_NAMES[fields[1]], *(_coordinate(value) for value in fields[2 : 2 + n_values]))


def _coordinate(field: str) -> float:
    """One sample field as a number, with "no eye" as NaN.

    NaN rather than 0.0 or the raw sentinel: every downstream mean, min and
    plot then treats a blink as missing, which it is — a zero would be a
    position at the screen's centre, and a -32768 a position off the planet.
    """
    if field in MISSING_MARKERS:
        return float("nan")
    try:
        return float(field)
    except ValueError:
        return float("nan")
