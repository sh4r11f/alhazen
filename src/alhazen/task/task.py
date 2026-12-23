"""Task: the one object an experiment writes.

Everything a session needs from an experiment — its name, its event
vocabulary, its outcomes, its params model and the file its params come from,
its reward policy, how it builds a trial, what it schedules and what its
subject reads before trial one — arrives through one subclass instead of loose
callables. ``build_session(task=...)`` reads it all from there, and so does
every entry point that starts a session (``alhazen run``, an experiment's
``run.py``), because the subclass is the one thing all of them are handed: an
installed package's entry point names only the class.

The class attributes are declarations, checked once when the subclass is
defined rather than at the first trial: a task missing its outcomes is a
programming error the experimenter should meet while writing the file, not
with a subject waiting.
"""

from __future__ import annotations

import inspect
import os
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

import numpy as np
from pydantic import BaseModel

from alhazen.config.models import Model
from alhazen.core.events import EventSchema
from alhazen.core.trial import OutcomeSet
from alhazen.data.exposure import ExposureView
from alhazen.data.presentations import ItemSet, PresentationEvents
from alhazen.display.background import WINDOW_BACKGROUND
from alhazen.errors import ConfigError
from alhazen.live_monitor.spec import LiveMonitorSpec
from alhazen.paradigms.base import Condition, TrialSource
from alhazen.paradigms.config import SchedulerConfig, make_scheduler
from alhazen.task.duration import Schedule, TrialTiming, default_schedule
from alhazen.task.plan import TrialPlan, TrialSetup
from alhazen.task.reward_policy import RewardPolicy
from alhazen.task.subject_kind import SubjectKind, reward_for, subject_kind_of

if TYPE_CHECKING:  # annotations only: the task layer never parses a command line
    import argparse


class Task:
    """Subclass per experiment task.

    Required class attributes: ``name``, ``events``, ``outcomes``,
    ``params_model``. Optional: ``reward``, ``mid_trial_reward``. Required
    override: ``build_trial``. Everything else has a default that does the
    obvious thing for a single-condition task — except ``instructions``,
    whose default is "not declared", and which a run-mode session warns
    about until the task says what its subject reads (see that method).
    ``default_params`` and ``params_hook`` are classmethods, because they
    decide the params the task is built with and so run before it exists.
    """

    name: ClassVar[str]
    events: ClassVar[EventSchema]
    outcomes: ClassVar[OutcomeSet]
    params_model: ClassVar[type[Model]]
    reward: ClassVar[RewardPolicy | None] = None
    # Whether a phase asks for juice while a trial runs
    # (``ctx.request_reward``), on top of what ``reward`` pays at its end.
    # Declared rather than discovered at the first drop: a session for such a
    # task is refused when it is built on a rig with no dispenser, instead of
    # failing minutes into the session with a subject waiting. And a request
    # from a task that did not declare it is a loud error, not a no-op.
    mid_trial_reward: ClassVar[bool] = False
    # True for a task that draws at the session's recording site
    # (``setup.site``; task/site.py): a session without one is refused when
    # it is built, before anything is written, saying how to give one.
    requires_site: ClassVar[bool] = False
    # False for a task that must not play the rig's analog event pulses
    # (devices.analog_events) although the rig has them on and the task has
    # the events they name: the output is then not opened for its sessions.
    analog_event_pulses: ClassVar[bool] = True
    live_monitor: ClassVar[LiveMonitorSpec | None] = None
    # Which two of ``events`` are a stimulus item's onset and offset
    # (data/presentations.py). Declared, the session writes
    # ``<base>_presentations.csv`` — one row per item that reached the
    # screen — and, for real data, the subject's exposure ledger. None, the
    # default, and the session writes neither.
    presentations: ClassVar[PresentationEvents | None] = None
    # What the subject had seen before this session (data/exposure.py): set
    # on the instance by the session builder before ``make_source`` is
    # called, for a task that declares ``presentations``. None until then,
    # and for every other task. ``TrialSetup.exposure`` is the same object.
    exposure: ExposureView | None = None

    # The params field a default make_source reads its scheduler from. A task
    # that schedules its own trials never needs one.
    paradigm_field: ClassVar[str] = "paradigm"

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        # Checked for every subclass, abstract bases included, because a
        # shared base is exactly where a family of tasks would declare this
        # once (every monkey task in a package returning None, say). A hook
        # written as data rather than as a method — `instructions = "Look at
        # the dot"`, or `= None` — passes every other check here and then
        # fails with "'str' object is not callable" while a session is being
        # built, with the subject already in the chair. Refused now instead,
        # naming the method to write.
        if "instructions" in cls.__dict__ and not callable(cls.instructions):
            raise TypeError(
                f"task {cls.__name__} declares instructions = {cls.__dict__['instructions']!r}; "
                f"it must be a method — def instructions(self) -> str | None — returning "
                f"the text the subject reads, or None to declare that there is none"
            )
        if "background_color" in cls.__dict__ and not callable(cls.background_color):
            raise TypeError(
                f"task {cls.__name__} declares background_color = "
                f"{cls.__dict__['background_color']!r}; it must be a method returning an RGB triple"
            )
        # The two params hooks run before the task exists — they decide the
        # params it is built with — so the framework calls them on the class.
        # Written as ordinary methods they would take the params as `self`
        # and fail with a missing-argument TypeError at the rig; written as a
        # value (`default_params = "configs/task.yaml"`, which reads like the
        # declarations above) they would fail as "not callable". Either is
        # refused now, when the mistake is one line above the error.
        for hook in ("default_params", "params_hook"):
            declared = cls.__dict__.get(hook)
            if hook in cls.__dict__ and not isinstance(declared, (classmethod, staticmethod)):
                what = "an ordinary method" if callable(declared) else f"the value {declared!r}"
                raise TypeError(
                    f"task {cls.__name__} declares {hook} as {what}; it must be a "
                    f"@classmethod, because it runs before the task exists, to decide the "
                    f"params the task is built with"
                )
        # `dashboard` is the live monitor's panels under their pre-1.9 name.
        # 1.9 and 1.10 read it with a DeprecationWarning; 2.0 removed it
        # (docs/versioning.md §4). Nothing reads the old name any more, so a
        # task written for 1.x that still declares it would run with no
        # panels and nothing saying why. Refused now instead, naming the new
        # attribute, and checked on every subclass (abstract bases included)
        # for the same reason as `instructions` above: a shared base is where
        # a family of tasks declares its panels once.
        if "dashboard" in cls.__dict__:
            raise TypeError(
                f"task {cls.__name__} declares `dashboard`, which was renamed to "
                f"`live_monitor` in alhazen 1.9, and alhazen 2.0 no longer reads the old "
                f"name; declare live_monitor = LiveMonitorSpec(...) instead"
            )
        # Abstract intermediate subclasses (a shared base for a family of
        # tasks) declare nothing and are not checked; a task is anything that
        # declares a name.
        if not hasattr(cls, "name"):
            return
        for attribute in ("events", "outcomes", "params_model"):
            if not hasattr(cls, attribute):
                raise TypeError(
                    f"task {cls.__name__} declares 'name' but not '{attribute}'; a task "
                    f"must declare name, events, outcomes and params_model"
                )
        if not isinstance(cls.requires_site, bool):
            raise TypeError(
                f"task {cls.__name__} declares requires_site = {cls.requires_site!r}; "
                f"it must be True or False"
            )
        if not isinstance(cls.mid_trial_reward, bool):
            # Only a real bool: `"no"` is truthy, so a string would switch
            # mid-trial reward on while reading as if it switched it off.
            raise TypeError(
                f"task {cls.__name__} declares mid_trial_reward = {cls.mid_trial_reward!r}; "
                f"it must be True or False"
            )
        declared = cls.presentations
        if declared is not None:
            if not isinstance(declared, PresentationEvents):
                raise TypeError(
                    f"task {cls.__name__} declares presentations = {declared!r}; it must be "
                    f"a PresentationEvents(onset=..., offset=...) or None"
                )
            unknown = [n for n in (declared.onset, declared.offset) if n not in cls.events.declared]
            if unknown:
                raise TypeError(
                    f"task {cls.__name__} declares presentation event(s) {unknown} that its "
                    f"EventSchema does not: {sorted(cls.events.declared)}"
                )
        if not cls.name.islower() or not all(c.isalnum() or c == "-" for c in cls.name):
            raise ValueError(
                f"task name {cls.name!r} must be lowercase alphanumeric/hyphen — it becomes "
                f"a filename segment"
            )

    def __init__(self, params: Model) -> None:
        if not isinstance(params, self.params_model):
            raise TypeError(
                f"{type(self).__name__} takes {self.params_model.__name__} params, got "
                f"{type(params).__name__}"
            )
        self.params = params
        # Who the params are for decides what pays (task/subject_kind.py):
        # a human session pays nothing, a monkey session pays its params
        # file's reward block, and undeclared params keep the class's own
        # policy. Bound on the instance, which is what the session builder,
        # the training supervisor and the duration estimate all read (the
        # supervisor already rebinds it per instance at each stage, which is
        # why the ClassVar is assigned through self here).
        kind = subject_kind_of(params)
        if kind is SubjectKind.HUMAN and self.mid_trial_reward:
            raise ConfigError(
                f"task {type(self).__name__} asks for reward mid-trial "
                f"(mid_trial_reward = True), and its params declare subject_kind: human, "
                f"which never pays. Run it with a monkey params file"
            )
        self.reward = reward_for(type(self).reward, params, self.outcomes.names)  # type: ignore[misc]

    def shown_contrasts(self) -> Sequence[tuple[float, float]]:
        """The luminance contrasts this task's params ask the display for,
        as (Michelson contrast, mean) pairs, the mean a fraction of the
        display's range (0.5 is mid-grey). Empty, the default, declares
        nothing and nothing is checked.

        Declared, each pair is checked when the session is built against
        the bits the display encodes (8 assumed, or what a confirmed
        high-bit-depth mode gives), a pair that cannot be encoded as asked
        is warned about, and every result is written to session.json
        (display.bit_depth.contrasts). The check is arithmetic on a
        symmetric modulation about a fixed mean (display/bit_depth.py); it
        does not inspect what a stimulus draws, which is why the task says.
        """
        return ()

    def image_sets(self) -> Sequence[Any]:
        """The prepared image sets this task shows, as
        ``alhazen.stimuli.ImageSet`` objects (``load_image_set``). Empty,
        the default, declares nothing and nothing is recorded.

        Declared, the session's record gets ``display.image_sets`` in
        session.json before trial 1: each set's name, version and manifest
        checksum, its items with their session codes (the 1-based positions
        of the sorted item ids), the gamma in effect, and whether the sets'
        statistics are luminance on this display. On a rig with no stored
        gamma they are not, and the record and the log say so
        (docs/image-stimuli.md).
        """
        return ()

    # ------------------------------------------------------------------
    # What an entry point asks a task for before the task exists: where its
    # params come from. Classmethods, because the answer decides the params
    # the task is constructed with.
    # ------------------------------------------------------------------

    @classmethod
    def default_params(cls) -> str | os.PathLike[str] | None:
        """The params file this task runs with when nobody names one.

        Every entry point loads its params from ``--params`` when it is given;
        when it is not — ``alhazen run --task``, an experiment's ``run.py``,
        in every mode — it loads this file. Return a path: absolute, or
        relative to the file this method is written in (so a config kept
        inside the package can be named as ``"configs/task.yaml"``). An
        experiment whose ``configs/`` sits at the top of its repository finds
        it from ``Path(__file__)``.

        None, the default, means the params model's own defaults, which is
        what every task got before it could say. A path that names no file
        stops the session before anything is written, naming the file: the
        model's defaults are not the experiment, so they are never used in
        its place. A path found from ``__file__`` reaches the repository only
        while the package is installed editable (``pip install -e .``); a
        regular install carries no ``configs/``, and says so this way.

        ``--params`` takes precedence over this, and so does
        ``run_experiment(default_params=...)`` for the sessions that
        ``run.py`` starts.
        """
        return None

    @classmethod
    def params_hook(cls, params: Model, args: argparse.Namespace) -> Any:
        """Derive this session's params from how it was started.

        ``Task.make_source(params, rng)`` receives the params and a generator
        and nothing else, so a task whose scheduler must know *who* and
        *which session* — an adaptive design carrying state across sessions
        is the general case — has no other route from the command line to its
        own code. Override this to fill such fields in; the default returns
        ``params`` unchanged, and a task that does not override it is never
        called at all.

        ``args`` is the parsed command line — the flags
        ``alhazen.cli.main.add_mode_arguments`` defines: ``mode``, ``rig``
        (the rig file's path), ``params`` (the params file the session
        loaded, or None for the model's defaults), ``run``, ``seed`` and the
        rest. To name the params file in a message, use
        ``alhazen.task.params_source(args)``: the file as the operator chose
        it, which differs from ``params`` for a session the experiment
        workspace started (it runs a copy). For the modes that
        run trials, ``sub`` and ``ses`` are settled before this runs —
        from the flags, from the prompt, or simulate mode's ``sim`` and 1 —
        so they are what the session will record; ``demo`` and ``movie``
        have no subject, and pass them as given, usually None. A rehearsal's
        data goes to the rehearsal root (``alhazen.modes.rehearsal``), and
        anything derived from the data root should follow it:
        ``Mode(args.mode).writes_real_data`` says which.

        Runs once, between loading the params and constructing the task, in
        every mode but ``measure``. Whatever it returns is re-validated
        through ``params_model``, so a hook that returns something the task
        cannot express fails before anything is written. An exception it
        raises is not caught.

        ``run_experiment(params_hook=...)`` takes precedence: given, it
        replaces this for the sessions that ``run.py`` starts — the two are
        not chained.
        """
        return params

    # ------------------------------------------------------------------
    # What the session asks a task for
    # ------------------------------------------------------------------

    def conditions(self, rng: np.random.Generator) -> list[Condition]:
        """The task's condition cells. The default is one nameless condition —
        enough for a task whose trials do not vary."""
        return [Condition({})]

    def make_source(self, params: BaseModel, rng: np.random.Generator) -> TrialSource:
        """The scheduler for this session.

        The default reads a ``SchedulerConfig`` from the params (field name in
        ``paradigm_field``) and builds it over ``conditions()``. Override for
        scheduling a config cannot express.
        """
        paradigm = getattr(params, self.paradigm_field, None)
        if paradigm is None:
            paradigm = SchedulerConfig()
        if not isinstance(paradigm, SchedulerConfig):
            raise TypeError(
                f"{type(self).__name__}.params.{self.paradigm_field} must be a "
                f"SchedulerConfig, got {type(paradigm).__name__}"
            )
        return make_scheduler(
            paradigm,
            self.conditions(rng),
            rng,
            score=self.score_trial,
            # So a config error about the conditions names the task whose
            # conditions they are: an experimenter reading "not a full
            # factorial" needs to know which file to open.
            task_name=self.name,
        )

    def build_trial(self, setup: TrialSetup) -> TrialPlan:
        """The phases, stimuli and regions for one trial. The one method every
        task must write."""
        raise NotImplementedError(f"{type(self).__name__} must implement build_trial")

    def validation_points_deg(self) -> list[tuple[float, float]]:
        """Where this task shows what the subject must look at, in degrees
        from the screen centre (x right, y up): added to every eye-tracker
        validation's targets, after the rig's own, so the calibration is
        measured where the task needs it. None by default."""
        return []

    def background_color(self) -> tuple[float, float, float]:
        """The session window's clear colour in PsychoPy RGB (-1 to 1).

        Override to use a fixed colour or read one from the task's params.
        """
        return WINDOW_BACKGROUND

    # ------------------------------------------------------------------
    # What every session shows before trial one
    # ------------------------------------------------------------------

    def instructions(self) -> str | None:
        """The text the subject reads before trial one, or None if there is none.

        Every way of starting a session shows it — ``alhazen run --task``, an
        experiment's ``run.py`` (``alhazen.cli.modes.run_experiment``),
        ``build_mode_session`` and ``build_session(task=...)`` — because the
        task is the one thing all of them are handed. In ``run`` and ``test``
        modes the screen waits for SPACE (ESC cancels the session); in
        ``simulate`` it is shown and the session starts by itself, since
        nobody is there to press anything.

        Override it one of two ways, and both are answers:

        - return the text. Reading it from a file the experiment keeps under
          review (an ``instructions.md``) is the usual way, so what a subject
          reads cannot drift from what was agreed. The display reflows it:
          a single newline inside a paragraph becomes a space, a blank line
          separates paragraphs, an indented line keeps its break.
        - return None, to declare that this task has none — an animal
          subject, say. Declared on a shared base class, it covers every
          task that inherits it.

        Not overriding it is a third state, "not declared": the session shows
        nothing, exactly as it did before the task could say, and ``--mode
        run`` logs a WARNING naming this method, so a task that forgot is not
        mistaken for one that decided.

        Called once per session, after a curriculum has set the stage's
        params (so the text may depend on ``self.params``) and before the run
        directory exists (so a missing file fails before anything is written).
        An explicit ``instructions=`` passed to ``build_session`` or to
        ``run_experiment`` wins over this.
        """
        return None

    # ------------------------------------------------------------------
    # What the other modes ask a task for. All of these are optional: an
    # experiment that never demos its stimulus, never writes a movie of it,
    # or never rehearses without a subject simply does not answer, and the
    # mode says so plainly rather than improvising something that is not the
    # experiment.
    # ------------------------------------------------------------------

    def demo_views(self, setup: Any) -> list[Any]:
        """The displays ``alhazen run --mode demo`` pages through.

        Takes a ``modes.demo.DemoSetup`` — the display, the screen, the params
        and an rng — and returns a list of ``modes.demo.DemoView``. It gets
        the real display and the real pixel scale because the stimulus is the
        one thing in an experiment no test can check: a test can assert that
        dot k is where the formula says, not that a human sees a transparent
        cylinder, and that judgement is only worth anything if what is on
        screen is the literal stimulus rather than a redrawing of it.
        """
        raise NotImplementedError(
            f"{type(self).__name__} declares no demo views. Implement "
            f"demo_views(setup) returning a list of alhazen.modes.demo.DemoView "
            f"to use --mode demo."
        )

    def demo_controls(self, setup: Any) -> list[Any]:
        """Experiment-specific keys for the demo, as ``modes.demo.DemoControl``.

        The default is none: paging through the views and quitting are the
        viewer's own keys and are always there. This is for the toggles that
        only mean something to one experiment — a new random cloud of dots, a
        faster rotation, showing and hiding the target.
        """
        return []

    def demo_stimulus_extent(self, setup: Any) -> Any:
        """Where the demo's stimulus draws, so the viewer keeps off it.

        Takes the same ``modes.demo.DemoSetup`` as ``demo_views`` (called
        after it and ``demo_controls``) and returns the box every frame of
        the stimulus stays inside, in degrees from the window's centre, y up:
        a ``modes.demo.StimulusExtent`` or four numbers (left, bottom, right,
        top). The viewer then places its caption and key table around that
        box instead of at fixed fractions of the window, and hides the key
        table behind a one-line hint (``H`` shows it) when it would cover the
        stimulus (``modes.demo.demo_layout``).

        The default is None: the fixed layout every demo has always had. A
        stimulus that leaves the furniture room needs nothing here.
        """
        return None

    def movie_clips(self, setup: Any) -> list[Any]:
        """The files ``alhazen run --mode movie`` writes.

        Takes a ``modes.movie.MovieSetup`` — the screen geometry and refresh
        rate of the rig the movie previews, plus the params and an rng — and
        returns a list of ``modes.movie.MovieClip``, each naming one file and
        yielding its frames as numpy arrays, one per screen flip. The task
        composites the pixels because they are the experiment's own; the
        encoder, the scaling and the contact sheet are the mode's.
        """
        raise NotImplementedError(
            f"{type(self).__name__} declares no movie clips. Implement "
            f"movie_clips(setup) returning a list of alhazen.modes.movie.MovieClip "
            f"to use --mode movie."
        )

    def item_set(self) -> ItemSet | None:
        """The items this session can show, for a task that declares
        ``presentations``: the set's name, the item ids and, where known,
        each file's checksum (``data.presentations.ItemSet``).

        Declared, the item codes (``ItemSet.codes``, the one assignment
        every part of alhazen uses) are saved in session.json before trial
        1, and the exposure ledger counts the items under the set's name.
        None, the default: a task that declares ``image_sets`` gets its item
        set from them (their ids, file checksums and names, so the codes are
        the ones ``display.image_sets`` records); otherwise the mapping
        saved is the one the session's onset events carried, and the ledger
        files the items under no set name. Declared together with
        ``image_sets``, it must list the same ids.
        """
        return None

    def simulation(self, seed: int) -> Any:
        """The stand-ins for a subject in ``--mode simulate``, or None.

        Returns a ``modes.simulation.Simulation``. Seeded, so a whole
        simulated session replays exactly from the same number — which is
        what makes a rehearsal something you can debug.
        """
        return None

    def live_analysis(self, wiring: Any) -> Any:
        """The task's between-trials live analysis, or None (the default).

        Takes a ``task.live.LiveWiring`` — the spike source the rig config
        built (or None when it configures none), the screen and the session
        clock — and returns a ``task.live.LiveAnalysis``. The builder calls
        this once, after the devices are wired, and the runner then drives
        the returned object between trials: never inside the frame loop, so
        it can afford real computation (a receptive-field map, a PSTH) and
        contribute its own panels to the live monitor.
        """
        return None

    def score(self, record: dict[str, Any]) -> dict[str, Any]:
        """Derived measures, computed by the experiment after the trial ends.
        The default adds nothing."""
        return record

    def score_trial(self, result: Any) -> bool:
        """Whether an adaptive scheduler should count this trial as a success.
        The default is the outcome's own ``success`` flag; a task titrating
        something else (a bias magnitude, a settling error) overrides it.

        The default ``make_source`` hands this to every adaptive kind — an
        up-down staircase (each one, when interleaved) and QUEST+. It is asked
        about completed trials only: an attempt with no measurement is served
        again, never scored. A task that overrides ``make_source`` to build
        its own scheduler passes it on itself.

        It must return a ``bool`` (a numpy bool is fine). The built-in
        adaptive schedulers raise TypeError on anything else — an override
        that forgets its ``return`` gives None, which would otherwise count
        as a failure on every trial."""
        return bool(result.outcome.success)

    # ------------------------------------------------------------------
    # What the experiment workspace asks before a launch: how long the
    # session will take (alhazen.modes.estimate). Both optional, and neither
    # is ever asked during a session.
    # ------------------------------------------------------------------

    def trial_timing(self, condition: Condition, refresh_rate_hz: float) -> TrialTiming | None:
        """What one completed trial of ``condition`` lasts, phase by phase.

        Returns a ``task.duration.TrialTiming`` of spans built with the
        helpers there — ``fixed`` for a set duration, ``jittered`` for one
        drawn around a centre, ``wait`` for one that waits on the subject up
        to a timeout, ``bounded`` for one the design bounds without deciding
        — from the same params fields ``build_trial`` reads, converted the
        way it converts them (``Duration.seconds(refresh_rate_hz)``). The
        inter-trial interval is not the trial's: the estimate adds the
        params' ``iti`` itself, as the runner waits it.

        ``refresh_rate_hz`` is the rig file's configured rate, the one a
        launch is planned on (a session runs on the measured rate, which it
        refuses to start with when it differs). The default, None, is "not
        declared": the estimate then counts trials and says it cannot time
        them, rather than inventing a trial length. Called without a window,
        a device or the session's generators, so it must not build stimuli.
        """
        return None

    def duration_schedule(self, params: BaseModel, rng: np.random.Generator) -> Schedule:
        """Which trials a session of these params serves, for its estimate.

        The default asks the scheduler ``make_source`` builds, on ``rng`` (a
        generator made for the estimate, never the session's): a fixed plan
        is served to its end, every trial completing, and an adaptive one
        gives the bounds of its stopping rule (``task.duration``). A task
        that overrides ``make_source`` is not built by the default — its
        scheduler may load or move saved state — and should override this
        too, returning a ``PlannedSchedule`` or ``AdaptiveSchedule`` built
        without side effects, or an ``UnknownSchedule`` saying why it cannot.
        ``params`` are the session's after any rehearsal reduction, before
        the params hook (which may read or write a subject's state).
        """
        return default_schedule(self, params, rng)


# ----------------------------------------------------------------------
# How the framework reads the hooks above. Module functions rather than Task
# methods because an entry point may name a factory instead of a Task
# subclass (cli/tasks.py accepts anything with a params_model), and a factory
# has none of these attributes: it must read as "declares nothing", exactly
# like a task written before the hooks existed.
# ----------------------------------------------------------------------


def declares_instructions(task_class: Any) -> bool:
    """Whether ``task_class`` says what its subject reads — text, or None on purpose.

    True as soon as the class, or any base below ``Task``, overrides
    ``Task.instructions``, whatever the override returns: a task returning
    None has declared that it has no instructions, which is an answer. False
    only for a task that never answered, and that is the one a run-mode
    session warns about (``modes/session.py``). Told apart by identity, the
    way ``movie_clips`` is: the override's return value cannot say whether it
    was deliberate.
    """
    hook = getattr(task_class, "instructions", None)
    return hook is not None and hook is not Task.instructions


def task_instructions(task: Any) -> str | None:
    """The text ``task`` asks to show its subject before trial one, checked.

    None when the task returns None or declares nothing — both mean "no
    instruction screen". Anything else must be text with something in it:

    - a non-string (a ``Path`` returned instead of the file's contents is
      the likely one) is a programming error, raised as ``TypeError``;
    - an empty or whitespace-only string is refused with ``ConfigError``.
      Shown, it would be a blank screen waiting for SPACE with nothing to
      read, and the likeliest cause is an empty section in the file the text
      comes from — which should fail at the build, not in front of a subject.
      A task with nothing to show returns None, and says so.
    """
    hook = getattr(task, "instructions", None)
    if hook is None:
        return None
    text = hook()
    if text is None:
        return None
    name = type(task).__name__
    if not isinstance(text, str):
        raise TypeError(
            f"{name}.instructions() returned {type(text).__name__} {text!r}; it must return "
            f"the text to show the subject (a str), or None to declare that there is none"
        )
    if not text.strip():
        raise ConfigError(
            f"{name}.instructions() returned empty text. Shown, that is a blank screen "
            f"waiting for SPACE with nothing on it. If the text comes from a file, the part "
            f"it reads is empty; if this task has no instructions, return None instead."
        )
    return text


def default_params_path(task_class: Any) -> Path | None:
    """The params file ``task_class`` declares (``Task.default_params``),
    resolved and checked to exist; None when it declares none.

    A relative path is taken relative to the file the ``default_params``
    method is written in — not the working directory, which is wherever
    ``alhazen run`` happened to be started, and not the file of a subclass
    that inherits the method, which is not where the path was written.

    Raises ``ConfigError`` naming the path when no file is there: the
    caller's only alternative would be the params model's defaults, and
    running those in place of the experiment's own file is the silent
    failure this hook exists to end. Raises ``TypeError`` when the method
    returns something that is not a path.
    """
    hook = getattr(task_class, "default_params", None)
    if hook is None:
        return None
    declared = hook()
    if declared is None:
        return None
    name = getattr(task_class, "__name__", repr(task_class))
    if not isinstance(declared, (str, os.PathLike)):
        raise TypeError(
            f"{name}.default_params() returned {type(declared).__name__} {declared!r}; it "
            f"must return a path to the task's params file (a str or a Path), or None"
        )
    path = Path(declared)
    if not path.is_absolute():
        written_in = _file_defining(hook)
        if written_in is None:
            raise ConfigError(
                f"{name}.default_params() returned the relative path {path}, but the method "
                f"was not written in a file for it to be relative to. Return an absolute path."
            )
        path = (written_in.parent / path).resolve()
    if not path.is_file():
        raise ConfigError(
            f"{name}.default_params() names {path}, and there is no such file. It is the "
            f"params file this task runs with when --params is not given, and the params "
            f"model's own defaults are not the experiment, so nothing runs in its place. "
            f"Pass --params <file>, or fix the path the task declares. (A path found from "
            f"__file__ reaches the repository's configs/ only while the package is "
            f"installed editable: pip install -e .)"
        )
    return path


def params_source(args: Any) -> str | None:
    """The params file a session was started with, as the operator chose it,
    for the words a params hook or a task says it in.

    ``args`` is the parsed command line the params hook receives. From a
    shell this is ``args.params``: the file the params were loaded from, as
    given (``--params``, else run.py's or the task's own file). The
    experiment workspace runs a copy of the file chosen in its Task
    parameters menu (its run folder's ``params.yaml``), so ``args.params``
    names that copy; it also passes ``--params-source`` with what was chosen
    (the file's project-relative path and the menu entry, and "as edited on
    the Run page" when its values were changed there), and that is returned
    instead. None: the params model's own defaults, no file at all.

    Read with ``getattr``, so a namespace built by other code, or by an
    alhazen from before the flag, still answers. A task that must also run
    on such an alhazen imports this helper inside ``try`` and falls back to
    ``args.params``.
    """
    source = getattr(args, "params_source", None)
    if source:
        return str(source)
    given = getattr(args, "params", None)
    return str(given) if given else None


def declared_params_hook(task_class: Any) -> Callable[[Any, Any], Any] | None:
    """``task_class.params_hook``, or None when the task keeps ``Task``'s own.

    Told apart by what the class actually carries (``inspect.getattr_static``
    finds the raw classmethod, wherever in the MRO it lives), not by calling
    it: ``Task``'s returns the params unchanged, and a task that never
    declared a hook must not have its params re-validated or otherwise
    touched by one — it behaves exactly as it did before hooks existed.
    """
    try:
        raw = inspect.getattr_static(task_class, "params_hook")
    except AttributeError:
        return None  # an entry-point factory: declares nothing
    if raw is Task.__dict__["params_hook"]:
        return None
    hook: Callable[[Any, Any], Any] = task_class.params_hook
    return hook


def _file_defining(function: Any) -> Path | None:
    """The source file a function (or a bound classmethod) was written in, or
    None when it has none — typed at a prompt, or built by ``exec``."""
    code = getattr(getattr(function, "__func__", function), "__code__", None)
    if code is None or code.co_filename.startswith("<"):
        return None
    return Path(code.co_filename).resolve()
