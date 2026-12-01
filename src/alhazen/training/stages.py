"""Curricula: named stages that override a task's parameters.

Shaping an animal means running the same task at a difficulty it can actually
do, and moving that difficulty as it learns. Doing that by editing config
between sessions loses the history; doing it in task code buries the schedule
in a place nobody can read. So a curriculum is data: an ordered list of
stages, each one a set of overrides on the task's own parameters, plus the
criteria for moving on.

The overrides are dotted paths into the params model — ``"timing.hold.ms"`` —
and are re-validated through that model, so a stage that asks for something
the task cannot express fails at session build naming the stage and the path,
rather than producing a session that runs at a difficulty nobody chose.
"""

from __future__ import annotations

import math
from typing import Any

from pydantic import BaseModel, model_validator

from alhazen.config.models import Model
from alhazen.errors import ConfigError

# The keys every criteria-window entry carries, written by the supervisor
# (training/supervisor.py ``observe``) and read by the built-in metrics
# (training/criteria.py). Here, beside the Curriculum, because the
# curriculum's ``record_fields`` must not reuse them.
WINDOW_KEYS = ("outcome", "completed", "success", "rt_ms", "stage")


class Ramp(Model):
    """A parameter that slides from ``start`` to ``end`` as the subject works.

    Progress is counted in *completed* trials within the stage, not in
    attempts or in minutes: a subject who spends twenty minutes not engaging
    has not earned a harder task. The value moves linearly and stops at
    ``end`` — a ramp never overshoots into a difficulty the stage never
    declared.
    """

    param: str  # dotted path into the task params, e.g. "tolerances.fixation_dva"
    start: float
    end: float
    over_completed_trials: int

    @model_validator(mode="after")
    def _valid(self) -> Ramp:
        if self.over_completed_trials < 1:
            raise ValueError("over_completed_trials must be >= 1")
        if not self.param:
            raise ValueError("a ramp needs the parameter path it ramps")
        return self

    def value_at(self, completed_trials: int) -> float:
        """Where this ramp stands after ``completed_trials`` in the stage."""
        progress = min(max(completed_trials / self.over_completed_trials, 0.0), 1.0)
        return self.start + (self.end - self.start) * progress


class BalanceCheck(Model):
    """What a promotion also needs: trials spread evenly over the sides and
    conditions, and a subject that is not answering one side.

    A success rate over a window says nothing about either. A window that
    happened to hold mostly one side, or a subject that always answers
    left on a task that shows left most of the time, reaches a high rate
    without having learned the task. With a ``balance`` block a stage is
    promoted only when, over the completed trials in the window:

    - each of ``keys`` (trial-record fields: the side, a condition factor)
      took at least two values, each on at least ``min_per_level`` trials,
      and the shares of the most and the least frequent value differ by at
      most ``max_imbalance``;
    - with ``min_success_rate``, the success rate on every value of every
      key reaches it, so a subject right on one side only is not promoted;
    - with ``response_key`` (the record field holding what the subject
      chose), no value is chosen more often than it was shown by more than
      ``max_response_bias`` of the trials. The answer must be written in
      the values of ``response_of``, or ``response_labels`` must map each
      answer to one (``{L: left, R: right}``): an answer that is neither
      fails the check, since a bias cannot be read from labels that never
      match.

    Missing values fail the check rather than shrink it. A window where
    most completed trials record no side would otherwise be judged on the
    few that do. ``min_coverage`` is the share of the completed trials that
    must record every key, and ``min_response_coverage`` the share that
    must record both the answer and what was shown. Both default to 1:
    every completed trial. Lower one only where a completed trial may
    rightly have no value (a completed outcome with no answer), to the
    share that must still have one. The report gives the counts
    (``coverage``, ``response``).

    It never demotes: an unbalanced window is a reason to wait, not
    evidence the subject got worse.
    """

    keys: list[str]
    max_imbalance: float = 0.2
    min_per_level: int = 1
    min_success_rate: float | None = None
    response_key: str | None = None
    # Which of `keys` the response chooses among; the first when unset.
    response_of: str | None = None
    max_response_bias: float = 0.2
    # The share of the completed trials that must record each key, and the
    # share that must record both the answer and what was shown.
    min_coverage: float = 1.0
    min_response_coverage: float = 1.0
    # An answer as recorded -> the value of `response_of` it chooses. Unset,
    # answers are recorded in those values already.
    response_labels: dict[str, str] | None = None

    @model_validator(mode="after")
    def _valid(self) -> BalanceCheck:
        if not self.keys or any(not key for key in self.keys):
            raise ValueError("balance needs the record fields to balance over (keys)")
        if len(set(self.keys)) != len(self.keys):
            raise ValueError(f"balance keys repeat: {self.keys}")
        for name in ("max_imbalance", "max_response_bias"):
            if not 0.0 <= getattr(self, name) <= 1.0:
                raise ValueError(f"{name} is a share of the trials, from 0 to 1")
        for name in ("min_coverage", "min_response_coverage"):
            if not 0.0 < getattr(self, name) <= 1.0:
                raise ValueError(
                    f"{name} is the share of completed trials that must have a value, "
                    f"above 0 and up to 1"
                )
        if self.response_key is None and (
            self.response_labels is not None or self.min_response_coverage != 1.0
        ):
            raise ValueError(
                "response_labels and min_response_coverage need response_key, "
                "the field holding the answer"
            )
        if self.response_labels is not None and not self.response_labels:
            raise ValueError("response_labels is empty: leave it out, or map each answer")
        if self.min_per_level < 1:
            raise ValueError("min_per_level must be 1 or more")
        if self.min_success_rate is not None and not 0.0 <= self.min_success_rate <= 1.0:
            raise ValueError("min_success_rate is a rate, from 0 to 1")
        if self.response_of is not None and self.response_of not in self.keys:
            raise ValueError(f"response_of {self.response_of!r} is not one of keys {self.keys}")
        if self.response_of is not None and self.response_key is None:
            raise ValueError("response_of needs response_key, the field holding the answer")
        shadowed = sorted({*self.keys, *self.fields()} & set(WINDOW_KEYS))
        if shadowed:
            raise ValueError(
                f"balance fields {shadowed} would replace the built-in window keys "
                f"{list(WINDOW_KEYS)}"
            )
        return self

    def fields(self) -> list[str]:
        """The trial-record fields the criteria window must keep for this."""
        return [*self.keys, *([self.response_key] if self.response_key else [])]


class StageCriteria(Model):
    """When to move on, judged over a sliding window of recent trials.

    ``window`` is how many recent attempts are considered and ``min_trials``
    how full that window must be before any decision is taken — a criterion
    evaluated on three trials would promote on noise. Every ``promote_when``
    metric must clear its threshold; any single ``demote_when`` metric falling
    to its threshold sends the subject back.
    """

    window: int = 100
    min_trials: int = 50
    promote_when: dict[str, float] = {}  # metric name -> value it must reach (>=)
    demote_when: dict[str, float] = {}  # metric name -> value that sends it back (<=)
    # Balance over sides and conditions and no response bias, needed for a
    # promotion as well as promote_when. Unset, neither is checked.
    balance: BalanceCheck | None = None

    @model_validator(mode="after")
    def _valid(self) -> StageCriteria:
        if self.window < 1:
            raise ValueError("window must be >= 1")
        if self.min_trials < 1:
            raise ValueError("min_trials must be >= 1")
        if self.min_trials > self.window:
            raise ValueError(
                f"min_trials ({self.min_trials}) cannot exceed window ({self.window}) — "
                f"the window would never be full enough to decide anything"
            )
        return self


class Stage(Model):
    """One step of a curriculum."""

    name: str
    # Dotted path -> value, applied to the task's params for this stage.
    overrides: dict[str, Any] = {}
    # Multiplies the task's reward policy while this stage is current: early
    # stages usually pay more per trial than the final task does.
    reward_scale: float = 1.0
    ramps: list[Ramp] = []
    criteria: StageCriteria = StageCriteria()

    @model_validator(mode="after")
    def _valid(self) -> Stage:
        if not self.name:
            raise ValueError("a stage needs a name — it is recorded on every trial")
        if not math.isfinite(self.reward_scale):
            raise ValueError(f"stage {self.name!r} reward_scale must be finite")
        if self.reward_scale < 0:
            raise ValueError("reward_scale must be >= 0")
        ramped = [ramp.param for ramp in self.ramps]
        clash = sorted(set(ramped) & set(self.overrides))
        if clash:
            # A path that is both fixed and ramped has two answers; whichever
            # won would be an implementation detail rather than a decision.
            raise ValueError(
                f"stage {self.name!r} both overrides and ramps {clash} — a parameter can "
                f"be set or ramped, not both"
            )
        return self


class Curriculum(Model):
    """An ordered list of stages. Names are unique; order is the progression."""

    stages: list[Stage]
    # Whether promotion past the last stage ends the session. Off by default:
    # a subject that has finished its curriculum usually keeps working at the
    # final stage until the experimenter stops.
    stop_when_complete: bool = False
    # The trial-record field holding the reaction time ``mean_rt_ms`` reads.
    # The phases that measure one let the task rename it (``rt_record_key``
    # on the gaze and response phases), so the curriculum has to be told the
    # same name. Whatever it is called on the row, the criteria window keeps
    # it as ``rt_ms``, so a state file written before this setting existed
    # means the same thing after it.
    rt_key: str = "rt_ms"
    # Further trial-record fields copied into each criteria-window entry, for
    # an experiment's own metric (``register_metric``) to read. Only these:
    # the window is saved in the subject's hand-editable state file, and a
    # whole trial record per attempt would bury it.
    record_fields: list[str] = []

    @model_validator(mode="after")
    def _valid(self) -> Curriculum:
        if not self.stages:
            raise ValueError("a curriculum needs at least one stage")
        if not self.rt_key:
            raise ValueError("rt_key names the record field holding the RT; it cannot be empty")
        shadowed = sorted(set(self.record_fields) & set(WINDOW_KEYS))
        if shadowed:
            # Copied in under their own names, these would overwrite what the
            # built-in metrics read — a record column called "completed"
            # would silently redefine completed_rate.
            raise ValueError(
                f"record_fields {shadowed} would replace the built-in window keys "
                f"{list(WINDOW_KEYS)}; the RT is chosen with rt_key instead"
            )
        names = [stage.name for stage in self.stages]
        if len(set(names)) != len(names):
            duplicates = sorted({name for name in names if names.count(name) > 1})
            raise ValueError(f"stage names must be unique; repeated: {duplicates}")
        return self

    def index_of(self, name: str) -> int:
        """Position of a named stage, or a loud error listing what exists —
        a persisted state naming a stage that has since been renamed must not
        silently restart the subject at stage 0."""
        for index, stage in enumerate(self.stages):
            if stage.name == name:
                return index
        raise ConfigError(
            f"stage {name!r} is not in this curriculum (stages: "
            f"{[stage.name for stage in self.stages]})"
        )


def apply_stage(params: BaseModel, stage: Stage, completed_in_stage: int = 0) -> BaseModel:
    """The task's parameters as this stage wants them.

    Overrides first, then ramps, then one re-validation through the params
    model itself — so a stage cannot produce a parameter set the task would
    have rejected had it come from a file. The error names the stage and the
    path, because "validation failed" is useless when a curriculum has six
    stages and forty overrides between them.
    """
    data = params.model_dump()
    for path, value in stage.overrides.items():
        _set_path(data, path, value, stage.name)
    for ramp in stage.ramps:
        _set_path(data, ramp.param, ramp.value_at(completed_in_stage), stage.name)
    try:
        return type(params).model_validate(data)
    except Exception as error:  # pydantic ValidationError, or a model's own
        paths = sorted({*stage.overrides, *(ramp.param for ramp in stage.ramps)})
        raise ConfigError(
            f"stage {stage.name!r} produced parameters the task rejects (it sets {paths}):\n{error}"
        ) from error


def ramped_values(stage: Stage, completed_in_stage: int) -> dict[str, float]:
    """This stage's ramp values right now, for stamping on the trial record.

    Without these on the row, a training session's data cannot be analysed
    afterwards: "stage 2" says nothing about how hard the task was at trial
    40 versus trial 400 of that stage.
    """
    return {ramp.param: ramp.value_at(completed_in_stage) for ramp in stage.ramps}


def _set_path(data: dict[str, Any], path: str, value: Any, stage_name: str) -> None:
    """Write a dotted path into a nested dict, refusing to invent structure.

    A path that does not already exist in the params dump is a typo — the
    model would reject an unknown key anyway (``extra="forbid"``), but the
    error there names the field without saying which stage asked for it.
    """
    parts = path.split(".")
    cursor: Any = data
    for part in parts[:-1]:
        if not isinstance(cursor, dict) or part not in cursor:
            raise ConfigError(
                f"stage {stage_name!r} overrides {path!r}, but {part!r} is not a "
                f"parameter of this task"
            )
        cursor = cursor[part]
    leaf = parts[-1]
    if not isinstance(cursor, dict) or leaf not in cursor:
        raise ConfigError(
            f"stage {stage_name!r} overrides {path!r}, but {leaf!r} is not a parameter of this task"
        )
    cursor[leaf] = value
