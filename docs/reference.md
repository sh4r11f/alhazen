# API reference

Module documentation is generated from docstrings. The member lists below
are maintained explicitly and checked against imports by the test suite;
they define which names are public.

**What is public.** Exactly the names on this page: everything exported from
`alhazen` (the first section below), and the members each module's entry
lists. A listed class comes with its methods and attributes, except those
starting with `_`. Nothing else is public, even without a leading underscore:

- a name that a listed module defines but that its entry does not list — a
  formatting helper, a tuning constant, a real device backend's class — is
  internal. It may change or disappear in any release, without a
  deprecation;
- so is everything in a module that is not on this page;
- a subpackage that re-exports a listed name for a shorter import
  (`from alhazen.scenes import load_scene`) hands out the same public object,
  but a subpackage's `__all__` does not by itself make a name public. It
  holds only names this page lists for that subpackage or its modules; an
  internal name the subpackage imports stays importable from it, but is not
  exported.

The lists are what experiments built on alhazen actually import, what
`examples/`, the `alhazen new` template and the snippets in these docs use,
and what the guides tell a task author to call, subclass or implement.
Everything else stays importable, at the importer's own risk.
`tests/unit/test_docs_snippets.py` fails when a listed name no longer exists,
so a public name cannot be renamed or removed without this page — and the
version number — noticing; it also fails when a subpackage's `__all__`
exports a name this page does not list. A deprecated name keeps working
until the next major version removes it, and until then it warns, naming
that version and the replacement (`alhazen._deprecation`; the policy is §4 of
[Versioning and releases](versioning.md)).

## The top-level package

The names an experiment imports directly.

::: alhazen
    options:
      members: [ABORTED, DROPPED_FRAMES, PAUSED, TRIAL_RECORD_COLUMNS, AlhazenError,
        build_session, BuildTrial, Choice, CircleRegion, Condition, ConfigError, Curriculum,
        DataError, LiveMonitorConfig, DatabaseConfig, LiveMonitorPanel, LiveMonitorSpec,
        DevicesConfig, DisplayConfig, DisplayError, DeviceSample, Duration, Event,
        EventBus, EventSchema, ExperimentDatabase, EyeTrackerConfig, Frame, FrameQAConfig,
        FrameQAError, InputFrame, Model, MonitorConfig, Outcome, outcomes, OutcomeSet,
        Phase, PhaseAction, PhotodiodeConfig, QuitRequested, Ramp, Readout, RewardError,
        RewardHwConfig, RewardPolicy, RewardPulses, RewardRequestError, RigConfig,
        SchedulerConfig, Screen, section, SessionConfig, SessionError, SessionInfo,
        SessionRunner, SimpleSequence, Stage, StageCriteria, StreamItem, SubjectKind, SubjectParams,
        SyncError, SyncHwConfig,
        Task, TrackerError, TrialContext, TrialEngine, TrialPlan, TrialResult,
        TrialSetup, TrialSource, __version__]
      show_root_heading: false
      show_source: false
      summary: true

## Running a session

::: alhazen.session.builder
    options:
      members: [build_session, make_input_provider, make_gaze_input_provider,
        validate_event_names]

::: alhazen.session.runner
    options:
      members: [SessionRunner, host_overlay_shapes]

::: alhazen.session.identity
    options:
      members: [RunIdentity, SourceFile, SESSION_JSON_SCHEMA_VERSION]

::: alhazen.session.pause
    options:
      members: [build_pause_menu, run_pause_menu, PauseMenu]

::: alhazen.session.recorder
    options:
      members: [DataRecorder, ordered_trial_columns]

::: alhazen.session.checks
    options:
      members: [CheckResult, check_rig]

::: alhazen.session.checkout
    options:
      members: [CheckoutRecord, build_record, read_record, differences]

::: alhazen.session.database
    options:
      members: [DeviceSample, ExperimentDatabase]

## Starting a session in a mode

The six modes and the hooks a task fills in for them; [docs/modes.md](modes.md)
explains each.

::: alhazen.cli.modes
    options:
      members: [run_experiment]

::: alhazen.modes
    options:
      members: [Mode]

::: alhazen.modes.session
    options:
      members: [ModeSession, build_mode_session, rig_for_mode, next_run]

::: alhazen.modes.rehearsal
    options:
      members: [rehearsal_root]

::: alhazen.modes.simulation
    options:
      members: [Simulation]

::: alhazen.modes.gaze_noise
    options:
      members: [GazeNoise]

::: alhazen.modes.demo
    options:
      members: [DemoSetup, DemoView, DemoControl, DemoState, run_demo, RESERVED_KEYS,
        BUILT_IN_KEYS, CAPTION_Y_FRACTION, KEYS_X_FRACTION, KEYS_Y_FRACTION,
        KEYS_HEIGHT_SCALE, KEYS_TOGGLE_KEY, StimulusExtent, Box, TextPlacement,
        DemoLayout, demo_layout, furniture_height]

::: alhazen.modes.movie
    options:
      members: [MovieSetup, MovieClip, run_movie, record_clip, scale_frame, to_uint8]

## Writing a task

::: alhazen.task.task
    options:
      members: [Task, params_source]

::: alhazen.task.plan
    options:
      members: [TrialSetup, TrialPlan, BuildTrial]

::: alhazen.task.site
    options:
      members: [SitePlacement, place_site, require_site]

::: alhazen.config.site
    options:
      members: [Site, SiteSource]

::: alhazen.task.choices
    options:
      members: [Choice, Frame, StreamItem, Readout, trial_result, match_choice,
        choice_labels, default_line]

::: alhazen.task.schematic
    options:
      members: [region_shapes, fixation_mark, arrow, corner_marks, grating_bars,
        annulus, letter_grid, dot_sample, probe_boxes]

::: alhazen.display.schematic
    options:
      members: [Circle, Rect, Line, Polygon, Dots, Label, Text, psychopy_rgb_to_hex]


::: alhazen.task.reward_policy
    options:
      members: [RewardPolicy]

::: alhazen.task.subject_kind
    options:
      members: [SubjectKind, SubjectParams, subject_kind_of, reward_for, opens_reward_line]

::: alhazen.task.phases
    options:
      members: [AcquireFixation, AdjustmentLoop, Blank, Feedback, FrameSequence,
        HoldFixation, LandingCheck, LandingSample, ResponseWindow, StimulusResponse,
        TrialFeedback]

::: alhazen.task.phases.simple
    options:
      members: [SUCCESS_COLOR, FAILURE_COLOR]

::: alhazen.task.live
    options:
      members: [LiveWiring, LiveAnalysis]

## The trial engine

::: alhazen.core.engine
    options:
      members: [TrialEngine, TrialResult, QuitRequested]

::: alhazen.core.trial
    options:
      members: [Outcome, OutcomeSet, outcomes, PAUSED, ABORTED, DROPPED_FRAMES,
        TRIAL_RECORD_COLUMNS, NO_FAULT, FAULT_DROPPED_FRAMES, FAULT_TRACKER_STOPPED,
        FAULT_REWARD_LINE, HealthFault, lost_to_fault, CircleRegion, InputFrame, PhaseAction, Phase,
        TrialContext]

::: alhazen.core.events
    options:
      members: [Event, EventBus, EventSchema, RESERVED_EVENTS]

::: alhazen.core.commands
    options:
      members: [Command, CommandSource, DEFAULT_KEYMAP]

::: alhazen.core.clock
    options:
      members: [Clock, MonotonicClock]

::: alhazen.core.rng
    options:
      members: [STREAMS, spawn_streams]

## Scheduling trials

::: alhazen.paradigms.base
    options:
      members: [Condition, TrialSource, SimpleSequence]

::: alhazen.paradigms.config
    options:
      members: [SchedulerConfig, StaircaseConfig, QuestConfig, BlockConfig]

::: alhazen.paradigms.constant
    options:
      members: [ConstantStimuli]

::: alhazen.paradigms.staircase
    options:
      members: [UpDownStaircase, InterleavedStaircases]

::: alhazen.paradigms.questplus
    options:
      members: [QuestPlus]

::: alhazen.paradigms.adjustment
    options:
      members: [AdjustmentTrials]

::: alhazen.paradigms.blocks
    options:
      members: [BlockPlan]

::: alhazen.paradigms
    options:
      members: [balanced_partners]

## Training curricula

::: alhazen.training.stages
    options:
      members: [Ramp, StageCriteria, BalanceCheck, Stage, Curriculum]

::: alhazen.training.criteria
    options:
      members: [register_metric, completed_rate, success_rate, mean_rt_ms, balance_report]

## Training ladders

A ladder is the stages a monkey climbs to an experiment's final task, run
one stage per session in training mode (`--mode training --stage <id>`);
see docs/design/training-mode.md.

::: alhazen.training.ladder
    options:
      members: [Ladder, LadderStage, StageReward, load_ladder, resolve_stage]

::: alhazen.training.history
    options:
      members: [ladder_history]

## Configuration

::: alhazen.config.models
    options:
      members: [Model, Duration, Foreperiod, ErrorTimeout, MonitorConfig, FrameQAConfig,
        PhotodiodeConfig,
        DisplayConfig, LiveMonitorConfig, DatabaseConfig, SELF_DRIVEN_CALIBRATION_TYPES,
        EyeTrackerConfig, RewardHwConfig, SyncHwConfig, RewardPulses, RecordingConfig,
        SpikeSourceConfig, DevicesConfig, RigConfig, SessionInfo, SessionConfig]

::: alhazen.config.sections
    options:
      members: [SECTIONS, SECTION_KEY, section]

::: alhazen.config.loader
    options:
      members: [load_model, load_rig, load_params, build_session_config]

::: alhazen.config.rigs
    options:
      members: [RigRef, resolve_rig, list_rigs, shared_rig_files]

::: alhazen.config.snapshot
    options:
      members: [build_provenance]

::: alhazen.config.experiment
    options:
      members: [Experiment, find_experiment, session_experiment, ExperimentTitle, experiment_title, StimulusDeclaration, experiment_stimuli]

## Display and stimuli

::: alhazen.display.backend
    options:
      members: [DisplayBackend]

::: alhazen.display.screen
    options:
      members: [Screen]

::: alhazen.display.frames
    options:
      members: [FrameRecord, TrialFrameSummary, FrameMonitor, FrameTimeline, FramePeriod,
        measure_frame_period, measure_display_timing]

::: alhazen.display.simulated
    options:
      members: [SimulatedDisplay]

::: alhazen.display.psychopy_backend
    options:
      members: [PsychoPyDisplay]

::: alhazen.display.text
    options:
      members: [reflow]

::: alhazen.stimuli.base
    options:
      members: [Stimulus, NullStimulus]

::: alhazen.stimuli.fixation
    options:
      members: [make_fixation]

::: alhazen.stimuli.preview
    options:
      members: [StimulusImage, declared_stimuli, write_preview]

::: alhazen.stimuli.image
    options:
      members: [ImageStimulus, SimulatedImageStimulus, make_image, PaintedDisc, timeline_frames]

::: alhazen.stimuli.imageset
    options:
      members: [ImageSet, PreparationSettings, load_image_set, item_codes, session_item_codes, session_item_set]

::: alhazen.stimuli.imageprep
    options:
      members: [SourceImage, prepare_image, prepare_image_set, check_image_set]

::: alhazen.stimuli.generators
    options:
      members: [gabor, walsh_pattern]

## Scenes

::: alhazen.scenes.loader
    options:
      members: [load_scene, scene_param_names, scene_time_dependence]

::: alhazen.scenes.model
    options:
      members: [Scene]

::: alhazen.scenes.render
    options:
      members: [SceneStimulus, headless_render]

::: alhazen.scenes.presentation
    options:
      members: [FrameBudget, check_frame_budget, trial_scene_seed]

## Devices

Each device class is a protocol and the values it hands over. The real
backends (`nidaq`, `eyelink`, `viewpixx`, `spikeglx`, …) are chosen by the rig
config and built by the session, so their classes are internal; the stand-ins
listed here are public because tests and the rehearsal modes construct them.

::: alhazen.devices.eyetracker.protocol
    options:
      members: [GazeSample, CalibrationTarget, CalibrationResult, CameraEye,
        CameraFrame, HostShape, EyeTracker]

::: alhazen.devices.eyetracker.messages
    options:
      members: [TrackerMessageSubscriber]

::: alhazen.devices.eyetracker.procedures
    options:
      members: [GazeCorrection]

::: alhazen.devices.reward
    options:
      members: [RewardDispenser, SimulatedReward]

::: alhazen.devices.sync
    options:
      members: [SyncOutput, SimulatedSync]

::: alhazen.devices.response
    options:
      members: [ResponseSample, ResponseDevice]

::: alhazen.devices.recording
    options:
      members: [RecordingSystem]

::: alhazen.devices.spikes
    options:
      members: [SpikeBatch, SpikeSource, SimulatedSpikeSource]

::: alhazen.devices.automated
    options:
      members: [AutomatedGazeTracker, AutomatedResponse]

## Neural arithmetic

::: alhazen.neural.rfmap
    options:
      members: [ProbeGrid, RFAccumulator]

## Data on disk

The folder layout these read and write, and what each file in a run folder
is for: [data layout](data.md).

::: alhazen.data.paths
    options:
      members: [RunFolder, find_runs]

::: alhazen.data.manifest
    options:
      members: [write_manifest, add_to_manifest, verify_manifest]

::: alhazen.data.presentations
    options:
      members: [PresentationEvents, ItemSet, assign_item_codes, PRESENTATION_COLUMNS]

::: alhazen.data.exposure
    options:
      members: [ExposureView, ExposureLedger, record_run_exposure, read_exposure]

## Analysis

::: alhazen.analysis.io.session
    options:
      members: [RunData, load_run, event_payloads]

::: alhazen.analysis.io.spikeglx
    options:
      members: [parse_meta, sample_rate_hz, channel_count, has_digital_word, n_samples,
        memmap_bin, digital_word_edges, analog_channel, find_run_files]

::: alhazen.analysis.io.kilosort
    options:
      members: [SpikeData, read_kilosort]

::: alhazen.analysis.io.eyelink
    options:
      members: [EyeLinkRecording, EyeSamples, ensure_asc, read_asc]

::: alhazen.analysis.io.viewpixx
    options:
      members: [REAL_HEADER, file_columns, DEFAULT_COLUMNS, GazeFrame, ClockFit,
        RecordingViews, GazeRecording, BinocularRecording, read_run, read_run_binocular,
        fit_clock, event_times]

::: alhazen.analysis.saccades
    options:
      members: [SaccadeParams, SaccadeDetection, detect_saccades, saccade_onsets,
        parser_onsets, eyelink_onsets, viewpixx_onsets, compare_onsets,
        compare_with_window_exit, ONSET_STATUSES, PARSER_STATUSES]

::: alhazen.analysis.visual_angle
    options:
      members: [linear_to_visual_angle, visual_angle_to_linear, eccentricity, separation,
        visual_angle_model, require_linear]

::: alhazen.analysis.sync
    options:
      members: [AlignmentFit, event_bit_map, align_run, fit_alignment]

::: alhazen.analysis.presentations
    options:
      members: [PresentationOptions, PresentationRecovery, TrialReconciliation,
        PresentationFault]

::: alhazen.analysis.results
    options:
      members: [ResultsBundle]

## The live monitor

::: alhazen.live_monitor.spec
    options:
      members: [LiveMonitorPanel, LiveMonitorSpec]

::: alhazen.live_monitor.panels
    options:
      members: [panel_payload]

::: alhazen.live_monitor.heatmap
    options:
      members: [check_heatmap]

## Figures

::: alhazen.plotting.theme
    options:
      members: [context, figure, save, figure_size_in, zero_line, PALETTE, RAMP]

::: alhazen.plotting.panels
    options:
      members: [draw_panel]

::: alhazen.plotting.figures
    options:
      members: [section_figures, section_figure, by_section]

Until 1.8 the live monitor was "the dashboard". The old spellings
(`alhazen.dashboard`, `DashboardSpec`, `DashboardPanel`, `DashboardConfig`)
warned through 1.9 and 1.10 and were removed in 2.0; the table in
[live monitor](live_monitor.md) maps each to its replacement.

## Testing helpers

The public fakes an experiment package uses to test its own task.

::: alhazen.testing
    options:
      members: [FakeClock, FakeDisplay, VsyncDisplay, FakeStimulus, ScriptedCommands,
        ScriptedInputs, EventCollector, ScriptedReward]

The sorted-spike publisher is a fake of a different kind: not a device a
session builds, but the external sorter a session *subscribes to*. See
[docs/pre-session-checkout.md](pre-session-checkout.md) for the rehearsal it
makes possible.

::: alhazen.testing.observer
    options:
      members: [ReferenceObserver, run_observer]

::: alhazen.testing.sorter
    options:
      members: [SorterSim, SortedSpikePublisher]

## Building an experiment from a description

[Building an experiment from a description](agent.md) is the guide.

::: alhazen.agent.builder
    options:
      members: [build, Built]

::: alhazen.agent.attachments
    options:
      members: [Attachment]

::: alhazen.agent.isolated
    options:
      members: [Checker]

::: alhazen.agent.drafts
    options:
      members: [DraftStopped]

::: alhazen.agent.providers
    options:
      members: [ProviderError]

## Comparing two implementations

[Evidence and comparison](tune.md) and [Reviewing a candidate](tune-review.md) are the
guides.

::: alhazen.agent.tuning.evidence
    options:
      members: [collect, load, Evidence, Limits]

::: alhazen.agent.tuning.compare
    options:
      members: [compare, Row]

::: alhazen.agent.tuning.golden
    options:
      members: [load, Golden, Expected, GoldenError, files_sha256, apply_fault]

::: alhazen.agent.tuning.rubric
    options:
      members: [ITEMS, Item, Score, score]

::: alhazen.agent.tuning.review
    options:
      members: [build_request, review, Budget, Request, Review, ReviewInvalid]

::: alhazen.agent.tuning.validation
    options:
      members: [review_candidate, validate, Reviewer, Settings, Validation]

## Errors

::: alhazen.errors
    options:
      members: [AlhazenError, ConfigError, DisplayError, DataError, FrameQAError,
        SessionError, TrackerError, RewardError, RewardRequestError, SyncError,
        SpikeSourceError]