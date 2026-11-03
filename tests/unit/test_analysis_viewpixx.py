"""The ViewPixx (TRACKPixx3) reader: the device's own header, the clock fit,
and what a blink becomes.

Two kinds of fixture, on purpose. ``RunBuilder`` writes synthetic recordings
with the DEVICE's header (``REAL_HEADER``, verbatim) and injected clock
parameters, so a test can say what should come out. ``tests/fixtures/
trackpixx3/`` holds the first forty rows and every message of a real
recording made on the rig — the only TRACKPixx3 data that exists here — so
the reader is also held to a file the device actually wrote, whitespace,
typo and all. The reader used to pass every synthetic test and fail on the
real file, because the fixtures wrote the names the reader wanted.

``RunBuilder`` writes each eye under the file's own name for it and marks its
trials the way the backend has since 2.2.1 (``EYE_USED left file:Left``);
``pre_2_2_1_mark=True`` writes the mark of the backend before it
(``EYE_USED left``), which named VPixx's eyes the other way round. The real
fixture is such a run.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from alhazen.analysis.io import viewpixx
from alhazen.analysis.io.viewpixx import (
    DEFAULT_COLUMNS,
    REAL_HEADER,
    BinocularRecording,
    ClockFit,
    event_times,
    file_columns,
    fit_clock,
    read_run,
    read_run_binocular,
)
from alhazen.config.models import MonitorConfig
from alhazen.devices.eyetracker.viewpixx import select_eye
from alhazen.display.screen import Screen
from alhazen.errors import DataError

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "trackpixx3"

SAMPLE_HZ = 2000.0
# The geometry the snapshot below implies, through the framework's own
# conversion, so the test and the reader cannot disagree about a degree.
PX_PER_DEG = Screen.from_monitor(
    MonitorConfig(
        width_px=1920, height_px=1080, width_cm=52.1, distance_cm=57.0, refresh_rate_hz=120.0
    )
).px_per_deg
# The device clock runs slightly fast and started earlier than the session's.
DEVICE_RATE_ERROR = 1.0 + 2e-5
DEVICE_OFFSET_S = 7000.0

# The EYE_USED mark the TRACKPixx3 backend writes from 2.2.1 on, spelled out
# here rather than taken from its writer, so the reader is held to the format;
# the backend's own tests hold the writer to the same strings.
MARK_2_2_1 = {
    "left": "EYE_USED left file:Left",
    "right": "EYE_USED right file:Right",
    "average": "EYE_USED average file:Left+Right",
}


def write_snapshot(run_dir: Path) -> None:
    (run_dir / "config_snapshot.yaml").write_text(
        yaml.safe_dump(
            {
                "config": {
                    "rig": {
                        "monitor": {
                            "width_px": 1920,
                            "height_px": 1080,
                            "width_cm": 52.1,
                            "distance_cm": 57.0,
                            "refresh_rate_hz": 120.0,
                        }
                    }
                }
            }
        )
    )


class RunBuilder:
    """A synthetic ViewPixx run: trials of samples at 2000 Hz, with the
    messages the backend would have written, in the device's own header."""

    def __init__(self, run_dir: Path, eye: str = "left", pre_2_2_1_mark: bool = False) -> None:
        self.run_dir = run_dir
        self.eye = eye
        # The mark the backend writes at every trial's start (module docstring).
        self.eye_mark = f"EYE_USED {eye}" if pre_2_2_1_mark else MARK_2_2_1[eye]
        self.samples: list[dict[str, float]] = []
        self.messages: list[tuple[float, float, str]] = []
        self.t = 1.0  # session seconds
        self.trial = 0

    def device_time(self, t_session: float) -> float:
        return t_session / DEVICE_RATE_ERROR + DEVICE_OFFSET_S

    def mark(self, text: str) -> None:
        self.messages.append((self.device_time(self.t), self.t, text))

    def trial_of(
        self,
        duration_s: float = 0.5,
        gaze_px: tuple[float, float] = (0.0, 0.0),
        blink_s: tuple[float, float] | None = None,
        lost_s: tuple[float, float] | None = None,
        end_mark: bool = True,
        eye_lost_s: dict[str, tuple[float, float]] | None = None,
        eye_offset_px: dict[str, float] | None = None,
        mark_eye_used: bool = True,
    ) -> None:
        """One trial of samples.

        ``lost_s`` loses both eyes together, which is a blink. ``eye_lost_s``
        loses them separately — ``{"left": (0.1, 0.2)}`` — which is the case
        a binocular reader has to represent and a monocular one cannot see.
        ``eye_offset_px`` shifts one eye's x, so the two eyes differ by a
        known amount and vergence is a number a test can predict.
        """
        self.trial += 1
        self.mark(f"TRIAL {self.trial} attempt 1")
        if mark_eye_used:
            self.mark(self.eye_mark)
        self.mark("trial_start")
        start = self.t
        n = int(duration_s * SAMPLE_HZ)
        eye_lost_s = eye_lost_s or {}
        offsets = {"left": 0.0, "right": 10.0, **(eye_offset_px or {})}
        for index in range(n):
            t = start + index / SAMPLE_HZ
            since = t - start
            blink = 0.0
            if blink_s is not None and blink_s[0] <= since < blink_s[1]:
                blink = 1.0  # the device's flag, position still a number

            def position(eye: str, since: float = since) -> tuple[float, float]:
                x, y = gaze_px
                x = x + offsets[eye]
                window = eye_lost_s.get(eye)
                both = lost_s is not None and lost_s[0] <= since < lost_s[1]
                one = window is not None and window[0] <= since < window[1]
                if both or one:
                    return 9000.0, 9000.0  # the device's lost sentinel
                return x, y

            left_x, left_y = position("left")
            right_x, right_y = position("right")
            self.samples.append(
                {
                    "Timestamp": self.device_time(t),
                    "\tLeft Screen X": left_x,
                    " Left Screen Y": left_y,
                    " Right Screen X": right_x,
                    " Right Screen Y": right_y,
                    " Left Blink": blink,
                    " Right Blink": blink,
                    " Left Pupil Diameter": 3.0,
                    " Right Pupil Diameter": 4.0,
                }
            )
            if index == n // 4:
                self.t = t
                self.mark("stim_on")
        self.t = start + duration_s
        if end_mark:
            self.mark("trial_end")
        self.t += 0.3  # inter-trial gap

    def write(self, header: tuple[str, ...] = REAL_HEADER) -> Path:
        base = self.run_dir / "sub-x01_ses-001_run-01_task-demo_20260101"
        frame = pd.DataFrame(self.samples)
        for column in header:
            if column not in frame:
                frame[column] = np.nan
        frame[list(header)].to_csv(f"{base}_gaze.csv", index=False)
        pd.DataFrame(self.messages, columns=["device_time_s", "session_time_s", "message"]).to_csv(
            f"{base}_gaze-messages.csv", index=False
        )
        write_snapshot(self.run_dir)
        return self.run_dir


@pytest.fixture
def simple_run(tmp_path):
    builder = RunBuilder(tmp_path)
    builder.trial_of(gaze_px=(0.0, 0.0))
    builder.trial_of(gaze_px=(PX_PER_DEG * 4.0, -PX_PER_DEG * 2.0))
    builder.trial_of(gaze_px=(0.0, 0.0))
    return builder.write()


# ----------------------------------------------------------------------
# The device's own header
# ----------------------------------------------------------------------


class TestTheRealHeader:
    def test_default_columns_resolve_against_the_captured_header(self):
        frame = pd.DataFrame(columns=list(REAL_HEADER))
        resolved = viewpixx._resolve_columns(frame, DEFAULT_COLUMNS, Path("real_header"))

        assert set(resolved) == set(DEFAULT_COLUMNS)
        # Resolved to the device's own spelling, whitespace included: the
        # header is ", "-separated, so the names carry it.
        assert resolved["device_time_s"] == "Timestamp"
        assert resolved["left_x_px"] == "\tLeft Screen X"
        assert resolved["left_y_px"] == " Left Screen Y"
        assert resolved["right_x_px"] == " Right Screen X"
        assert resolved["right_y_px"] == " Right Screen Y"

    def test_the_constant_matches_the_file_the_device_wrote(self):
        """REAL_HEADER is a claim about the device; the fixture is the evidence."""
        header = pd.read_csv(next(FIXTURES.glob("*_gaze.csv"))).columns.tolist()
        assert tuple(header) == REAL_HEADER
        assert " Right Fixaion" in header  # VPixx's typo, matched as written

    def test_the_real_recording_is_read(self, tmp_path):
        """Forty rows and eleven marks of a recording made with no calibration
        on the device: every position NaN, every blink flag set. It must read
        — as forty rows of gap, on the session clock, at 2000 Hz."""
        for path in FIXTURES.glob("*.csv"):
            shutil.copy(path, tmp_path / path.name)
        write_snapshot(tmp_path)

        recording = read_run(tmp_path)

        assert len(recording.samples) == 40
        assert not recording.samples["tracked"].any()
        assert recording.samples["x_dva"].isna().all()
        assert recording.samples["t_session"].is_monotonic_increasing
        assert recording.sample_rate_hz == pytest.approx(SAMPLE_HZ, rel=1e-3)
        # Recorded on 2026-09-01, before 2.2.1: its "EYE_USED left" has no
        # file: word, and that backend's left was the file's Right columns.
        assert recording.eye == "right"
        assert recording.fit.n_marks == 11
        # Two real clocks that ran together: the fit is tighter than a sample.
        assert recording.fit.max_residual_s < 0.5 / SAMPLE_HZ
        spans = recording.trial_spans()
        assert spans["trial_index"].tolist() == [1, 2]
        assert spans["t_end"].tolist() == pytest.approx([3.8785860000061803, 5.994467799959239])


# ----------------------------------------------------------------------
# Which eye is which: a run's EYE_USED mark against the file's columns
# ----------------------------------------------------------------------

# One recording's two sides, set column by column in the device's own names.
# Each side gets its own position, blink rows and pupil, so a read that took
# an eye's blink or pupil from another side than its position cannot pass.
LEFT_COLUMNS_DEG, RIGHT_COLUMNS_DEG = (-5.0, 2.0), (3.0, -1.0)
LEFT_BLINK_ROWS, RIGHT_BLINK_ROWS = range(300, 400), range(100, 150)
LEFT_PUPIL, RIGHT_PUPIL = 2.0, 5.0
# What read_run should return for each side it reads: position, lost rows, pupil.
EXPECTED = {
    "left": (LEFT_COLUMNS_DEG, [*LEFT_BLINK_ROWS], LEFT_PUPIL),
    "right": (RIGHT_COLUMNS_DEG, [*RIGHT_BLINK_ROWS], RIGHT_PUPIL),
    "average": (
        tuple((a + b) / 2 for a, b in zip(LEFT_COLUMNS_DEG, RIGHT_COLUMNS_DEG, strict=True)),
        sorted([*LEFT_BLINK_ROWS, *RIGHT_BLINK_ROWS]),
        (LEFT_PUPIL + RIGHT_PUPIL) / 2,
    ),
}


def write_two_sided_run(run_dir: Path, eye_mark: str) -> Path:
    """A 0.25 s run (500 samples) whose trial is marked ``eye_mark`` and
    whose per-eye columns are set by the device's own names, one value per
    side, so these tests do not depend on how RunBuilder fills them."""
    builder = RunBuilder(run_dir)
    builder.eye_mark = eye_mark
    builder.trial_of(duration_s=0.25)
    run = builder.write()
    path = next(run.glob("*_gaze.csv"))
    frame = pd.read_csv(path)
    rows = range(len(frame))
    frame["\tLeft Screen X"] = LEFT_COLUMNS_DEG[0] * PX_PER_DEG
    frame[" Left Screen Y"] = LEFT_COLUMNS_DEG[1] * PX_PER_DEG
    frame[" Right Screen X"] = RIGHT_COLUMNS_DEG[0] * PX_PER_DEG
    frame[" Right Screen Y"] = RIGHT_COLUMNS_DEG[1] * PX_PER_DEG
    frame[" Left Pupil Diameter"] = LEFT_PUPIL
    frame[" Right Pupil Diameter"] = RIGHT_PUPIL
    frame[" Left Blink"] = [1.0 if row in LEFT_BLINK_ROWS else 0.0 for row in rows]
    frame[" Right Blink"] = [1.0 if row in RIGHT_BLINK_ROWS else 0.0 for row in rows]
    frame.to_csv(path, index=False)
    return run


def assert_read_side(recording, side: str) -> None:
    """The recording holds exactly the given side of the file: its position,
    its own blink rows as the gaps, its own pupil."""
    (x, y), lost_rows, pupil = EXPECTED[side]
    samples = recording.samples
    tracked = samples[samples["tracked"]]
    assert np.flatnonzero(~samples["tracked"].to_numpy()).tolist() == lost_rows
    assert tracked["x_dva"].to_numpy() == pytest.approx(x)
    assert tracked["y_dva"].to_numpy() == pytest.approx(y)
    assert tracked["pupil"].to_numpy() == pytest.approx(pupil)


class TestWhichEyeIsWhich:
    """From 2.2.1 the backend names VPixx's eyes as VPixx does and says which
    columns in every mark; before it, its `left` was the file's Right
    columns. The reader has to get both kinds of run right."""

    @pytest.mark.parametrize("side", ["left", "right", "average"])
    def test_a_mark_from_2_2_1_on_is_read_as_it_says(self, tmp_path, side, caplog):
        import logging

        with caplog.at_level(logging.INFO, logger="alhazen.analysis.io.viewpixx"):
            recording = read_run(write_two_sided_run(tmp_path, MARK_2_2_1[side]))
        assert recording.eye == side
        assert_read_side(recording, side)
        assert not [r for r in caplog.records if "before alhazen 2.2.1" in r.getMessage()]

    @pytest.mark.parametrize(
        ("mark", "side"),
        [("EYE_USED left", "right"), ("EYE_USED right", "left"), ("EYE_USED average", "average")],
    )
    def test_a_mark_from_before_2_2_1_is_read_through_the_old_naming(
        self, tmp_path, mark, side, caplog
    ):
        """The amodal-averaging pilot's shape: `EYE_USED left`, no file:
        word, and the gaze the session tracked in the file's Right columns
        (its online gaze matches them to 0.049 deg, the Left ones to 1.46)."""
        import logging

        run = write_two_sided_run(tmp_path, mark)
        with caplog.at_level(logging.INFO, logger="alhazen.analysis.io.viewpixx"):
            recording = read_run(run)
        assert recording.eye == side
        assert_read_side(recording, side)
        said = [r for r in caplog.records if "before alhazen 2.2.1" in r.getMessage()]
        if side == "average":
            assert said == []  # both sides either way: nothing was translated
        else:
            # Once per read, although the mark is on every trial; INFO, since
            # nothing is wrong with the run, and naming the columns read.
            (note,) = said
            assert note.levelno == logging.INFO
            assert f"the file's {side.title()} columns" in note.getMessage()

    @pytest.mark.parametrize(
        ("mark", "live_eye"),
        [
            # A session before 2.2.1 with `eye: left` tracked the device's
            # first pair, which is the eye VPixx calls right...
            ("EYE_USED left", "right"),
            ("EYE_USED right", "left"),
            # ...and from 2.2.1 `eye: left` tracks the eye VPixx calls left.
            (MARK_2_2_1["left"], "left"),
            (MARK_2_2_1["right"], "right"),
            (MARK_2_2_1["average"], "average"),
        ],
    )
    def test_offline_returns_the_gaze_the_session_tracked_online(self, tmp_path, mark, live_eye):
        """The device reports right eye first and writes that pair under
        Right; `live_eye` is today's name for what the session read online.
        Offline, following the mark, must return that same gaze."""
        right_px = [value * PX_PER_DEG for value in RIGHT_COLUMNS_DEG]
        left_px = [value * PX_PER_DEG for value in LEFT_COLUMNS_DEG]
        online = select_eye([*right_px, *left_px], live_eye)  # the device's own order
        assert online is not None

        recording = read_run(write_two_sided_run(tmp_path, mark))
        tracked = recording.samples[recording.samples["tracked"]]
        assert tracked["x_dva"].to_numpy() == pytest.approx(online[0] / PX_PER_DEG)
        assert tracked["y_dva"].to_numpy() == pytest.approx(online[1] / PX_PER_DEG)

    def test_the_file_word_decides_whatever_the_eye_word_says(self, tmp_path):
        """A mark that names the columns is read as it names them."""
        recording = read_run(write_two_sided_run(tmp_path, "EYE_USED left file:Right"))
        assert recording.eye == "right"
        assert_read_side(recording, "right")

    @pytest.mark.parametrize("mark", ["EYE_USED left", MARK_2_2_1["right"]])
    def test_an_explicit_eye_is_the_files_own_side_always(self, tmp_path, mark):
        run = write_two_sided_run(tmp_path, mark)
        for side in ("left", "right", "average"):
            recording = read_run(run, eye=side)
            assert recording.eye == side
            assert_read_side(recording, side)

    @pytest.mark.parametrize("mark", ["EYE_USED left", MARK_2_2_1["left"], MARK_2_2_1["right"]])
    def test_binocular_columns_keep_the_files_names_whatever_the_mark(self, tmp_path, mark):
        """As in 2.2.0: `left_*` is the file's Left columns, so a vergence
        computed before 2.2.1 comes out the same after it."""
        samples = read_run_binocular(write_two_sided_run(tmp_path, mark)).samples
        for side, prefix in (("left", "left_"), ("right", "right_")):
            (x, y), lost_rows, pupil = EXPECTED[side]
            tracked = samples[samples[f"{prefix}tracked"]]
            assert np.flatnonzero(~samples[f"{prefix}tracked"].to_numpy()).tolist() == lost_rows
            assert tracked[f"{prefix}x_dva"].to_numpy() == pytest.approx(x)
            assert tracked[f"{prefix}y_dva"].to_numpy() == pytest.approx(y)
            assert tracked[f"{prefix}pupil"].to_numpy() == pytest.approx(pupil)

    def test_marks_of_both_kinds_in_one_run_are_refused(self, tmp_path):
        """`EYE_USED left` and `EYE_USED left file:Left` are different eyes."""
        builder = RunBuilder(tmp_path)
        builder.trial_of(duration_s=0.05)
        builder.eye_mark = "EYE_USED left"
        builder.trial_of(duration_s=0.05)
        with pytest.raises(DataError, match="changed mid-session"):
            read_run(builder.write())

    @pytest.mark.parametrize(
        "mark", ["EYE_USED", "EYE_USED sideways", "EYE_USED left file:Middle", "EYE_USED left Left"]
    )
    def test_a_mark_the_backend_could_not_have_written_is_refused(self, tmp_path, mark):
        with pytest.raises(DataError, match="could not have written") as error:
            read_run(write_two_sided_run(tmp_path, mark))
        assert "gaze-messages.csv" in str(error.value)
        # And a binocular read, which needs no mark, is not stopped by it.
        assert read_run_binocular(tmp_path).samples["left_tracked"].any()

    def test_file_columns_are_the_files_own_names(self):
        assert file_columns("left") == {
            "screen_x": "Left Screen X",
            "screen_y": "Left Screen Y",
            "pupil": "Left Pupil Diameter",
            "blink": "Left Blink",
            "fixation": "Left Fixation",
            "saccade": "Left Eye Saccade",
            "x_vector": "Left X Vector",
            "y_vector": "Left Y Vector",
        }
        assert file_columns("right") == {
            "screen_x": "Right Screen X",
            "screen_y": "Right Screen Y",
            "pupil": "Right Pupil Diameter",
            "blink": "Right Blink",
            "fixation": "Right Fixaion",  # VPixx's typo, as the device writes it
            "saccade": "Right Eye Saccade",
            "x_vector": "Right X Vector",
            "y_vector": "Right Y Vector",
        }

    def test_every_per_eye_column_the_device_writes_is_named_exactly_once(self):
        """Against the captured header, so a column cannot be missing — or
        named in a spelling the device does not use."""
        per_eye = sorted(
            name.strip() for name in REAL_HEADER if name.strip().startswith(("Left ", "Right "))
        )
        named = sorted([*file_columns("left").values(), *file_columns("right").values()])
        assert named == per_eye

    def test_the_readers_read_the_columns_file_columns_names(self):
        for side in ("left", "right"):
            named = file_columns(side)
            assert DEFAULT_COLUMNS[f"{side}_x_px"] == named["screen_x"]
            assert DEFAULT_COLUMNS[f"{side}_y_px"] == named["screen_y"]
            assert viewpixx.OPTIONAL_COLUMNS[f"{side}_blink"] == named["blink"]
            assert viewpixx.OPTIONAL_COLUMNS[f"{side}_pupil"] == named["pupil"]

    def test_file_columns_hands_out_a_copy(self):
        columns = file_columns("right")
        columns["saccade"] = "Left Eye Saccade"
        assert file_columns("right")["saccade"] == "Right Eye Saccade"

    @pytest.mark.parametrize("side", ["average", "both", "Left", ""])
    def test_file_columns_refuses_anything_but_a_side(self, side):
        with pytest.raises(DataError, match="'left' or 'right'"):
            file_columns(side)


# ----------------------------------------------------------------------
# Reading and clock alignment
# ----------------------------------------------------------------------


class TestReading:
    def test_the_clock_fit_recovers_the_injected_map(self, simple_run):
        recording = read_run(simple_run)
        assert recording.fit.slope == pytest.approx(DEVICE_RATE_ERROR, rel=1e-6)
        assert recording.fit.intercept == pytest.approx(
            -DEVICE_OFFSET_S * DEVICE_RATE_ERROR, abs=1e-3
        )
        assert recording.fit.max_residual_s < 1e-6
        assert recording.eye == "left"
        assert recording.gaze_frame == "centered_y_up"

    def test_positions_come_out_in_degrees_from_the_centre(self, simple_run):
        recording = read_run(simple_run)
        second = recording.trial_spans().iloc[1]
        samples = recording.between(second["t_start"], second["t_end"])
        assert samples["tracked"].all()
        assert samples["x_dva"].median() == pytest.approx(4.0, abs=1e-6)
        assert samples["y_dva"].median() == pytest.approx(-2.0, abs=1e-6)
        assert samples["pupil"].median() == pytest.approx(3.0)

    def test_a_screen_frame_recording_is_converted_to_the_centre(self, tmp_path):
        """A recording calibrated by a tool that handed the device top-left
        targets holds screen px, y down; said so, it lands in the same frame."""
        builder = RunBuilder(tmp_path)
        builder.trial_of(gaze_px=(960.0 + PX_PER_DEG * 4.0, 540.0 + PX_PER_DEG * 2.0))
        run = builder.write()
        recording = read_run(run, gaze_frame="screen_y_down")
        assert recording.samples["x_dva"].median() == pytest.approx(4.0, abs=1e-6)
        assert recording.samples["y_dva"].median() == pytest.approx(-2.0, abs=1e-6)
        with pytest.raises(DataError, match="gaze_frame must be"):
            read_run(run, gaze_frame="upside_down")  # type: ignore[arg-type]

    def test_gaze_that_is_mostly_off_the_panel_is_refused_as_the_wrong_frame(self, tmp_path):
        """Screen-frame samples read as centred sit half a panel away — and
        sit there together, so the cluster stays tight, the clock fit stays
        good, and nothing else here has any reason to complain. That is the
        whole danger, so it is checked rather than documented."""
        builder = RunBuilder(tmp_path)
        builder.trial_of(gaze_px=(1100.0, 700.0))  # a little right of and below centre, screen px
        run = builder.write()

        with pytest.raises(DataError, match="outside the .* panel") as error:
            read_run(run)
        assert "screen_y_down" in str(error.value)

        # Told what the recording is, it reads — and lands where it should.
        recording = read_run(run, gaze_frame="screen_y_down")
        assert recording.samples["x_dva"].median() == pytest.approx(140 / PX_PER_DEG, abs=1e-6)
        # And the check can be waived for gaze that really was off the panel.
        assert read_run(run, check_bounds=False).samples["tracked"].all()

    def test_a_little_gaze_off_the_panel_is_a_warning_not_a_refusal(self, tmp_path, caplog):
        """A subject does look away, and a calibration does extrapolate past
        the edges; neither is a reason to refuse a run."""
        import logging

        builder = RunBuilder(tmp_path)
        for _ in range(9):
            builder.trial_of(duration_s=0.05, gaze_px=(0.0, 0.0))
        builder.trial_of(duration_s=0.05, gaze_px=(1500.0, 0.0))  # off the panel's right edge
        run = builder.write()

        with caplog.at_level(logging.WARNING, logger="alhazen.analysis.io.viewpixx"):
            recording = read_run(run)

        assert len(recording.samples) == 1000  # ten trials of 0.05 s at 2000 Hz
        (warning,) = [r for r in caplog.records if "outside" in r.getMessage()]
        assert "10%" in warning.getMessage()

    def test_a_recording_with_no_tracked_gaze_says_nothing_about_the_frame(self, tmp_path):
        """The real fixture is exactly this: a run made with no calibration on
        the device, every sample NaN. It has no evidence to offer either way."""
        for path in FIXTURES.glob("*.csv"):
            shutil.copy(path, tmp_path / path.name)
        write_snapshot(tmp_path)
        assert not read_run(tmp_path).samples["tracked"].any()

    def test_a_drifting_clock_is_refused_rather_than_averaged_away(self):
        device = np.linspace(0, 100, 11)
        session = device + 0.002 * (device / 100) ** 2  # a curve, not a line
        messages = pd.DataFrame(
            {"device_time_s": device, "session_time_s": session, "message": "x"}
        )
        with pytest.raises(DataError, match="do not fit a straight line"):
            fit_clock(messages, tolerance_s=0.0002)

    def _marks(self, n: int = 198, late: dict[int, float] | None = None) -> pd.DataFrame:
        """n marks from two clocks that agree to the microsecond, with the
        named ones stamped late on the session side — a scheduler blocking
        between the two clock reads, which is one-sided by nature."""
        device = 7000.0 + np.arange(n) * 0.25
        session = device * DEVICE_RATE_ERROR - 7000.0 * DEVICE_RATE_ERROR + 1.0
        session = session + np.random.default_rng(0).normal(0.0, 0.00005, n)
        for index, delay in (late or {}).items():
            session[index] += delay
        return pd.DataFrame(
            {
                "device_time_s": device,
                "session_time_s": session,
                "message": [f"TRIAL {i + 1} attempt 1" for i in range(n)],
            }
        )

    def test_one_late_mark_is_dropped_and_named_rather_than_refusing_the_run(self, caplog):
        """The real case: 198 marks, residual sd 0.15 ms, one at +1.75 ms.
        A stamping delay is different in kind from a drifting clock, and the
        fit can tell — and must say which mark, so nobody fits it by hand."""
        import logging

        with caplog.at_level(logging.WARNING, logger="alhazen.analysis.io.viewpixx"):
            fit = fit_clock(self._marks(late={16: 0.00175}), tolerance_s=0.0005)

        assert fit.n_dropped == 1 and fit.n_marks == 197
        assert fit.max_residual_s < 0.0005
        assert fit.slope == pytest.approx(DEVICE_RATE_ERROR, rel=1e-6)
        (warning,) = [
            r.getMessage() for r in caplog.records if "dropped 1 of 198" in r.getMessage()
        ]
        # Named, with its residual against the refit (which absorbed a little
        # of it while the mark was still in: 1.72 of the 1.75 injected).
        assert "'TRIAL 17 attempt 1'" in warning and "+1.7" in warning

    def test_too_many_late_marks_are_refused_and_the_worst_are_named(self):
        """One in twenty is a scheduler; more than that is not, and dropping
        the marks that show a drift would be rescuing a broken clock."""
        late = dict.fromkeys(range(0, 198, 9), 0.002)  # 22 of 198
        with pytest.raises(DataError, match="too many to be stamping delays") as error:
            fit_clock(self._marks(late=late), tolerance_s=0.0005)
        assert "22 of 198" in str(error.value)
        # The worst few are named, so the operator sees marks, not a count.
        assert "attempt 1' at" in str(error.value)

    def test_a_drift_is_still_refused_after_the_outliers_go(self):
        """Dropping the single worst mark from a curved residual does not
        straighten it: the refit still misses, and says so as drift."""
        marks = self._marks(n=40)
        device = marks["device_time_s"].to_numpy()
        marks["session_time_s"] += 0.004 * ((device - device[0]) / (device[-1] - device[0])) ** 2
        with pytest.raises(DataError, match="do not fit a straight line"):
            fit_clock(marks, tolerance_s=0.0005)

    def test_every_read_says_what_the_fit_cost(self, tmp_path, caplog):
        """The worst residual is the error bar on every session time the
        reader produces, and it was computed and thrown away. "The fit
        passed" is not the same fact as "the fit was tight to a tenth of a
        millisecond", and a number nobody sees cannot be used."""
        import logging
        import shutil

        for path in FIXTURES.glob("*.csv"):
            shutil.copy(path, tmp_path / path.name)
        write_snapshot(tmp_path)
        with caplog.at_level(logging.INFO, logger="alhazen.analysis.io.viewpixx"):
            read_run(tmp_path)
        (line,) = [r.getMessage() for r in caplog.records if "clock fit over" in r.getMessage()]
        assert "worst residual" in line and "0 mark(s) dropped" in line

    def test_a_clean_run_drops_nothing(self):
        fit = fit_clock(self._marks(), tolerance_s=0.0005)
        assert fit.n_dropped == 0 and fit.n_marks == 198

    def test_a_step_at_the_end_of_the_run_is_not_dropped_as_a_hiccup(self):
        """A clock re-set during the last trial touches one mark, which is
        inside the 5% budget — and dropping it would leave a tight fit, a
        reassuring warning, and every sample of that trial timed wrong. The
        last mark has nothing after it to show the clocks back on the line,
        so it cannot be told apart from a step and is not dropped."""
        marks = self._marks(n=60, late={59: 0.004})
        with pytest.raises(DataError, match="a stamping delay cannot explain") as error:
            fit_clock(marks, tolerance_s=0.0005)
        assert "run's last mark" in str(error.value)

    def test_a_step_at_the_start_of_the_run_is_not_dropped_either(self):
        marks = self._marks(n=60, late={0: 0.004})
        with pytest.raises(DataError, match="a stamping delay cannot explain") as error:
            fit_clock(marks, tolerance_s=0.0005)
        assert "run's first mark" in str(error.value)

    def test_a_short_run_of_late_marks_is_a_busy_scheduler_when_the_line_resumes(self):
        """A real run (amodal-averaging sub-03 ses-002, 2026-10-14) stamped
        `fix_acquired` and `stim_on` of one trial both about 1 ms late, with
        the next mark back at +0.03 ms, and was refused as "two in a row".
        Two or three late stamps in one busy moment are still stamping
        delays; what tells a step is the line NOT coming back."""
        fit = fit_clock(self._marks(n=60, late={30: 0.004, 31: 0.004}), tolerance_s=0.0005)
        assert fit.n_dropped == 2 and fit.n_marks == 58
        fit = fit_clock(
            self._marks(n=60, late={30: 0.004, 31: 0.004, 32: 0.004}), tolerance_s=0.0005
        )
        assert fit.n_dropped == 3

    def test_a_longer_run_of_off_line_marks_is_a_clock_that_moved(self):
        """Four in a row is past what a busy moment delays: a step that
        happens to be short is still a step."""
        # 100 marks, so four are inside the 5% budget and it is the shape of
        # the run, not its count, that refuses it.
        late = {50: 0.004, 51: 0.004, 52: 0.004, 53: 0.004}
        with pytest.raises(DataError, match="a stamping delay cannot explain") as error:
            fit_clock(self._marks(n=100, late=late), tolerance_s=0.0005)
        assert "4 off-line marks in a row is a clock that moved" in str(error.value)

    def test_the_refit_is_repeated_until_the_line_settles(self):
        """The late marks pull the first line toward themselves; the refit
        over the rest moves it back, and a mark just inside the tolerance
        against the pulled line can be just outside it against the true
        one. A real run was refused at 0.51 ms over 0.50 with a residual sd
        of 0.03 ms. Here one late mark pulls the line by a few hundredths of
        a millisecond and a second sits a hair past the tolerance: on the
        first pass only the big one is out, and the small one comes out
        against the refit. Both are dropped and the fit over the rest is
        tight; a single pass left the small one in and refused the run."""
        marks = self._marks(n=100, late={50: 0.004, 70: 0.00053})
        fit = fit_clock(marks, tolerance_s=0.0005)
        assert fit.n_dropped == 2 and fit.n_marks == 98
        assert fit.max_residual_s < 0.0005

    def test_an_early_mark_is_not_a_stamping_delay(self):
        """The backend reads the device clock and then the session clock, so
        a scheduler blocking between them can only make the session stamp
        LATE. A mark that is early is something the fit does not understand,
        and pretending otherwise would drop it and carry on."""
        marks = self._marks(n=60, late={30: -0.004})
        with pytest.raises(DataError, match="a stamping delay cannot explain") as error:
            fit_clock(marks, tolerance_s=0.0005)
        assert "EARLY" in str(error.value)

    def test_isolated_interior_late_marks_are_still_dropped(self):
        """The rule has to leave the case it was written for alone: two late
        marks, far apart, both with neighbours on the line."""
        fit = fit_clock(self._marks(n=100, late={20: 0.002, 70: 0.002}), tolerance_s=0.0005)
        assert fit.n_dropped == 2 and fit.n_marks == 98

    def test_two_alignment_marks_are_refused(self):
        messages = pd.DataFrame(
            {"device_time_s": [0.0, 1.0], "session_time_s": [0.0, 1.0], "message": ["a", "b"]}
        )
        with pytest.raises(DataError, match="at least 3 alignment marks"):
            fit_clock(messages, tolerance_s=0.001)

    def test_the_fit_maps_scalars_and_arrays(self):
        fit = ClockFit(slope=2.0, intercept=1.0, max_residual_s=0.0, n_marks=3)
        assert fit.to_session(1.0) == pytest.approx(3.0)
        assert fit.to_session(np.array([0.0, 1.0])).tolist() == [1.0, 3.0]


class TestGaps:
    def test_lost_samples_become_nan_positions_and_are_not_dropped(self, tmp_path):
        """A blink is a gap at a known time. Deleting the rows would let a
        differentiator interpolate across it and invent a saccade."""
        builder = RunBuilder(tmp_path)
        builder.trial_of(lost_s=(0.1, 0.2))
        recording = read_run(builder.write())
        lost = ~recording.samples["tracked"]
        # One sample either way: the interval's edges fall between samples.
        assert lost.sum() == pytest.approx(0.1 * SAMPLE_HZ, abs=1)
        assert recording.samples.loc[lost, "x_dva"].isna().all()
        assert recording.samples.loc[lost, "pupil"].isna().all()
        assert len(recording.samples) == int(0.5 * SAMPLE_HZ)

    def test_the_devices_blink_flag_is_a_gap_too(self, tmp_path):
        """The real file flags blinks in their own column while the position
        column still holds a number; the flag wins."""
        builder = RunBuilder(tmp_path)
        builder.trial_of(blink_s=(0.3, 0.35))
        recording = read_run(builder.write())
        assert (~recording.samples["tracked"]).sum() == int(0.05 * SAMPLE_HZ)

    def test_a_file_without_the_optional_columns_still_reads(self, tmp_path):
        builder = RunBuilder(tmp_path)
        builder.trial_of()
        header = tuple(c for c in REAL_HEADER if "Blink" not in c and "Pupil" not in c)
        recording = read_run(builder.write(header=header))
        assert recording.samples["tracked"].all()
        assert "pupil" not in recording.samples

    def test_average_is_the_mean_where_both_eyes_are_tracked(self, tmp_path):
        builder = RunBuilder(tmp_path, eye="average")
        builder.trial_of(gaze_px=(PX_PER_DEG * 2.0, 0.0), lost_s=(0.0, 0.1))
        recording = read_run(builder.write())
        assert recording.eye == "average"
        tracked = recording.samples[recording.samples["tracked"]]
        # Left at 2°, right 10 px further: the mean of the two.
        assert tracked["x_dva"].median() == pytest.approx(2.0 + 5.0 / PX_PER_DEG, abs=1e-6)
        assert tracked["pupil"].median() == pytest.approx(3.5)
        assert (~recording.samples["tracked"]).sum() == int(0.1 * SAMPLE_HZ)


class TestLoudFailures:
    def test_a_wrong_column_map_says_what_the_file_actually_has(self, simple_run):
        with pytest.raises(DataError, match="does not have the columns") as e:
            read_run(simple_run, columns={"left_x_px": "NoSuchColumn"})
        assert "'NoSuchColumn' (for left_x_px)" in str(e.value)
        assert "Left Screen X" in str(e.value)

    def test_naming_style_is_forgiven_but_the_words_are_not(self, simple_run):
        path = next(simple_run.glob("*_gaze.csv"))
        frame = pd.read_csv(path).rename(
            columns={
                "Timestamp": "TIMESTAMP",
                "\tLeft Screen X": "left_screen_x",
                " Left Screen Y": "LeftScreenY",
                " Right Screen X": "right screen x",
                " Right Screen Y": "Right.Screen.Y",
            }
        )
        frame.to_csv(path, index=False)
        assert read_run(simple_run).samples["tracked"].all()

        frame.rename(columns={"left_screen_x": "LeftEyeX"}).to_csv(path, index=False)
        with pytest.raises(DataError, match="does not have the columns"):
            read_run(simple_run)

    def test_a_missing_snapshot_refuses_to_guess_the_geometry(self, simple_run):
        (simple_run / "config_snapshot.yaml").unlink()
        with pytest.raises(DataError, match="monitor geometry"):
            read_run(simple_run)

    def test_a_run_with_no_eye_mark_needs_to_be_told(self, tmp_path):
        builder = RunBuilder(tmp_path)
        builder.trial_of()
        builder.messages = [m for m in builder.messages if not m[2].startswith("EYE_USED")]
        run = builder.write()
        with pytest.raises(DataError, match="no EYE_USED mark"):
            read_run(run)
        assert read_run(run, eye="right").eye == "right"
        with pytest.raises(DataError, match="eye must be"):
            read_run(run, eye="both")

    def test_missing_files_are_named(self, tmp_path):
        write_snapshot(tmp_path)
        with pytest.raises(DataError, match=r"no file matching '\*_gaze.csv'"):
            read_run(tmp_path)

    @pytest.mark.parametrize(
        "monitor",
        [
            # A field the model requires is missing.
            {"width_px": 1920, "height_px": 1080, "width_cm": 52.1, "refresh_rate_hz": 120.0},
            # A value the model refuses.
            {
                "width_px": 1920,
                "height_px": 1080,
                "width_cm": -52.1,
                "distance_cm": 57.0,
                "refresh_rate_hz": 120.0,
            },
            # Not a mapping at all.
            ["1920", "1080"],
        ],
    )
    def test_a_snapshot_monitor_the_config_model_refuses_names_the_file(self, simple_run, monitor):
        # The snapshot is an external file like any other: what is wrong with
        # it has to come back as a DataError naming it, not as a pydantic
        # traceback that says nothing about which run it came from.
        path = simple_run / "config_snapshot.yaml"
        path.write_text(yaml.safe_dump({"config": {"rig": {"monitor": monitor}}}))
        with pytest.raises(DataError, match="config_snapshot.yaml") as e:
            read_run(simple_run)
        assert "monitor" in str(e.value)

    # A non-numeric index (a raw ValueError before) and no index at all (a
    # raw IndexError before).
    MALFORMED_TRIAL_MARKS = ["TRIAL one attempt 1", "TRIAL "]

    @pytest.mark.parametrize("mark", MALFORMED_TRIAL_MARKS)
    def test_a_malformed_trial_mark_names_the_file_and_the_message(self, tmp_path, mark):
        # Refused when the file is read, where the file's name is known,
        # rather than later by whichever view first parses the mark.
        builder = RunBuilder(tmp_path)
        builder.trial_of()
        builder.trial_of()
        device, session, _ = builder.messages[0]
        builder.messages[0] = (device, session, mark)
        run = builder.write()
        with pytest.raises(DataError, match="gaze-messages.csv") as e:
            read_run(run)
        assert repr(mark) in str(e.value)

    @pytest.mark.parametrize("mark", MALFORMED_TRIAL_MARKS)
    def test_the_message_views_refuse_a_malformed_trial_mark_too(self, simple_run, mark):
        # event_times takes any messages table, not only one read_run
        # checked, so it has to say what is wrong itself.
        import dataclasses

        recording = read_run(simple_run)
        messages = recording.messages.copy()
        messages.loc[0, "message"] = mark
        with pytest.raises(DataError, match="malformed trial mark") as e:
            event_times(messages, "stim_on")
        assert repr(mark) in str(e.value)
        with pytest.raises(DataError, match="malformed trial mark"):
            dataclasses.replace(recording, messages=messages).trial_spans()

    def test_an_explicit_zero_tolerance_is_a_tolerance_not_unset(self, simple_run):
        # max_residual_s=0.0 asks for a fit with no residual at all. Treating
        # it as falsy fell back to the sample period and passed the run.
        with pytest.raises(DataError, match="do not fit a straight line"):
            read_run(simple_run, max_residual_s=0.0)


# ----------------------------------------------------------------------
# Events and trials
# ----------------------------------------------------------------------


class TestEventsAndTrials:
    def test_event_times_assigns_each_event_to_its_own_trial(self, simple_run):
        recording = read_run(simple_run)
        onsets = event_times(recording.messages, "STIM_ON")
        assert onsets["trial_index"].tolist() == [1, 2, 3]
        spans = recording.trial_spans()
        for (_, onset), (_, span) in zip(onsets.iterrows(), spans.iterrows(), strict=True):
            assert span["t_start"] < onset["t_session"] < span["t_end"]

    def test_an_event_a_trial_never_produced_leaves_no_row(self, simple_run):
        recording = read_run(simple_run)
        assert event_times(recording.messages, "never_sent").empty

    def test_a_trial_without_an_end_mark_ends_at_the_next_trial(self, tmp_path):
        builder = RunBuilder(tmp_path)
        builder.trial_of(end_mark=False)
        builder.trial_of(end_mark=False)
        recording = read_run(builder.write())
        spans = recording.trial_spans()
        assert spans["t_end"].iloc[0] == pytest.approx(spans["t_start"].iloc[1])
        # The last one ends where the samples do.
        assert spans["t_end"].iloc[1] == pytest.approx(recording.samples["t_session"].iloc[-1])
        assert spans["status"].tolist() == ["attempt 1", "attempt 1"]


# ----------------------------------------------------------------------
# Both eyes
# ----------------------------------------------------------------------


class TestBinocular:
    """`read_run_binocular` keeps what the monocular reader reduces away.

    For a vergence experiment one eye is not a smaller version of the
    measurement, it is none of it, so this is a separate entry point rather
    than an argument — and everything above the eye selection is the same
    code the monocular tests above already cover.
    """

    def test_it_keeps_both_eyes_in_the_same_units(self, tmp_path):
        builder = RunBuilder(tmp_path)
        # Left at 4 deg, right one degree nearer the nose: 1 deg of vergence.
        builder.trial_of(
            gaze_px=(PX_PER_DEG * 4.0, -PX_PER_DEG * 2.0),
            eye_offset_px={"right": -PX_PER_DEG},
        )
        recording = read_run_binocular(builder.write())

        assert isinstance(recording, BinocularRecording)
        assert recording.gaze_frame == "centered_y_up"
        samples = recording.samples
        assert samples["left_x_dva"].median() == pytest.approx(4.0, abs=1e-6)
        assert samples["right_x_dva"].median() == pytest.approx(3.0, abs=1e-6)
        assert samples["left_y_dva"].median() == pytest.approx(-2.0, abs=1e-6)
        assert samples["left_tracked"].all() and samples["right_tracked"].all()
        assert samples["left_pupil"].median() == pytest.approx(3.0)
        assert samples["right_pupil"].median() == pytest.approx(4.0)

        # Vergence is the caller's one line, and it comes out where it was put.
        vergence = samples["left_x_dva"] - samples["right_x_dva"]
        assert vergence.median() == pytest.approx(1.0, abs=1e-6)

    def test_one_eye_lost_does_not_lose_the_other(self, tmp_path):
        """The case a single `tracked` flag would hide. Encoding loss only as
        NaN also loses the surviving eye through any arithmetic that touches
        both, since (finite + nan) / 2 is nan — so the position is NaN AND the
        per-eye boolean says which eye it was."""
        builder = RunBuilder(tmp_path)
        builder.trial_of(duration_s=0.25, eye_lost_s={"left": (0.0, 0.025)})
        samples = read_run_binocular(builder.write()).samples

        lost = ~samples["left_tracked"]
        assert lost.sum() == pytest.approx(0.025 * SAMPLE_HZ, abs=1)
        # The left eye is gone for those samples...
        assert samples.loc[lost, "left_x_dva"].isna().all()
        assert samples.loc[lost, "left_pupil"].isna().all()
        # ...and the right eye is there for every one of them, which is the
        # whole point: a monocular epoch stays usable and stays findable.
        assert samples["right_tracked"].all()
        assert samples.loc[lost, "right_x_dva"].notna().all()
        assert len(samples) == int(0.25 * SAMPLE_HZ)

    def test_a_blink_loses_both_eyes(self, tmp_path):
        builder = RunBuilder(tmp_path)
        builder.trial_of(duration_s=0.25, blink_s=(0.1, 0.15))
        samples = read_run_binocular(builder.write()).samples

        blinking = ~samples["left_tracked"]
        assert blinking.sum() == pytest.approx(0.05 * SAMPLE_HZ, abs=1)
        assert (~samples.loc[blinking, "right_tracked"]).all()

    def test_it_does_not_need_to_be_told_which_eye_the_session_read(self, tmp_path):
        """EYE_USED records the eye the SESSION read online, for its fixation
        windows. The device recorded both regardless, so a binocular read has
        no use for it — and must not refuse a run that lacks it."""
        builder = RunBuilder(tmp_path)
        builder.trial_of(mark_eye_used=False)
        run = builder.write()

        assert read_run_binocular(run).samples["left_tracked"].all()
        # The monocular reader still insists, because it has to choose.
        with pytest.raises(DataError, match="no EYE_USED mark"):
            read_run(run)

    def test_the_views_are_the_same_ones_the_monocular_recording_offers(self, tmp_path):
        builder = RunBuilder(tmp_path)
        builder.trial_of(duration_s=0.1)
        builder.trial_of(duration_s=0.1)
        recording = read_run_binocular(builder.write())

        assert recording.sample_rate_hz == pytest.approx(SAMPLE_HZ, rel=1e-3)
        spans = recording.trial_spans()
        assert spans["trial_index"].tolist() == [1, 2]
        first = recording.between(spans["t_start"].iloc[0], spans["t_end"].iloc[0])
        assert 0 < len(first) <= len(recording.samples)
        assert event_times(recording.messages, "STIM_ON")["trial_index"].tolist() == [1, 2]

    def test_the_bounds_check_applies_per_eye_and_names_it(self, tmp_path):
        """Read in the wrong frame, both eyes are half a panel out; the error
        has to say which eye it measured so a one-eyed fault is findable."""
        builder = RunBuilder(tmp_path)
        builder.trial_of(gaze_px=(1100.0, 700.0))  # screen px, read as centred
        run = builder.write()

        with pytest.raises(DataError, match="left-eye samples") as error:
            read_run_binocular(run)
        assert "screen_y_down" in str(error.value)

        recording = read_run_binocular(run, gaze_frame="screen_y_down")
        assert recording.samples["left_x_dva"].median() == pytest.approx(140 / PX_PER_DEG, abs=1e-6)
        assert read_run_binocular(run, check_bounds=False).samples["left_tracked"].all()

    def test_the_real_recording_reads_with_both_eyes_untracked(self, tmp_path, caplog):
        """The fixture from the rig: made with no calibration on the device,
        so every position is NaN and both blink flags are set. The reader
        represents that faithfully and says so, rather than refusing it —
        whether an all-NaN run is analysable is the experiment's call, not
        the reader's."""
        import logging

        for path in FIXTURES.glob("*.csv"):
            shutil.copy(path, tmp_path / path.name)
        write_snapshot(tmp_path)

        with caplog.at_level(logging.WARNING, logger="alhazen.analysis.io.viewpixx"):
            recording = read_run_binocular(tmp_path)

        assert len(recording.samples) == 40
        assert not recording.samples["left_tracked"].any()
        assert not recording.samples["right_tracked"].any()
        # One warning per eye, naming the likely cause.
        said = [r.getMessage() for r in caplog.records if "is tracked" in r.getMessage()]
        assert len(said) == 2
        assert any("no left-eye sample" in m for m in said)
        assert all("no calibration on the device" in m for m in said)

    def test_an_empty_recording_is_reported_whatever_the_caller_thinks_of_the_edges(
        self, tmp_path, caplog
    ):
        """`check_bounds=False` means "this run legitimately goes off the
        panel" — the pursuit case — and it must not also switch off "this
        recording is empty". It did, and the caller it was recommended to
        was the one who lost the message."""
        import logging

        for path in FIXTURES.glob("*.csv"):
            shutil.copy(path, tmp_path / path.name)
        write_snapshot(tmp_path)

        with caplog.at_level(logging.WARNING, logger="alhazen.analysis.io.viewpixx"):
            read_run_binocular(tmp_path, check_bounds=False)
            read_run(tmp_path, check_bounds=False)

        said = [r.getMessage() for r in caplog.records if "is tracked" in r.getMessage()]
        # Two eyes from the binocular read, one from the monocular.
        assert len(said) == 3


class TestMonocularRun:
    """A monocular run (CALIBRATED_EYE marks) has the other eye's columns in
    the file, from a fit nobody made: read only the calibrated eye."""

    def _run(self, tmp_path):
        builder = RunBuilder(tmp_path, eye="right")
        builder.trial_of(duration_s=0.25)
        builder.mark("CALIBRATED_EYE right")
        return builder.write()

    def test_the_calibrated_eye_reads(self, tmp_path):
        assert read_run(self._run(tmp_path)).eye == "right"

    @pytest.mark.parametrize("eye", ["left", "average"])
    def test_the_other_eye_is_refused(self, tmp_path, eye):
        with pytest.raises(DataError, match="MONOCULAR"):
            read_run(self._run(tmp_path), eye=eye)

    def test_there_is_no_binocular_recording(self, tmp_path):
        with pytest.raises(DataError, match="no binocular recording"):
            read_run_binocular(self._run(tmp_path))

    def test_a_mark_naming_two_eyes_is_refused(self, tmp_path):
        builder = RunBuilder(tmp_path, eye="right")
        builder.trial_of(duration_s=0.25)
        builder.mark("CALIBRATED_EYE right")
        builder.mark("CALIBRATED_EYE left")
        with pytest.raises(DataError, match="changed mid-session"):
            read_run(builder.write())
