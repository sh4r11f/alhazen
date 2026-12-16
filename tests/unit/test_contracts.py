"""The compatibility contracts, pinned against a recorded baseline.

CHANGELOG.md promises three things that live on disk and therefore outlast any
one version of alhazen. A promise nothing checks is folklore, and this file is
what turns these three into gates — the same way `lint-imports` does for the
layering contract:

1. **RNG streams are append-only.** `spawn_streams` splits the session seed by
   position in `STREAMS`, so removing or reordering a name changes what every
   past seed produces. A study that re-runs its own seeds to reproduce a figure
   would get different trials and never be told why.
2. **Reserved events may be added, never removed.** An analysis reads these
   names out of data recorded years earlier.
3. **The run-directory layout is fixed within a major version.** Every script
   anyone has written to find a run's trials file depends on the name — and so
   does every analysis that reads a *column* out of the trials table, which is
   why `TRIAL_RECORD_COLUMNS` is pinned here too. A downstream package that
   types a column name itself gets no warning when it types one alhazen does
   not write; one such exclusion silently matched no trial for the life of an
   experiment, with the package's own fixture written in the same wrong name.

Also pinned: the on-disk schema version numbers, which may only ever go up. A
decrement would make new code claim to write an older format than it does, and
the readers' compatibility checks would wave it through.

**Updating the baseline.** Adding a stream, an event or a schema bump is
allowed and expected — edit `tests/fixtures/contracts.json` in the same commit
as the change, and say so in CHANGELOG.md. If a test here fails on something
you meant to *remove*, that is the contract working: it needs a major version
and a migration. See docs/versioning.md.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from alhazen.analysis import results
from alhazen.cli import people
from alhazen.config.models import FrameQAConfig, RewardPulses
from alhazen.core.commands import Command
from alhazen.core.events import RESERVED_EVENTS
from alhazen.core.rng import STREAMS, spawn_streams
from alhazen.core.trial import (
    FAULT_DROPPED_FRAMES,
    FAULT_TRACKER_STOPPED,
    NO_FAULT,
    TRIAL_RECORD_COLUMNS,
    HealthFault,
)
from alhazen.data import manifest
from alhazen.data.paths import SessionPaths
from alhazen.devices import recording
from alhazen.devices.eyetracker.protocol import CalibrationEye, CalibrationResult, GazeSample
from alhazen.devices.reward import SimulatedReward
from alhazen.live_monitor.runtime import SAVED_PAGE, SAVED_STATE
from alhazen.scenes import model
from alhazen.session import database, identity
from alhazen.session.recorder import _LEADING
from alhazen.task.plan import TrialPlan
from alhazen.task.reward_policy import RewardPolicy
from alhazen.training import state
from support import (
    COMPLETED,
    FRAME_S,
    EngineHarness,
    FakeClock,
    FreshScriptedTracker,
    RequestRewardOnFrames,
    RunForFrames,
    SessionHarness,
)

BASELINE = json.loads(
    (Path(__file__).parents[1] / "fixtures" / "contracts.json").read_text(encoding="utf-8")
)

# Where each on-disk schema version is declared. Kept here rather than in the
# JSON because the baseline records *numbers*; this records where to look when
# one of them needs bumping.
SCHEMA_VERSIONS = {
    "database": database.SCHEMA_VERSION,
    "results_bundle": results.SCHEMA_VERSION,
    "run_manifest": manifest.MANIFEST_SCHEMA_VERSION,
    "recording_pointer": recording.POINTER_SCHEMA_VERSION,
    "training_state": state.SCHEMA_VERSION,
    "scene_format": model.SUPPORTED_VERSION,
    "session_json": identity.SESSION_JSON_SCHEMA_VERSION,
    "people_registry": people.SCHEMA_VERSION,
}


class TestRngStreams:
    def test_the_recorded_streams_are_still_a_prefix(self):
        # A prefix, not a subset: position is what SeedSequence.spawn splits
        # on, so inserting a name anywhere but the end silently re-rolls every
        # stream after it.
        recorded = BASELINE["rng_streams"]
        assert list(STREAMS[: len(recorded)]) == recorded, (
            "STREAMS is append-only. Removing or reordering a stream changes what every "
            "existing seed produces. Append instead, and update tests/fixtures/contracts.json."
        )

    def test_every_recorded_stream_still_spawns(self):
        # The names are only half the contract; the other half is that a seed
        # actually yields a generator under each one.
        streams = spawn_streams(1234)
        for name in BASELINE["rng_streams"]:
            assert name in streams

    def test_one_seed_gives_one_set_of_streams(self):
        # Not a compatibility check but the reason the ordering one matters:
        # the same seed must produce the same numbers, run to run.
        first = spawn_streams(99)["task"].random(5).tolist()
        second = spawn_streams(99)["task"].random(5).tolist()
        assert first == second


class TestReservedEvents:
    def test_no_recorded_event_was_dropped(self):
        missing = set(BASELINE["reserved_events"]) - RESERVED_EVENTS
        assert not missing, (
            f"RESERVED_EVENTS lost {sorted(missing)}. An analysis reads these names out of "
            f"data recorded years ago; they may be added, never removed."
        )


class TestRunLayout:
    def test_the_filenames_are_unchanged(self, tmp_path):
        # Built through the real SessionPaths so this tracks the code that
        # writes runs, not a second copy of the names.
        paths = SessionPaths(run_dir=tmp_path, base="{base}")
        actual = {
            "trials": paths.trials_path.name,
            "events": paths.events_path.name,
            "frames": paths.frames_path.name,
            "paradigm": paths.paradigm_path.name,
            "presentations": paths.presentations_path.name,
            "snapshot": paths.snapshot_path.name,
            "manifest": paths.manifest_path.name,
            "log": paths.log_path.name,
            "figures": paths.figures_dir.name,
            "session_json": paths.session_json_path.name,
            "rig_copy": paths.rig_copy_path.name,
            "rig_source": paths.rig_source_path.name,
            "rig_merged": paths.rig_merged_path.name,
            "params_copy": paths.params_copy_path.name,
            # The live monitor's two files in figures/, written by its
            # controller at teardown rather than named by SessionPaths.
            "live_monitor_state": f"{paths.figures_dir.name}/{SAVED_STATE}",
            "live_monitor_page": f"{paths.figures_dir.name}/{SAVED_PAGE}",
        }
        assert actual == BASELINE["run_layout"], (
            "The run-directory layout changes only in a major version, with a migration. "
            "Every script anyone wrote to find a run's files depends on these names."
        )

    def test_the_folder_levels_are_unchanged(self, tmp_path):
        # The levels ABOVE a run's files are the layout too: a script that
        # finds runs by walking the data root reads them. Since 2.0 the first
        # level is the experiment's version (docs/data.md has the migration).
        paths = SessionPaths.create(
            tmp_path, "M1", 3, 2, "mib-quest", "20260826", experiment_version="0.4.0"
        )
        assert paths.run_dir.relative_to(tmp_path).as_posix() == BASELINE["run_folder"], (
            "The folders above a run changed. They change only in a major version, with a "
            "migration: every script that walks a data root to find runs depends on them."
        )

    def test_what_a_runs_data_files_start_with_is_unchanged(self, tmp_path):
        # `{base}` in the names above. 2.14 took the task out of it (the run
        # folder names the task), so that a run's paths fit Windows' limit of
        # 260 characters; docs/data.md has the migration.
        paths = SessionPaths.create(
            tmp_path, "M1", 3, 2, "mib-quest", "20260826", experiment_version="0.4.0"
        )
        assert paths.base == BASELINE["run_file_base"], (
            "What a run's data files start with changed. File names change only in a major "
            "version, with a migration."
        )


class TestTrialRecordColumns:
    """The names the framework writes into a trial record.

    Pinned by *driving real trials* rather than by re-typing the names: a
    rename at a write site that misses `TRIAL_RECORD_COLUMNS` leaves the
    declared name unproduced and fails here, at the source, instead of in
    somebody else's analysis a repository away.
    """

    # What the harnesses themselves put on a record, which is an experiment's
    # business rather than the framework's: the condition each serves.
    EXPERIMENT_KEYS = {"condition"}

    def produced(self, record: dict) -> set[str]:
        """A record's framework-written keys: everything but the experiment's
        own columns and the per-event time mirrors."""
        return {
            key for key in record if key not in self.EXPERIMENT_KEYS and not key.startswith("t_")
        }

    def engine_records(self) -> list[dict]:
        """One record per engine-level scenario that writes a column."""
        records = []

        # A completed trial under a marking policy: outcome, completed,
        # success, and the dropped-frame counter at its clean-trial zero.
        harness = EngineHarness(frame_qa=FrameQAConfig(policy="mark_trial"))
        records.append(harness.engine.run_trial(harness.ctx(), [RunForFrames(1, COMPLETED)]).record)

        # An abort carries its reason.
        from alhazen.testing import ScriptedCommands

        harness = EngineHarness(commands=ScriptedCommands([[Command.SKIP_TRIAL]]))
        records.append(harness.engine.run_trial(harness.ctx(), [RunForFrames(5, COMPLETED)]).record)

        # A trial a device health check aborted carries what the device said.
        harness = EngineHarness(
            health_checks=(lambda: HealthFault(FAULT_TRACKER_STOPPED, "no new sample for 60 ms"),)
        )
        records.append(harness.engine.run_trial(harness.ctx(), [RunForFrames(5, COMPLETED)]).record)

        # A trial recycled by frame QA carries what it would have been.
        harness = EngineHarness(
            frame_qa=FrameQAConfig(policy="recycle_trial", max_dropped_fraction=0.1)
        )

        class AlwaysSlow(RunForFrames):
            def on_frame(self, ctx):
                harness.display.next_flip_extra = FRAME_S
                return super().on_frame(ctx)

        records.append(harness.engine.run_trial(harness.ctx(), [AlwaysSlow(3, COMPLETED)]).record)

        # A trial that ends with feedback carries what the subject was told.
        from alhazen.core.trial import PhaseAction
        from alhazen.stimuli.base import NullStimulus
        from alhazen.task.phases import TrialFeedback

        harness = EngineHarness()
        ctx = harness.ctx(stimuli={"fixation": NullStimulus("fixation")})
        phases = [
            RunForFrames(1, PhaseAction.ADVANCE),
            TrialFeedback(verdict=lambda c: True, then=COMPLETED, duration_s=0.0),
        ]
        records.append(harness.engine.run_trial(ctx, phases).record)

        # A flip time that could not be recorded is counted, and the trial
        # runs on.
        class FailsToRecord(RunForFrames):
            def on_enter(self, ctx):
                def fail(t):
                    raise RuntimeError("cannot record")

                ctx.on_next_flip(fail)

        harness = EngineHarness()
        records.append(
            harness.engine.run_trial(harness.ctx(), [FailsToRecord(1, COMPLETED)]).record
        )
        return records

    def session_record(self, tmp_path) -> dict:
        """A whole session's row: the runner's own columns, and a delivery."""
        harness = SessionHarness(
            tmp_path,
            # Two trials: the gap before a trial (iti_before_s) is measured
            # from the second on.
            n_trials=2,
            reward=SimulatedReward(),
            reward_policy=RewardPolicy(
                by_outcome={"COMPLETED": RewardPulses(n_pulses=1, pulse_ms=50)}
            ),
            build_trial=lambda setup: TrialPlan(phases=[RunForFrames(1, COMPLETED)]),
        )
        harness.runner.run()
        return harness.recorder.trials[1]

    def mid_trial_record(self, tmp_path) -> dict:
        """A row from a task that asks for reward mid-trial: its two counts."""
        harness = SessionHarness(
            tmp_path / "mid-trial",
            n_trials=1,
            reward=SimulatedReward(),
            mid_trial_reward=True,
            build_trial=lambda setup: TrialPlan(
                phases=[RequestRewardOnFrames(2, COMPLETED, on_frames=(0,))]
            ),
        )
        harness.runner.run()
        return harness.recorder.trials[0]

    def subject_record(self, tmp_path) -> dict:
        """A row from a session whose params declare who the subject is: its
        `subject_kind` (task/subject_kind.py)."""
        harness = SessionHarness(
            tmp_path / "subject",
            n_trials=1,
            task_params={"subject_kind": "human"},
            build_trial=lambda setup: TrialPlan(phases=[RunForFrames(1, COMPLETED)]),
        )
        harness.runner.run()
        return harness.recorder.trials[0]

    def tracked_record(self, tmp_path) -> dict:
        """A row from a session with an eye tracker: the validation in force."""
        clock = FakeClock()
        harness = SessionHarness(
            tmp_path / "tracked",
            clock=clock,
            tracker=FreshScriptedTracker([(0.0, GazeSample(gx=960.0, gy=540.0, t=0.0))], clock),
            n_trials=1,
            build_trial=lambda setup: TrialPlan(phases=[RunForFrames(1, COMPLETED)]),
        )
        harness.runner.run()
        return harness.recorder.trials[0]

    def written(self, tmp_path) -> set[str]:
        written: set[str] = set()
        for record in self.engine_records():
            written |= self.produced(record)
        written |= self.produced(self.session_record(tmp_path))
        written |= self.produced(self.mid_trial_record(tmp_path))
        written |= self.produced(self.subject_record(tmp_path))
        written |= self.produced(self.tracked_record(tmp_path))
        return written

    def test_every_declared_column_is_actually_written(self, tmp_path):
        written = self.written(tmp_path)

        missing = set(TRIAL_RECORD_COLUMNS) - written
        assert not missing, (
            f"TRIAL_RECORD_COLUMNS declares {sorted(missing)}, which no real trial produced. "
            f"Either a write site was renamed without updating the tuple, or the tuple names "
            f"a column alhazen no longer writes — and an analysis elsewhere is reading it."
        )

    def test_no_column_is_written_without_being_declared(self, tmp_path):
        written = self.written(tmp_path)

        undeclared = written - set(TRIAL_RECORD_COLUMNS)
        assert not undeclared, (
            f"the framework wrote {sorted(undeclared)} onto a trial record without declaring "
            f"it in TRIAL_RECORD_COLUMNS. A column downstream cannot discover is a column it "
            f"will type by hand and get wrong."
        )

    def test_fault_is_on_every_record(self, tmp_path):
        """`fault` is promised on EVERY row — "none" when nothing failed — so
        a reader can select on it rather than on the absence of a value. Every
        scenario above, clean or not, has to carry it with a named value."""
        records = self.engine_records()
        records += [self.session_record(tmp_path), self.mid_trial_record(tmp_path)]
        values = {NO_FAULT, FAULT_DROPPED_FRAMES, FAULT_TRACKER_STOPPED}
        assert [record.get("fault") in values for record in records] == [True] * len(records)
        # The recycle scenario is the one that names a fault.
        assert FAULT_DROPPED_FRAMES in {record["fault"] for record in records}

    def test_no_recorded_column_was_dropped(self):
        missing = set(BASELINE["trial_record_columns"]) - set(TRIAL_RECORD_COLUMNS)
        assert not missing, (
            f"the trial record lost {sorted(missing)}. An analysis in another package reads "
            f"these out of trials.csv; removing one needs a major version and a migration."
        )

    def test_the_csvs_leading_columns_are_declared_ones(self):
        # The recorder orders the trials table by its own list. Two lists of
        # column names in one codebase is exactly the drift this file exists
        # to catch.
        assert set(_LEADING) <= set(TRIAL_RECORD_COLUMNS)


class TestSchemaVersions:
    @pytest.mark.parametrize("name", sorted(BASELINE["schema_versions"]))
    def test_no_schema_version_went_backwards(self, name):
        recorded = BASELINE["schema_versions"][name]
        assert SCHEMA_VERSIONS[name] >= recorded, (
            f"the {name} schema version went from {recorded} to {SCHEMA_VERSIONS[name]}. "
            f"Readers gate on this number; lowering it makes new files claim to be old ones."
        )

    def test_every_schema_version_is_recorded(self):
        # A new on-disk format that nothing pins is a contract by accident.
        # Adding it here is what makes it a contract on purpose.
        assert set(SCHEMA_VERSIONS) == set(BASELINE["schema_versions"]), (
            "a schema version was added or removed without updating tests/fixtures/contracts.json"
        )


class TestCalibrationRecord:
    """What a TRACKPixx3 calibration walk says it measured, as the
    CALIBRATION event and the calibration ledger keep it. A reader of a year
    of sessions asks these fields which calibrations to trust."""

    def record(self) -> dict:
        # The device state as the backend writes it: tests/unit/
        # test_trackpixx_honest_calibration.py reads it off a real walk.
        state = dict.fromkeys(BASELINE["calibration_device_state_fields"])
        return CalibrationResult(
            ok=False,
            layout="HV5",
            n_targets=5,
            eye="left",
            advance="manual",
            t=1.0,
            required_eyes=(CalibrationEye("left", 4, (2,)),),
            other_eyes=(CalibrationEye("right", 5, required=False),),
            targets_verified=True,
            device_state=state,
        ).measurement_record()

    def test_no_recorded_field_was_dropped(self):
        record = self.record()
        assert set(BASELINE["calibration_record_fields"]) <= set(record)
        (eye,) = record["required_eyes"]
        assert set(BASELINE["calibration_required_eye_fields"]) <= set(eye)

    def test_every_field_is_recorded(self):
        # A field nothing pins is a contract by accident.
        record = self.record()
        assert set(record) == set(BASELINE["calibration_record_fields"])
        assert set(record["required_eyes"][0]) == set(BASELINE["calibration_required_eye_fields"])

    def test_an_eye_the_session_does_not_read_is_the_same_record(self):
        # One record type for any calibrated eye: ``required`` says which.
        record = self.record()
        (read,), (other,) = record["required_eyes"], record["other_eyes"]
        assert set(other) == set(read) == set(BASELINE["calibration_required_eye_fields"])
        assert read["required"] is True and other["required"] is False

    def test_a_reader_of_required_eyes_finds_what_it_always_did(self):
        # The eyes the verdict rests on stay where they were, each with the
        # fields it had: the other eye is beside them, never among them.
        (eye,) = self.record()["required_eyes"]
        assert eye["eye"] == "left" and eye["n_measured"] == 4
        assert eye["unmeasured_targets"] == [2]

    def test_a_sampled_target_keeps_every_field(self):
        from alhazen.devices.eyetracker.procedures import target_record
        from alhazen.devices.eyetracker.protocol import TargetShown

        sampled = TargetShown(1, (0.0, 0.0), None, 1.5, sample_scale=1.0)
        shown = TargetShown(2, (0.0, 324.0), None, 2.5)
        first, second = target_record("standard target, still", [sampled, shown])["targets_shown"]
        assert set(first) == set(BASELINE["calibration_target_shown_fields"])
        # A target that was only shown (a validation's, one never accepted)
        # is recorded as it always was.
        assert set(second) == set(BASELINE["calibration_target_shown_fields"]) - {"sample_scale"}

    def test_the_ledger_entry_keeps_every_field(self):
        from alhazen.config.models import EyeTrackerConfig, MonitorConfig
        from alhazen.session.startup_calibration import ledger_entry

        result = CalibrationResult(
            ok=False,
            layout="HV5",
            n_targets=5,
            eye="left",
            advance="manual",
            t=1.0,
            required_eyes=(CalibrationEye("left", 4, (2,)),),
            targets_verified=True,
            device_state={},
        )
        monitor = MonitorConfig(
            width_px=1920, height_px=1080, width_cm=52.0, distance_cm=57.0, refresh_rate_hz=60.0
        )
        entry = ledger_entry(
            result,
            EyeTrackerConfig(backend="viewpixx"),
            monitor,
            subject=None,
            session=None,
            run_dir=None,
        )
        assert set(BASELINE["calibration_record_fields"]) <= set(entry)

    def test_a_tracker_that_measures_none_of_it_writes_none_of_it(self):
        plain = CalibrationResult(
            ok=True, layout="HV5", n_targets=5, eye="left", advance="manual", t=1.0
        )
        assert plain.measurement_record() == {}
