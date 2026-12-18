"""Declarative plots understood by the live monitor in the browser.

A panel declares *what* to plot — which columns of a completed trial record,
over which rows — and never how to draw it. The mark, the axes, the binning
and the error bars follow from ``kind`` and are chosen once, in
:mod:`alhazen.live_monitor.panels`, so every task's live monitor is read the same
way and no experiment can invent a misleading chart by accident.

The kinds exist because each answers a different question:

``performance``   is the subject working? — a running proportion over trials
``rewards``       how much has it earned, and is that still accruing? —
                  a cumulative curve, because a total is not a shape
``outcomes``      how are attempts distributed across outcome names?
``responses``     which key/button is being pressed?
``histogram``     what does one measured quantity's distribution look like?
``scatter``       where in space did a response land?
``vectors``       how far, and in which direction, did the eye move? —
                  every trial collapsed onto one origin
``traces``        where did the eye go, sample by sample? — each trial's
                  gaze path drawn as a line, the recent trials overlaid
``series``        how does one quantity drift over the session?
``grouped_mean``  does a quantity differ across a condition? (mean ± SEM)
``grouped_rate``  does the subject do better in one condition than
                  another? (proportion correct ± 95% CI)
``stat``          one number that is only a number — no chart at all
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from pydantic import model_validator

from alhazen.config.models import Model

PanelKind = Literal[
    "outcomes",
    "rewards",
    "responses",
    "histogram",
    "scatter",
    "vectors",
    "traces",
    "series",
    "grouped_mean",
    "grouped_rate",
    "performance",
    "stat",
]

# How a ``stat`` panel reduces its column to the single number it shows.
StatAgg = Literal["mean", "median", "sum", "count", "min", "max", "last"]

# How a grouped panel draws its summary. Bars grow from zero, so they suit
# a proportion; a dot with a whisker suits a signed mean, which has no
# meaningful baseline to grow from. Left unset, the kind decides.
GroupedStyle = Literal["dots", "bars"]

# Section names as older specs spell them, and what they are called now.
SECTION_SPELLINGS: dict[str, str] = {"Behaviour": "Behavior"}
# The section a task files its own condition plots under.
CONDITIONS_SECTION = "Conditions"

# Which group of the live monitor each kind belongs to. Panels are read in
# groups — how the session is going, what the subject did, where it looked,
# how the conditions compare — and the sidebar shows one group at a time, so
# a long live monitor stays something an experimenter can take in.
DEFAULT_SECTIONS: dict[str, str] = {
    "performance": "Session",
    "rewards": "Session",
    "outcomes": "Session",
    "responses": "Behavior",
    "histogram": "Behavior",
    "series": "Behavior",
    "stat": "Behavior",
    "scatter": "Gaze",
    "vectors": "Gaze",
    "traces": "Gaze",
    "grouped_mean": "Conditions",
    "grouped_rate": "Conditions",
}

# How many of an experiment's condition factors get automatic panels. Two,
# because every factor adds two panels and a live monitor nobody can take in
# at a glance is not monitoring. Declare more explicitly when you want them.
CONDITION_PANEL_LIMIT = 2


class LiveMonitorPanel(Model):
    """One plot. Field names refer to keys in a completed trial record."""

    kind: PanelKind
    title: str
    value: str | None = None
    x: str | None = None
    y: str | None = None
    # ``grouped_mean`` and ``grouped_rate``: which condition to split by. Name
    # SEVERAL and a ``grouped_mean`` draws them all on one axis, one colour per
    # factor, instead of one panel each. That is worth doing when the panels
    # would share a y axis anyway — four proportions on four axes cannot be
    # compared by eye, and the same four on one axis can. ``grouped_rate``
    # takes one factor only. Each factor is averaged on its own unless
    # ``cross`` asks for one bar per combination of their levels.
    group: str | tuple[str, ...] | None = None
    target_x: str | None = None
    target_y: str | None = None
    # ``vectors`` only: the columns holding the point each trial is measured
    # FROM — the fixation position, usually. Left unset, or naming a column a
    # task does not write, the origin is the screen centre (0, 0) in degrees,
    # which is where this framework's fixation point sits by default; the
    # panel says so rather than assuming it silently.
    origin_x: str | None = None
    origin_y: str | None = None
    # ``scatter`` and ``vectors``: split the points into one coloured series
    # per level of this column, usually an experimental condition. Numeric
    # levels are ordered, so they take one hue light-to-dark; named levels are
    # not, so they take separate hues.
    color_by: str | None = None
    # ``scatter`` only: a record column holding regions to outline on the
    # plot, such as the inducers a landing is judged against. Each row's value
    # is a list of shapes, or that list as JSON text, in the panel's own x/y
    # coordinates: ``{"kind": "circle", "x": cx, "y": cy, "r": radius}`` or
    # ``{"kind": "rect", "x": cx, "y": cy, "width": w, "height": h}`` (centre
    # and size, axis-aligned). A shape many trials share is drawn once, in the
    # colour of the one ``color_by`` level that showed it, or in grey when
    # several did.
    shapes: str | None = None
    # ``grouped_mean`` with several ``group`` columns: one bar per combination
    # of their levels ("near / static"), each over the trials that had exactly
    # that combination. Left False, each factor is averaged on its own over
    # every trial (marginal means) and the panel says so, because marginals
    # side by side on one axis are easy to misread as the cells of a design.
    cross: bool = False
    # ``grouped_mean`` with one ``group`` column: a second factor drawn as
    # coloured SERIES rather than as more x positions. Each level of ``group``
    # is one position on the axis; at each, one mark per level of ``series``,
    # in that level's colour, and with dots the marks of a series are joined
    # across the axis. That is an interaction plot — the one figure that
    # shows whether a factor's effect changes with another's — which neither
    # the marginal means (two factors side by side) nor ``cross`` (every cell
    # in one colour, on one row) can show: the eye reads an interaction as
    # two lines that are not parallel.
    series: str | None = None
    # ``grouped_mean`` and ``grouped_rate``: dots-and-whiskers, or bars.
    style: GroupedStyle | None = None
    # ``grouped_mean`` and ``grouped_rate``: a reference value the y axis
    # always keeps in view, with a rule drawn at it. 0 for a signed effect (a
    # bias, a difference): without it, a session whose means so far all fall
    # on one side is drawn on an axis that never shows where "no effect" is.
    baseline: float | None = None
    # ``grouped_mean``: what a group's whisker spans. ``"sem"`` (the default)
    # is the mean ± its standard error; ``"ci95"`` is the mean's 95%
    # confidence interval (Student's t), the one to read an effect against a
    # baseline with. A 0/1 column draws Wilson's 95% interval either way.
    error: Literal["sem", "ci95"] | None = None
    # ``grouped_mean`` and ``grouped_rate``: the y axis label, when the one
    # made from the column's name ("Mib signed (°)") is not what a reader
    # should see ("Motion-induced bias (°)"). Written whole, unit included.
    y_label: str | None = None
    # Numeric grouped means may use a true logarithmic x axis.
    x_scale: Literal["linear", "log"] = "linear"
    # Which sidebar group this panel is filed under. Left unset, it follows
    # from the kind; name your own to file a task's panels together.
    section: str | None = None
    completed_only: bool = False
    # Show only the trials whose columns match these values, compared as text
    # so a level reads the same here as it does in the record. Use it to split
    # one measurement across a condition — a landing plot per separation, say —
    # where one pooled panel would hide the very difference being looked for.
    # A column a task never writes matches nothing, and the panel says so
    # rather than quietly showing everything.
    where: dict[str, str] | None = None
    rolling_window: int | None = None
    # ``traces`` only: where each trial's gaze path starts and how long it
    # runs. ``from_event`` names an event the engine stamps on the record
    # (``"GO"`` reads ``t_go``, the flip that showed the go cue), so the
    # trace starts where the response does rather than with the eye arriving
    # at fixation. Left unset, the trace starts at the onset event of the
    # trial's gaze-response phase (``StimulusResponse(onset_event=...)``),
    # or with the trial's first frame when it has none; the panel's note
    # says which. ``window_ms`` is the trace's length after its start; left
    # unset it runs to the trial's last frame.
    from_event: str | None = None
    window_ms: float | None = None
    # Unit shown on the value axis (or after a ``stat``'s number). Left unset,
    # it is read off the column name's suffix — ``rt_ms`` is milliseconds,
    # ``endpoint_x_dva`` is degrees of visual angle — which is the naming
    # convention this framework's records already follow. Set it when a column
    # is named in some other way; an axis without a unit is not an axis.
    unit: str | None = None
    # ``stat`` only: which single number the column reduces to.
    agg: StatAgg = "mean"

    @property
    def group_fields(self) -> tuple[str, ...]:
        """The grouping columns, however many were named."""
        if self.group is None:
            return ()
        return (self.group,) if isinstance(self.group, str) else tuple(self.group)

    @property
    def resolved_section(self) -> str:
        """The sidebar group this panel appears under."""
        # A spec written before 3.16 may still file a panel under "Behaviour".
        section = SECTION_SPELLINGS.get(self.section or "", self.section)
        return section or DEFAULT_SECTIONS[self.kind]

    @model_validator(mode="after")
    def _fields_for_kind(self) -> LiveMonitorPanel:
        if self.kind in {"histogram", "series", "grouped_mean", "stat"} and not self.value:
            raise ValueError(f"{self.kind} panels require value")
        if self.kind in {"grouped_mean", "grouped_rate"} and not self.group_fields:
            raise ValueError(f"{self.kind} panels require group")
        if self.kind == "grouped_rate" and len(self.group_fields) > 1:
            raise ValueError(
                "grouped_rate takes one group. Its bars are proportions of the "
                "same trials split one way; several factors at once would put "
                "every trial in several bars and the panel would not add up."
            )
        if self.kind in {"scatter", "vectors"} and (not self.x or not self.y):
            raise ValueError(f"{self.kind} panels require x and y")
        if (self.from_event is not None or self.window_ms is not None) and self.kind != "traces":
            raise ValueError(
                f"from_event and window_ms set where a traces panel's gaze path starts "
                f"and ends; a {self.kind} panel has no gaze path"
            )
        if self.from_event is not None and not self.from_event.strip():
            raise ValueError("from_event must name an event, such as 'GO'")
        if self.window_ms is not None and not self.window_ms > 0:
            raise ValueError("window_ms must be greater than 0")
        if self.shapes is not None and self.kind != "scatter":
            # Refused rather than ignored: regions the author asked for and
            # never sees are a panel quietly drawing less than it was told to.
            raise ValueError(f"shapes are drawn on scatter panels only, not on {self.kind}")
        if self.cross and (self.kind != "grouped_mean" or len(self.group_fields) < 2):
            raise ValueError(
                "cross=True crosses two or more group columns on a grouped_mean panel; "
                f"this {self.kind} panel names {len(self.group_fields)}"
            )
        if self.series is not None:
            # A series is a second factor on a grouped_mean, and only there:
            # on any other kind there is no x axis of levels to spread it
            # across. One group column, because the series IS the second
            # factor — a third would need a facet, not a colour — and a
            # column cannot be both the axis and the colour.
            if self.kind != "grouped_mean":
                raise ValueError(f"series is drawn on grouped_mean panels only, not on {self.kind}")
            if len(self.group_fields) != 1:
                raise ValueError(
                    "series takes exactly one group column (the x axis); this panel names "
                    f"{len(self.group_fields)}. To cross more factors use cross=True"
                )
            if self.series in self.group_fields:
                raise ValueError(
                    f"series {self.series!r} is also the group column: one factor cannot "
                    "be both the axis and the colour"
                )
        if self.x_scale == "log" and (
            self.kind != "grouped_mean" or len(self.group_fields) != 1 or self.cross
        ):
            raise ValueError("x_scale=log requires a grouped_mean panel with one group column")
        if self.rolling_window is not None and self.rolling_window < 1:
            raise ValueError("rolling_window must be >= 1")
        return self


# Ordered by what an experimenter watching a running session looks at first:
# is the subject performing, is it being paid, and how are attempts ending.
# The measurement panels follow.
DEFAULT_PANELS = (
    LiveMonitorPanel(kind="performance", title="Performance"),
    LiveMonitorPanel(kind="rewards", title="Reward earned"),
    LiveMonitorPanel(kind="outcomes", title="Outcomes"),
    LiveMonitorPanel(
        kind="histogram",
        title="Reaction time",
        value="rt_ms",
        completed_only=True,
    ),
    LiveMonitorPanel(kind="responses", title="Responses", value="response_key"),
    LiveMonitorPanel(
        kind="scatter",
        title="Saccade landings",
        x="endpoint_x_dva",
        y="endpoint_y_dva",
        target_x="target_x_dva",
        target_y="target_y_dva",
        completed_only=True,
    ),
    # How the eye got there: each recent trial's gaze path, sample by sample,
    # from the response's onset. The landing plot shows only where a saccade
    # ended; a curved path, a corrective second saccade or an eye that
    # drifted before it left are visible only here.
    LiveMonitorPanel(
        kind="traces",
        title="Eye traces",
        target_x="target_x_dva",
        target_y="target_y_dva",
        completed_only=True,
    ),
    # The same endpoints in the frame the eye actually moved in. The landing
    # panel answers "did it hit the target"; this one answers "how far and
    # which way did it go", with every trial on one origin, so amplitude and
    # direction are readable even when the fixation point moves between
    # trials.
    LiveMonitorPanel(
        kind="vectors",
        title="Landing relative to fixation",
        x="endpoint_x_dva",
        y="endpoint_y_dva",
        origin_x="fixation_x_dva",
        origin_y="fixation_y_dva",
        completed_only=True,
    ),
)


def _condition_panels(field: str) -> tuple[LiveMonitorPanel, ...]:
    """The two panels every experimental factor earns.

    A condition the experiment varies is the thing an experimenter is watching
    for, so it should not take a declaration to see it: does the subject do
    better in one level than another, and does the response land less
    accurately.

    The landing panel groups the *error* rather than the coordinate. A task
    with left and right targets averages its endpoint x to roughly zero, and a
    panel that reported that would be reporting perfect aim.
    """
    label = field.replace("_", " ")
    return (
        LiveMonitorPanel(
            kind="grouped_rate",
            title=f"Accuracy by {label}",
            group=field,
        ),
        LiveMonitorPanel(
            kind="grouped_mean",
            title=f"Landing error by {label}",
            value="endpoint_error_dva",
            group=field,
            style="bars",
            completed_only=True,
        ),
    )


class LiveMonitorSpec(Model):
    """A task's live monitor additions; defaults may be retained or replaced."""

    include_defaults: bool = True
    panels: tuple[LiveMonitorPanel, ...] = ()

    def resolved_panels(
        self,
        condition_fields: Sequence[str] = (),
        *,
        has_eye_tracker: bool = True,
        has_gaze_traces: bool = True,
    ) -> tuple[LiveMonitorPanel, ...]:
        """Every panel this session shows, in the order it shows them.

        ``condition_fields`` are the columns the paradigm varies — the session
        runner collects them from the conditions it actually served, so the
        live monitor reflects the experiment that ran rather than one declared in
        advance. They colour the spatial panels and earn panels of their own.

        ``has_gaze_traces`` says whether the session keeps each trial's gaze
        for the eye-trace panel (a running session does; a tool that builds a
        state from records alone does not). False leaves the default
        ``traces`` panel out; a task's own still shows, and says why it is
        empty.
        """
        if not self.include_defaults:
            return self.panels
        fields = tuple(condition_fields)[:CONDITION_PANEL_LIMIT]
        first = fields[0] if fields else None
        defaults = tuple(
            _coloured_by(panel, first)
            for panel in DEFAULT_PANELS
            if (has_eye_tracker or panel.kind not in {"scatter", "vectors", "traces"})
            and (has_gaze_traces or panel.kind != "traces")
        )
        # A task that files panels of its own under Conditions has said how
        # its conditions compare (the effect it measures, by the factor that
        # matters), and the generic accuracy and landing-error panels would
        # only stand beside that as noise. They are for a task that says nothing.
        owns_conditions = any(p.resolved_section == CONDITIONS_SECTION for p in self.panels)
        automatic = tuple(
            p
            for field in fields
            for p in _condition_panels(field)
            if not owns_conditions and (has_eye_tracker or p.value != "endpoint_error_dva")
        )
        return (*defaults, *automatic, *self.panels)


# The panels drawn in screen space, coloured by the experiment's first factor
# when the task does not say otherwise.
SPATIAL_KINDS = frozenset({"scatter", "vectors", "traces"})


def _coloured_by(panel: LiveMonitorPanel, field: str | None) -> LiveMonitorPanel:
    """Colour a spatial panel by condition, unless the task already said how."""
    if field is None or panel.color_by is not None or panel.kind not in SPATIAL_KINDS:
        return panel
    return panel.model_copy(update={"color_by": field})
