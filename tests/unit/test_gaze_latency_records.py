"""What the session records for an offline saccade latency (scientific
review 1.3): the online window exit time under its own name (D-12), tracker
messages that say which flip they report (B1-08, B1-09), and every frame's
gaze input in the run's journal (E-08)."""

from __future__ import annotations

import json
import random
import time
from types import SimpleNamespace

import pytest
import yaml
from pydantic import ValidationError
from test_devices_viewpixx import connected, fake_pypixxlib  # noqa: F401
from test_phases_gaze import AWAY, FRAME_S, IN_FIX, _EndPhase, run

from alhazen.config.models import EyeTrackerConfig
from alhazen.core.events import Event
from alhazen.core.trial import InputFrame, Outcome
from alhazen.data.journal import GAZE_COLUMNS, RunJournal, read_journal
from alhazen.devices.eyetracker import ScriptedTracker, TrackerMessageSubscriber
from alhazen.devices.eyetracker.eyelink import MAX_MESSAGE_CHARS, EyeLinkTracker
from alhazen.devices.eyetracker.messages import (
    RESERVED_MESSAGES,
    RESERVED_PREFIXES,
    MessageTag,
    is_reserved,
    split_tag,
    tagged,
)
from alhazen.devices.eyetracker.procedures import GazeCorrection
from alhazen.errors import ConfigError
from alhazen.session.recorder import DataRecorder, GazeInputLog
from alhazen.task.phases.gaze import StimulusResponse
from alhazen.testing import FakeClock

TIMED_OUT = Outcome("TIMED_OUT", completed=True, success=False)


class TestWindowExitTime:
    def phase(self, **kwargs):
        return StimulusResponse(
            stimulus_key="target", timeout_s=10 * FRAME_S, on_timeout=TIMED_OUT, **kwargs
        )

    def test_the_online_value_is_recorded_as_window_exit_time(self):
        _harness, result = run([self.phase(), _EndPhase()], [IN_FIX, IN_FIX, AWAY])
        # Flip to the frame that read the departing sample, named for that.
        assert result.record["rt_ms_window_exit_frame"] == pytest.approx(FRAME_S * 1000, abs=1.0)

    def test_the_legacy_column_is_kept_with_the_same_value_by_default(self):
        _harness, result = run([self.phase(), _EndPhase()], [IN_FIX, IN_FIX, AWAY])
        assert result.record["rt_ms"] == result.record["rt_ms_window_exit_frame"]

    def test_the_legacy_column_can_be_left_out(self):
        _harness, result = run(
            [self.phase(legacy_rt_column=False), _EndPhase()], [IN_FIX, IN_FIX, AWAY]
        )
        assert "rt_ms" not in result.record
        assert "rt_ms_window_exit_frame" in result.record
        assert result.record["rt_ms_status"] == "departed"

    def test_the_column_follows_rt_record_key(self):
        _harness, result = run(
            [self.phase(rt_record_key="saccade_rt_ms"), _EndPhase()], [IN_FIX, IN_FIX, AWAY]
        )
        assert "saccade_rt_ms_window_exit_frame" in result.record

    def test_no_departure_writes_no_window_exit_time(self):
        _harness, result = run([self.phase()], [IN_FIX])
        assert "rt_ms_window_exit_frame" not in result.record


class TestTaggedMessages:
    def make(self, message_map=None, **kwargs):
        clock = FakeClock(start=10.0)
        tracker = ScriptedTracker([], clock)
        return tracker, clock, TrackerMessageSubscriber(tracker, message_map, clock=clock, **kwargs)

    def test_a_message_carries_trial_event_number_and_offset_from_the_flip(self):
        tracker, clock, subscriber = self.make()
        # The flip was at 10.0; the message goes out 3.5 ms later.
        clock.advance(0.0035)
        subscriber(Event(name="STIM_ON", t=10.0, trial_index=7))
        clock.advance(0.5)
        subscriber(Event(name="TRIAL_END", t=10.5035, trial_index=7))

        assert tracker.sent_messages == [
            "stim_on ## trial=7 event=1 offset_ms=3.500",
            "trial_end ## trial=7 event=2 offset_ms=0.000",
        ]

    def test_the_tag_reads_back(self):
        text, tag = split_tag("TRIALID 7 ## trial=7 event=12 offset_ms=3.412")
        assert text == "TRIALID 7"
        assert tag == MessageTag(trial_index=7, event_index=12, offset_ms=3.412)
        assert tagged(text, tag) == "TRIALID 7 ## trial=7 event=12 offset_ms=3.412"

    def test_a_message_without_a_tag_reads_as_it_is(self):
        assert split_tag("stim_on") == ("stim_on", None)
        # Something else's hashes are not a tag.
        assert split_tag("note ## not a tag") == ("note ## not a tag", None)

    def test_auto_sends_what_the_experiment_supplies_exactly_as_given(self):
        # A ported experiment's strings are parsed by its own analysis and by
        # Data Viewer: a static entry and a callable's result both go as given.
        tracker, _clock, subscriber = self.make(
            {"STIM_ON": "target_onset", "FIX_ON": lambda e: f"fix {e.trial_index}"}
        )
        subscriber(Event(name="STIM_ON", t=10.0, trial_index=3))
        subscriber(Event(name="FIX_ON", t=10.0, trial_index=3))
        subscriber(Event(name="TRIAL_END", t=10.0, trial_index=3))
        assert tracker.sent_messages == [
            "target_onset",
            "fix 3",
            # alhazen's own text is the one auto tags; the number still
            # counts every event sent.
            "trial_end ## trial=3 event=3 offset_ms=0.000",
        ]

    def test_auto_is_the_default(self):
        tracker, _clock, subscriber = self.make({"STIM_ON": "target_onset"})
        subscriber(Event(name="STIM_ON", t=10.0, trial_index=3))
        assert tracker.sent_messages == ["target_onset"]
        assert EyeTrackerConfig(backend="eyelink").message_tags == "auto"

    def test_true_tags_a_mapped_message_too(self):
        tracker, _clock, subscriber = self.make(
            {"STIM_ON": "target_onset", "FIX_ON": lambda e: f"fix {e.trial_index}"}, tags=True
        )
        subscriber(Event(name="STIM_ON", t=10.0, trial_index=3))
        subscriber(Event(name="FIX_ON", t=10.0, trial_index=3))
        assert tracker.sent_messages == [
            "target_onset ## trial=3 event=1 offset_ms=0.000",
            "fix 3 ## trial=3 event=2 offset_ms=0.000",
        ]

    @pytest.mark.parametrize("tags", ["auto", True, False])
    @pytest.mark.parametrize(
        "text",
        [
            "TRIALID 7",
            "TRIAL_RESULT 3",
            "SYNCTIME",
            "DISPLAY_COORDS 0 0 1919 1079",
            "FRAMERATE 120.00",
            "!V TRIAL_VAR condition left",
            "!V IAREA RECTANGLE 1 0 0 100 100 target",
            "!CAL VALIDATION HV9 L LEFT GOOD",
        ],
    )
    def test_a_message_sr_research_tools_read_is_never_tagged(self, tags, text):
        # Static and from a callable: the text decides, not where it came from.
        tracker, _clock, subscriber = self.make(
            {"TRIAL_START": text, "STIM_ON": lambda e: text}, tags=tags
        )
        subscriber(Event(name="TRIAL_START", t=10.0, trial_index=7))
        subscriber(Event(name="STIM_ON", t=10.0, trial_index=7))
        assert tracker.sent_messages == [text, text]

    def test_a_word_that_only_starts_like_a_reserved_one_is_not_reserved(self):
        assert is_reserved("TRIALID 7") and is_reserved("!V") and is_reserved("!CAL")
        assert not is_reserved("TRIALID_EXTRA 7")
        assert not is_reserved("trialid 7")
        assert not is_reserved("")
        assert {
            "TRIALID",
            "TRIAL_RESULT",
            "SYNCTIME",
            "DISPLAY_COORDS",
            "FRAMERATE",
        } == RESERVED_MESSAGES
        assert RESERVED_PREFIXES == ("!V", "!CAL")

    def test_tags_off_sends_the_text_as_before(self):
        tracker, _clock, subscriber = self.make(tags=False)
        subscriber(Event(name="STIM_ON", t=10.0, trial_index=7))
        assert tracker.sent_messages == ["stim_on"]

    def test_a_setting_that_is_none_of_the_three_is_refused(self):
        with pytest.raises(ValueError, match="auto"):
            self.make(tags="yes")

    def test_without_a_clock_there_is_no_offset_to_write(self):
        # The subscriber as it was built before 1.3, by an experiment's own code.
        tracker = ScriptedTracker([], FakeClock())
        TrackerMessageSubscriber(tracker)(Event(name="STIM_ON", t=0.0, trial_index=1))
        assert tracker.sent_messages == ["stim_on"]

    def test_a_rig_file_with_a_bool_is_still_valid(self):
        assert EyeTrackerConfig(backend="eyelink", message_tags=True).message_tags is True
        assert EyeTrackerConfig(backend="eyelink", message_tags=False).message_tags is False
        assert EyeTrackerConfig(backend="eyelink", message_tags="auto").message_tags == "auto"
        from_yaml = yaml.safe_load("backend: eyelink\nmessage_tags: false\n")
        assert EyeTrackerConfig(**from_yaml).message_tags is False
        with pytest.raises(ValidationError):
            EyeTrackerConfig(backend="eyelink", message_tags="sometimes")


class LimitedTracker(ScriptedTracker):
    """A tracker that states the EyeLink's message length."""

    max_message_chars = MAX_MESSAGE_CHARS


class TestMessageLength:
    def make(self, message_map=None, **kwargs):
        clock = FakeClock(start=10.0)
        tracker = LimitedTracker([], clock)
        return tracker, TrackerMessageSubscriber(tracker, message_map, clock=clock, **kwargs)

    def test_the_limit_is_pylinks_and_the_eyelink_backend_states_it(self):
        assert MAX_MESSAGE_CHARS == 130
        assert EyeLinkTracker.max_message_chars == 130

    def test_a_tag_that_would_not_fit_is_left_off_with_one_warning(self, caplog):
        long_event = "A" * 120  # fits alone; 120 + the tag does not
        tracker, subscriber = self.make()
        with caplog.at_level("WARNING"):
            subscriber(Event(name=long_event, t=10.0, trial_index=1))
            subscriber(Event(name=long_event, t=10.0, trial_index=1))
            subscriber(Event(name="STIM_ON", t=10.0, trial_index=1))

        assert tracker.sent_messages[:2] == [long_event.lower()] * 2
        assert tracker.sent_messages[2] == "stim_on ## trial=1 event=3 offset_ms=0.000"
        assert len([r for r in caplog.records if "without its tag" in r.message]) == 1

    def test_a_tagged_message_of_exactly_the_limit_is_sent_whole(self):
        tag = " ## trial=1 event=1 offset_ms=0.000"
        tracker, subscriber = self.make({"STIM_ON": "x" * (130 - len(tag))}, tags=True)
        subscriber(Event(name="STIM_ON", t=10.0, trial_index=1))
        assert len(tracker.sent_messages[0]) == 130
        assert tracker.sent_messages[0].endswith(tag)

    def test_a_static_message_too_long_is_refused_when_the_session_is_built(self):
        with pytest.raises(ConfigError, match="131 characters.*takes 130"):
            self.make({"STIM_ON": "x" * 131})
        self.make({"STIM_ON": "x" * 130})  # the limit itself fits

    def test_a_callables_message_too_long_is_sent_and_put_on_the_record(self, caplog):
        # Known only mid-session, with a subject in place: nothing is raised.
        emitted: list[Event] = []
        tracker, subscriber = self.make(
            {"STIM_ON": lambda e: "x" * (130 + e.trial_index)}, emit=emitted.append
        )
        with caplog.at_level("ERROR"):
            subscriber(Event(name="STIM_ON", t=10.0, trial_index=1))
            subscriber(Event(name="STIM_ON", t=10.0, trial_index=2))

        # As before the check existed: the text goes to the device, which
        # cuts it at 130, and it carries no tag.
        assert tracker.sent_messages == ["x" * 131, "x" * 132]
        assert [(e.name, e.trial_index, e.payload) for e in emitted] == [
            ("TRACKER_MESSAGE_TRUNCATED", 1, {"event": "STIM_ON", "length": 131, "limit": 130}),
            ("TRACKER_MESSAGE_TRUNCATED", 2, {"event": "STIM_ON", "length": 132, "limit": 130}),
        ]
        # Logged once per event name, however often it happens.
        assert len([r for r in caplog.records if r.levelname == "ERROR"]) == 1

    def test_each_event_name_is_logged_once(self, caplog):
        tracker, subscriber = self.make(
            {"STIM_ON": lambda e: "x" * 200, "FIX_ON": lambda e: "y" * 200}
        )
        with caplog.at_level("ERROR"):
            for name in ("STIM_ON", "FIX_ON", "STIM_ON", "FIX_ON"):
                subscriber(Event(name=name, t=10.0, trial_index=1))
        assert len(tracker.sent_messages) == 4
        assert len([r for r in caplog.records if r.levelname == "ERROR"]) == 2

    def test_the_event_that_reports_it_does_not_report_itself(self):
        emitted: list[Event] = []
        tracker, subscriber = self.make(
            {"TRACKER_MESSAGE_TRUNCATED": lambda e: "z" * 200}, emit=emitted.append
        )
        subscriber(Event(name="TRACKER_MESSAGE_TRUNCATED", t=10.0, trial_index=1))
        assert tracker.sent_messages == ["z" * 200]
        assert emitted == []

    def test_the_event_is_reserved(self):
        from alhazen.core.events import RESERVED_EVENTS
        from alhazen.devices.eyetracker.messages import TRUNCATED_EVENT

        assert TRUNCATED_EVENT == "TRACKER_MESSAGE_TRUNCATED"
        assert TRUNCATED_EVENT in RESERVED_EVENTS

    def test_a_built_session_keeps_running_and_records_the_event(self, tmp_path):
        from test_builder import build

        from alhazen.analysis.io.session import event_payloads, load_run
        from alhazen.core.events import EventSchema
        from alhazen.paradigms.base import Condition, SimpleSequence

        tracker = LimitedTracker([], FakeClock())
        build(
            tmp_path,
            EventSchema(()),
            tracker=tracker,
            tracker_messages={"TRIAL_START": lambda e: f"start {e.trial_index} " + "x" * 150},
            make_source=lambda params, rng: SimpleSequence(
                [Condition({"c": "a"})], n_repeats=3, rng=rng
            ),
        ).run()

        # Every trial ran to its end, and each long message went out.
        run = load_run(next(tmp_path.rglob("*_trials.csv")).parent)
        assert run.trials["outcome"].tolist() == ["COMPLETED"] * 3
        assert [len(text) for text in tracker.sent_messages if text.startswith("start")] == [
            158
        ] * 3
        payloads = event_payloads(run.events, "TRACKER_MESSAGE_TRUNCATED")
        assert payloads == [{"event": "TRIAL_START", "length": 158, "limit": 130}] * 3
        truncated = run.events[run.events["event"] == "TRACKER_MESSAGE_TRUNCATED"]
        assert truncated["trial_index"].tolist() == [1, 2, 3]
        # The EDF is told too, in a message that fits.
        assert "tracker_message_truncated" in " ".join(tracker.sent_messages)

    def test_a_tracker_with_no_stated_limit_is_not_checked(self):
        tracker = ScriptedTracker([], FakeClock())
        TrackerMessageSubscriber(tracker, {"STIM_ON": "x" * 500})(
            Event(name="STIM_ON", t=0.0, trial_index=1)
        )
        assert tracker.sent_messages == ["x" * 500]

    def test_a_built_session_refuses_a_long_message_before_its_first_trial(self, tmp_path):
        from test_builder import build

        from alhazen.core.events import EventSchema

        tracker = LimitedTracker([], FakeClock())
        with pytest.raises(ConfigError, match="takes 130"):
            build(
                tmp_path,
                EventSchema(()),
                tracker=tracker,
                tracker_messages={"TRIAL_START": "x" * 200},
            )
        assert tracker.trials_started == []


class TestTrackPixxMessageMarks:
    def test_an_event_message_records_its_trial_number_and_event_time(self, fake_pypixxlib):  # noqa: F811
        clock = FakeClock(start=3.0)
        tracker = connected(clock)
        fake_pypixxlib.device_time = 42.5
        TrackerMessageSubscriber(tracker, clock=clock)(
            Event(name="STIM_ON", t=2.996, trial_index=7)
        )

        # The text is what it always was; the mark rides beside it.
        assert tracker._messages == [(42.5, 3.0, "stim_on")]
        assert tracker._message_marks == [(7, 1, 2.996)]

    def test_the_marks_are_columns_of_the_message_file(self, fake_pypixxlib, tmp_path):  # noqa: F811
        clock = FakeClock(start=3.0)
        tracker = connected(clock)
        tracker.send_message("TRIAL 7 attempt 1")
        TrackerMessageSubscriber(tracker, clock=clock)(
            Event(name="STIM_ON", t=2.996, trial_index=7)
        )
        target = tmp_path / "run_gaze-messages.csv"
        tracker._write_messages(target)

        rows = target.read_text().splitlines()
        # After them, since review 1.4, the session clock before the device
        # was asked and the device time on the running fit's clock.
        assert rows[0] == (
            "device_time_s,session_time_s,message,trial_index,event_index,event_time_s,"
            "session_before_s,fit_session_time_s"
        )
        assert ",TRIAL 7 attempt 1,,,,3.0," in rows[1]
        assert ",stim_on,7,1,2.996,3.0," in rows[2]

    def test_tags_off_leaves_the_columns_empty(self, fake_pypixxlib):  # noqa: F811
        clock = FakeClock(start=3.0)
        tracker = connected(clock)
        TrackerMessageSubscriber(tracker, clock=clock, tags=False)(
            Event(name="STIM_ON", t=2.996, trial_index=7)
        )
        assert tracker._message_marks == [None]


class TestGazeInputsInTheJournal:
    def test_each_frame_is_noted_with_its_sample_flip_validity_and_correction(self):
        correction = GazeCorrection()
        log = GazeInputLog(correction)
        log.note(
            4,
            0,
            1.25,
            InputFrame(
                gaze=(10.0, -5.0),
                gaze_t=1.2431,
                gaze_time_base="device_sample",
                gaze_read_t=1.2478,
            ),
        )
        correction.shift_by(2.0, -1.0, t=1.3)
        log.note(4, 1, 1.2583, InputFrame(gaze=None))
        log.note(4, 2, 1.2667, InputFrame(gaze=(10.0, -5.0), gaze_t=1.26))

        # The last two say what the sample time is the time of and when the
        # backend read it (review 1.4); None where the backend does not say.
        assert log.take() == [
            (4, 0, 1.25, 1.2431, True, 10.0, -5.0, 0.0, 0.0, "device_sample", 1.2478),
            (4, 1, 1.2583, None, False, None, None, 2.0, -1.0, None, None),
            (4, 2, 1.2667, 1.26, True, 10.0, -5.0, 2.0, -1.0, None, None),
        ]
        # Taken once: the journal holds them from here.
        assert log.take() == []

    def test_the_journal_holds_them_and_reads_them_back(self, tmp_path):
        path = tmp_path / "run_journal.jsonl"
        recorder = DataRecorder(tmp_path / "trials.csv", tmp_path / "events.csv")
        recorder.attach_journal(RunJournal(path))
        first = [(4, 0, 1.25, 1.2431, True, 10.0, -5.0, 0.0, 0.0)]
        second = [(5, 1, 2.5, None, False, None, None, 2.0, -1.0)]
        recorder.commit(gaze=first)
        recorder.commit(gaze=second)

        kinds = [json.loads(line)["type"] for line in path.read_text().splitlines()]
        assert kinds == ["header", "gaze", "gaze"]
        contents = read_journal(path)
        # Nine values, as before review 1.4: read with the two columns
        # added then (time_base, t_read) null.
        assert contents.gaze == [[*first[0], None, None], [*second[0], None, None]]
        assert GAZE_COLUMNS == (
            "trial_index",
            "frame_index",
            "t_flip",
            "t_sample",
            "valid",
            "x_px",
            "y_px",
            "correction_dx_px",
            "correction_dy_px",
            "time_base",
            "t_read",
        )

    def long_trial(self, tmp_path, rate_hz, seconds=60.0):
        """One trial of ``seconds`` at ``rate_hz`` through the log and the
        journal, with numbers shaped like a session's: full-precision clock
        times, positions in px, a blink of twelve frames every 400, and a
        drift correction in force. Returns what was measured."""
        path = tmp_path / f"run-{rate_hz}_journal.jsonl"
        recorder = DataRecorder(tmp_path / "trials.csv", tmp_path / "events.csv")
        journal = RunJournal(path)
        recorder.attach_journal(journal)
        correction = GazeCorrection()
        correction.shift_by(3.4171, -1.2093, t=1.0)
        log = GazeInputLog(correction)
        rng = random.Random(0)
        t = 100.0 + rng.random()
        n = int(rate_hz * seconds)
        size_before = path.stat().st_size
        writes: list[int] = []
        append = journal._append
        journal._append = lambda lines, **kw: (writes.append(len(lines)), append(lines, **kw))[1]

        started = time.perf_counter()
        for frame in range(n):
            t += 1 / rate_hz + rng.gauss(0, 2e-5)
            inputs = (
                InputFrame()
                if frame % 400 < 12
                else InputFrame(
                    gaze=(rng.gauss(0, 200), rng.gauss(0, 150)),
                    gaze_t=t - rng.uniform(0.003, 0.008),
                    gaze_time_base="device_sample",
                    gaze_read_t=t - rng.uniform(0.001, 0.003),
                )
            )
            log.note(7, frame, t, inputs)
        note_s = (time.perf_counter() - started) / n
        written_during_trial = (len(writes), path.stat().st_size - size_before)

        started = time.perf_counter()
        recorder.commit(gaze=log.take())
        commit_s = time.perf_counter() - started
        return SimpleNamespace(
            path=path,
            n=n,
            note_s=note_s,
            commit_s=commit_s,
            written_during_trial=written_during_trial,
            bytes_per_frame=(path.stat().st_size - size_before) / n,
        )

    def test_a_long_trial_writes_nothing_until_the_trial_is_over(self, tmp_path):
        # 60 s at 240 Hz: 14400 frames. While they are drawn, noting a frame
        # is an append to a list: no journal write, no byte on the disk.
        run = self.long_trial(tmp_path, 240.0)

        assert run.n == 14400
        assert run.written_during_trial == (0, 0)
        # A frame at 240 Hz is 4167 microseconds; noting one is a few.
        # Measured 4 on the development machine; the bound leaves room for a
        # loaded one and is still a hundredth of a frame.
        assert run.note_s < 40e-6
        # The whole trial goes to the disk in one batch between trials.
        # Measured 62 ms, fsync included.
        assert run.commit_s < 1.0
        assert len(read_journal(run.path).gaze) == 14400

    @pytest.mark.parametrize("rate_hz", [120.0, 240.0])
    def test_the_size_docs_data_md_states_is_the_size_measured(self, tmp_path, rate_hz):
        # docs/data.md: about 137 bytes a frame, 59 MB an hour of trial
        # frames at 120 Hz and 118 MB at 240 Hz, with a device sample time
        # and its read time on every record (review 1.4; 103 bytes before).
        run = self.long_trial(tmp_path, rate_hz)
        assert run.bytes_per_frame == pytest.approx(137.0, abs=3.0)
        mb_per_hour = run.bytes_per_frame * rate_hz * 3600 / 1e6
        assert mb_per_hour == pytest.approx({120.0: 59.2, 240.0: 118.4}[rate_hz], abs=2.0)

    def test_a_built_session_journals_every_frame_and_tags_its_messages(self, tmp_path):
        from test_builder import build

        from alhazen.core.events import EventSchema
        from alhazen.data.journal import find_journal
        from alhazen.devices.eyetracker import GazeSample

        tracker = ScriptedTracker([(0.0, GazeSample(gx=1000.0, gy=540.0, t=0.0))], FakeClock())
        build(tmp_path, EventSchema(()), tracker=tracker).run()
        contents = read_journal(find_journal(next(tmp_path.rglob("*_journal.jsonl")).parent))

        # One record per frame a phase drew. frames.csv has one per interval:
        # a trial's first flip is in the gaze records only, and the interval
        # the blanking flip closes has no gaze record (no phase ran on it).
        assert [r[1] for r in contents.gaze] == list(range(len(contents.gaze)))
        assert len(contents.gaze) == len(contents.frames) > 0
        row = dict(zip(GAZE_COLUMNS, contents.gaze[-1], strict=True))
        assert row["t_flip"] == contents.frames[-2][1]
        assert (row["valid"], row["x_px"], row["y_px"]) == (True, 40.0, 0.0)
        assert (row["correction_dx_px"], row["correction_dy_px"]) == (0.0, 0.0)
        assert row["t_sample"] == 0.0

        text, tag = split_tag(tracker.sent_messages[0])
        assert (text, tag.trial_index, tag.event_index) == ("trial_start", 1, 1)
        assert tag.offset_ms >= 0.0
