"""alhazen — a framework for building and running vision science experiments.

The curated import surface an experiment package uses day to day. Everything
here is re-exported from its home module; the homes are the API reference.

An experiment normally needs four of these: ``Task`` (subclass it),
``outcomes`` (declare them), ``EventSchema`` (declare those too), and
``build_session(task=...)``. Phases come from ``alhazen.task.phases`` and
schedulers from ``alhazen.paradigms``, which are namespaces rather than
re-exports because a task imports a handful of them by name.


Nothing here is imported until it is asked for (PEP 562): ``from alhazen
import Task`` loads ``alhazen.task.task`` then, and a command that needs none
of this (``alhazen dashboard``, whose every start a person waits for) does
not pay for the session machinery, pandas and the device backends first.
"""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

from alhazen.version import get_version

if TYPE_CHECKING:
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

__version__ = get_version()

# Each public name and the module it lives in. `__all__` below is this
# table's names, in the same order.
_HOMES = {
    "ABORTED": "alhazen.core.trial",
    "DROPPED_FRAMES": "alhazen.core.trial",
    "PAUSED": "alhazen.core.trial",
    "TRIAL_RECORD_COLUMNS": "alhazen.core.trial",
    "AlhazenError": "alhazen.errors",
    "build_session": "alhazen.session.builder",
    "BuildTrial": "alhazen.task.plan",
    "Choice": "alhazen.task.choices",
    "CircleRegion": "alhazen.core.trial",
    "Condition": "alhazen.paradigms.base",
    "ConfigError": "alhazen.errors",
    "Curriculum": "alhazen.training.stages",
    "DataError": "alhazen.errors",
    "DatabaseConfig": "alhazen.config.models",
    "DevicesConfig": "alhazen.config.models",
    "DisplayConfig": "alhazen.config.models",
    "DisplayError": "alhazen.errors",
    "DeviceSample": "alhazen.session.database",
    "Duration": "alhazen.config.models",
    "Event": "alhazen.core.events",
    "EventBus": "alhazen.core.events",
    "EventSchema": "alhazen.core.events",
    "ExperimentDatabase": "alhazen.session.database",
    "EyeTrackerConfig": "alhazen.config.models",
    "Frame": "alhazen.task.choices",
    "FrameQAConfig": "alhazen.config.models",
    "FrameQAError": "alhazen.errors",
    "InputFrame": "alhazen.core.trial",
    "LiveMonitorConfig": "alhazen.config.models",
    "LiveMonitorPanel": "alhazen.live_monitor",
    "LiveMonitorSpec": "alhazen.live_monitor",
    "Model": "alhazen.config.models",
    "MonitorConfig": "alhazen.config.models",
    "Outcome": "alhazen.core.trial",
    "outcomes": "alhazen.core.trial",
    "OutcomeSet": "alhazen.core.trial",
    "Phase": "alhazen.core.trial",
    "PhaseAction": "alhazen.core.trial",
    "PhotodiodeConfig": "alhazen.config.models",
    "QuitRequested": "alhazen.core.engine",
    "Readout": "alhazen.task.choices",
    "Ramp": "alhazen.training.stages",
    "RewardError": "alhazen.errors",
    "RewardHwConfig": "alhazen.config.models",
    "RewardPolicy": "alhazen.task.reward_policy",
    "RewardPulses": "alhazen.config.models",
    "RewardRequestError": "alhazen.errors",
    "RigConfig": "alhazen.config.models",
    "SchedulerConfig": "alhazen.paradigms.config",
    "Screen": "alhazen.display.screen",
    "section": "alhazen.config.sections",
    "SessionConfig": "alhazen.config.models",
    "SessionError": "alhazen.errors",
    "SessionInfo": "alhazen.config.models",
    "SessionRunner": "alhazen.session.runner",
    "SimpleSequence": "alhazen.paradigms.base",
    "Stage": "alhazen.training.stages",
    "StageCriteria": "alhazen.training.stages",
    "StreamItem": "alhazen.task.choices",
    "SubjectKind": "alhazen.task.subject_kind",
    "SubjectParams": "alhazen.task.subject_kind",
    "SyncError": "alhazen.errors",
    "SyncHwConfig": "alhazen.config.models",
    "Task": "alhazen.task.task",
    "TrackerError": "alhazen.errors",
    "TrialContext": "alhazen.core.trial",
    "TrialEngine": "alhazen.core.engine",
    "TrialPlan": "alhazen.task.plan",
    "TrialResult": "alhazen.core.engine",
    "TrialSetup": "alhazen.task.plan",
    "TrialSource": "alhazen.paradigms.base",
}


_SUBPACKAGES = frozenset(
    {
        "_atomic",
        "config",
        "core",
        "data",
        "devices",
        "display",
        "errors",
        "live_monitor",
        "neural",
        "paradigms",
        "session",
        "stimuli",
        "task",
        "training",
    }
)


def __getattr__(name: str) -> Any:
    home = _HOMES.get(name)
    if home is None:
        if name in _SUBPACKAGES:
            # ``import alhazen; alhazen.task`` worked while the names above
            # were imported eagerly, and still does.
            return import_module(f"{__name__}.{name}")
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(home), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted({*globals(), *_HOMES, *_SUBPACKAGES})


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
