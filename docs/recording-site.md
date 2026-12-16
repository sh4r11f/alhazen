# The recording site of a session

A recording session has a receptive field whose centre and size change from
day to day, and a task that draws there needs them. The **site** is that
record: optional, session-level, entered at launch, handed to the task, and
saved with the session. A session given no site records none and writes the
same files as before.

Nothing on this page has run on a rig: it is tested on the simulated
display, headless. The checks that remain are [at the end](#rig-checks).

## The record

| field | meaning |
|---|---|
| `rf_center_dva` | the receptive field's centre, `[x, y]` in degrees of visual angle from the screen centre; x grows right, y grows up |
| `rf_size_dva` | its diameter, in degrees; greater than 0 |
| `area` | free text, one line, at most 80 characters |
| `note` | free text, at most 500 characters |
| `source` | `operator`, or `{rfmap, sha256, channel}`: the RF-map result file the centre was read from, its SHA-256, and the channel used (null: all pooled) |

`alhazen.config.site.Site` is the model; unknown keys are refused.

## Giving one at launch

On the command line, to `alhazen run` and to an experiment's `run.py`, in
every mode that runs trials (run, test, simulate, training):

```bash
python run.py --mode run --sub m1 --ses 12 --initials MK \
    --site-rf-center -3.5 2 --site-rf-size 4 --site-area V4 --site-note "chamber left"
```

| option | |
|---|---|
| `--site-rf-center X Y` | the centre, in degrees |
| `--site-rf-size DEG` | the diameter; required with a site |
| `--site-area TEXT`, `--site-note TEXT` | optional |
| `--site-rfmap FILE` | take the centre from an RF-map result instead of `--site-rf-center` |
| `--site-rfmap-channel N` | with `--site-rfmap`: the channel whose map gives the centre (default: all channels pooled) |
| `--site-last` | confirm and use the last site recorded for this subject |

On the dashboard, the Run page has a **Recording site** group under Subject
& session: centre x, centre y, diameter, area and note. It is sent to an
experiment whose alhazen takes a site (the `session-site` capability); for
an older one the launch is refused with the fields filled, rather than
started without the site. The dashboard has no RF-map field: give the file
on the command line, or type the centre.

### The last site is shown, never applied

The last site recorded for the same subject is found from the session
folders (`session.json`, real and rehearsal data roots, newest first) and
shown beside the fields. It is not used unless the operator says so, the
same rule by which a previous eye-tracker calibration is offered for reuse
and not reused silently:

- **Command line.** With no `--site-*` option the last site is printed with
  "Not applied", and the session records no site. `--site-last` applies it
  and the console says which session it came from. `--site-last` cannot be
  combined with the other site options: confirm it as it was, or type it.
- **Dashboard.** The last site is a line under the fields with a **Use**
  key. Use fills the fields, which can then be edited; nothing is sent
  until the fields hold a site. The fields are not saved with the form:
  they are empty after a reload and after every start.

### From an RF-map result

`--site-rfmap FILE` reads an RF-map result and takes the centre from
`alhazen.neural.rfmap.RFAccumulator.centroid_dva`: of one channel's map
with `--site-rfmap-channel`, else of all channels' spikes pooled. The size
is not estimated; `--site-rf-size` is still required. The site's `source`
records the path as given and the file's SHA-256.

An RF-map result is JSON, written from an accumulator by
`alhazen.neural.rf_site.write_rfmap_result`:

```json
{"schema": "alhazen.rfmap-result/1",
 "grid": {"cols": 8, "rows": 8, "center_x_dva": 0, "center_y_dva": 0,
          "spacing_x_dva": 1, "spacing_y_dva": 1},
 "window_s": 0.1,
 "flashes": [[...]],
 "counts": [[[...]]]}
```

`flashes[row][col]` is how often each cell was probed and
`counts[channel][row][col]` the spikes counted; row 0 is the lowest.

## In a task

```python
from alhazen.task.site import place_site


class RfTask(Task):
    requires_site = True  # refuse a session without one

    def build_trial(self, setup):
        placed = place_site(setup.site, setup.screen)
        x_dva, y_dva = placed.center_dva  # x right, y up
        size_px = setup.screen.size2px(placed.size_dva)
        pos_px = (setup.screen.deg2px(x_dva), setup.screen.deg2px(y_dva))
        ...  # build the stimulus at pos_px, size_px across
```

- `setup.site` is the session's `Site`, or `None` when none was given.
- `requires_site = True` on the task class refuses a session without a
  site when it is built, before a device is opened or a folder made. The
  message says how to give one. The default is `False`.
- `place_site(site, screen, min_size_dva=0.0)` returns the centre, and the
  site's diameter or the largest one centred there that stays on the screen
  (`clipped` says which). The centre is never moved. A centre on or past the
  screen's edge raises `ConfigError` naming the centre and the screen's
  extent in degrees; so does a clipped size below `min_size_dva`.

Monkey and human sessions take a site alike.

## Where it is saved

| where | what |
|---|---|
| `session.json` | key `site`, the record above |
| `config_snapshot.yaml` | top-level key `site`, the same record |
| `session.log` | one line, `site: ...` |
| the dashboard's `launch.json` and `run.json` | key `site`, for a launch from the Run page |
| History | a **Site** row in a session's record |
| `alhazen export` | `site` in the exported `session.json` and snapshot: centre, size, area and source are kept; the note is removed, and an RF-map file is named by its checksum only |

Each key is written only for a session that was given a site.

## Rig checks

Not done:

1. **Coordinates.** Give a site with a known centre and run a task that
   draws at `place_site`'s position. Pass: the stimulus is at that position
   on the screen, measured from the screen centre, with x right and y up,
   under the rig's `monitor.visual_angle` model.
2. **Size.** Pass: the drawn diameter is the site's, measured on the
   screen.
3. **Clipping.** Give a site near an edge. Pass: the stimulus stays on the
   screen with its centre unmoved.
4. **RF-map file.** Write a result from a real mapping session and give it
   with `--site-rfmap`. Pass: the centre agrees with the map as displayed
   by the live monitor.
5. **Dashboard launch.** Start a session from the Run page with a site on
   the rig's own experiment. Pass: `session.json` holds it, and History
   shows it.
