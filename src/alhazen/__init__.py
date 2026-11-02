"""alhazen — a framework for building and running vision science experiments.

The curated import surface an experiment package uses day to day. Everything
here is re-exported from its home module; the homes are the API reference.

An experiment normally needs four of these: ``Task`` (subclass it),
``outcomes`` (declare them), ``EventSchema`` (declare those too), and
``build_session(task=...)``. Phases come from ``alhazen.task.phases`` and
schedulers from ``alhazen.paradigms``, which are namespaces rather than
re-exports because a task imports a handful of them by name.
"""

from alhazen.config.models import (
    DatabaseConfig,
    DevicesConfig,
    DisplayConfig,
    Duration,
    EyeTrackerConfig,
    FrameQAConfig,
    LiveMonitorConfig,
    Model,
    MonitorConfig,
    PhotodiodeConfig,
    RewardHwConfig,
    RewardPulses,
    RigConfig,
    SessionConfig,
    SessionInfo,
    SyncHwConfig,
)
from alhazen.config.sections import section
from alhazen.core.engine import QuitRequested, TrialEngine, TrialResult
from alhazen.core.events import Event, EventBus, EventSchema
from alhazen.core.trial import (
    ABORTED,
    DROPPED_FRAMES,
    PAUSED,
    TRIAL_RECORD_COLUMNS,
    CircleRegion,
    InputFrame,
    Outcome,
    OutcomeSet,
    Phase,
    PhaseAction,
    TrialContext,
    outcomes,
)
from alhazen.display.screen import Screen
from alhazen.errors import (
    AlhazenError,
    ConfigError,
    DataError,
    DisplayError,
    FrameQAError,
    RewardError,
    RewardRequestError,
    SessionError,
    SyncError,
    TrackerError,
)
from alhazen.live_monitor import LiveMonitorPanel, LiveMonitorSpec
from alhazen.paradigms.base import Condition, SimpleSequence, TrialSource
from alhazen.paradigms.config import SchedulerConfig
from alhazen.session.builder import build_session
from alhazen.session.database import DeviceSample, ExperimentDatabase
from alhazen.session.runner import SessionRunner
from alhazen.task.choices import Choice, Frame, Readout, StreamItem
from alhazen.task.plan import BuildTrial, TrialPlan, TrialSetup
from alhazen.task.reward_policy import RewardPolicy
from alhazen.task.subject_kind import SubjectKind, SubjectParams
from alhazen.task.task import Task
from alhazen.training.stages import Curriculum, Ramp, Stage, StageCriteria
from alhazen.version import get_version

__version__ = get_version()

__all__ = [
    "ABORTED",
    "DROPPED_FRAMES",
    "PAUSED",
    "TRIAL_RECORD_COLUMNS",
    "AlhazenError",
    "build_session",
    "BuildTrial",
    "Choice",
    "CircleRegion",
    "Condition",
    "ConfigError",
    "Curriculum",
    "DataError",
    "DatabaseConfig",
    "DevicesConfig",
    "DisplayConfig",
    "DisplayError",
    "DeviceSample",
    "Duration",
    "Event",
    "EventBus",
    "EventSchema",
    "ExperimentDatabase",
    "EyeTrackerConfig",
    "Frame",
    "FrameQAConfig",
    "FrameQAError",
    "InputFrame",
    "LiveMonitorConfig",
    "LiveMonitorPanel",
    "LiveMonitorSpec",
    "Model",
    "MonitorConfig",
    "Outcome",
    "outcomes",
    "OutcomeSet",
    "Phase",
    "PhaseAction",
    "PhotodiodeConfig",
    "QuitRequested",
    "Readout",
    "Ramp",
    "RewardError",
    "RewardHwConfig",
    "RewardPolicy",
    "RewardPulses",
    "RewardRequestError",
    "RigConfig",
    "SchedulerConfig",
    "Screen",
    "section",
    "SessionConfig",
    "SessionError",
    "SessionInfo",
    "SessionRunner",
    "SimpleSequence",
    "Stage",
    "StageCriteria",
    "StreamItem",
    "SubjectKind",
    "SubjectParams",
    "SyncError",
    "SyncHwConfig",
    "Task",
    "TrackerError",
    "TrialContext",
    "TrialEngine",
    "TrialPlan",
    "TrialResult",
    "TrialSetup",
    "TrialSource",
]
