# Figures

Every run ends with a set of figures in its `figures/` folder, drawn by
`alhazen.plotting` to the rules a journal sets for a figure. They are the
live monitor's panels, drawn again for print: the same numbers, the same
design, one file per group.

| File | What it holds |
|---|---|
| `session` | performance, reward earned, outcomes, frame intervals |
| `behavior` | reaction times, responses, the task's own series and numbers |
| `gaze` | saccade landings, landing relative to fixation |
| `conditions` | the task's condition plots, or accuracy and landing error by factor |
| `reward` | juice delivered |
| `eye_tracker` | calibration and validation |

Each is written as `.pdf`, `.svg` and `.png`. A group with no panels writes
nothing.

## What "to journal rules" means here

- **Width**: 89 mm for one panel, 183 mm for more; never taller than 247 mm.
- **Type**: Helvetica or Arial where the machine has one, otherwise
  Liberation Sans, which ships with Alhazen and has the same letter widths, so
  a figure reset in Helvetica moves nothing. 6 pt labels, 7 pt bold titles
  and panel letters, 5 pt annotations.
- **Lines**: 0.5 pt axes, ticks outward, no top or right spine.
- **Text**: a figure carries its title, one line of headline numbers, its
  axes and its key, and nothing else. The rest of what a panel has to say
  (further numbers, what was left off the axis or assumed) is in the caption
  file written beside each figure (`session.txt`, `behavior.txt`, ...), one
  line per panel, ready to become the figure legend.
- **Colour**: the Okabe-Ito palette, which stays distinguishable with the
  common colour-vision deficiencies; ordered levels (contrast, coherence) step
  along a single blue ramp.
- **Files**: text stays text in the PDF (TrueType, not outlines) and the SVG,
  so a label can be edited in Illustrator or Inkscape; PNG is 600 dpi.

The files are deterministic: the same run draws byte-identical figures.

## Drawing them again

A finished run keeps the data its figures were drawn from
(`figures/live_monitor_state.json`), so they can be redrawn at any time, with
a newer Alhazen or in one format only:

```bash
alhazen figures --run data/v1.0.0/sub-01/ses-001/run-01_task-mine
alhazen figures --run <run> --format pdf --out ~/paper/figures
```

Written into the run's own `figures/`, the files are added to the run's
manifest. Drawing at the end of a session takes a few seconds; if it fails,
the failure is logged and the session's data and teardown are unaffected.

## A task's own condition plots

Alhazen cannot know which comparison an experiment is run for, so the
Conditions figure is the task's to define. A task declares panels in its
`live_monitor` spec, and the same declaration gives the panel on the page and
the plot in `conditions.pdf`:

```python
from alhazen.live_monitor.spec import LiveMonitorPanel, LiveMonitorSpec

class MyTask(Task):
    live_monitor = LiveMonitorSpec(
        panels=(
            LiveMonitorPanel(
                kind="grouped_mean",
                title="Motion-induced bias by contrast",
                value="mib_signed_dva",      # a column the task records
                group="contrast",            # along the x axis
                series="direction_sign",     # one joined line per level
                style="dots",                # a signed mean: dot and whisker
                baseline=0.0,                # "no effect" always in view
                error="ci95",                # whiskers: the mean's 95% interval
                y_label="Motion-induced bias (°)",
                section="Conditions",
                completed_only=True,
            ),
        )
    )
```

A task with a panel in the Conditions group gets only its own there; the
generic `Accuracy by <factor>` and `Landing error by <factor>` are for a task
that says nothing. The trial view works the same way: its theme is Alhazen's,
its schematic is the task's (see [live monitor](live_monitor.md)).

## Drawing a figure of your own

The theme is usable on its own, for an analysis figure that should match:

```python
from alhazen.plotting import theme

with theme.context():                     # rcParams apply only inside
    fig, ax = theme.figure("single", height_mm=60)
    ax.plot(x, y, color=theme.PALETTE["blue"])
    theme.zero_line(ax)
    theme.save(fig, "figures/my_effect")  # .pdf, .svg and .png
```

`theme.context()` never changes matplotlib's global settings, and
`theme.figure` does not use `pyplot`, so it is safe inside a running session.
