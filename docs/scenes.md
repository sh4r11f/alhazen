# Scenes: stimuli designed elsewhere, run unchanged

A **scene** is a JSON description of a stimulus — shapes, gratings, dot
fields, and expressions that animate them — designed in
[illusion-studio](https://github.com/sh4r11f/illusion-studio) and rendered
here inside a trial. The point is that the same file produces the same
picture in both places: designing a stimulus and running an experiment with
it stop being two implementations of the same idea.

```mermaid
graph LR
    STUDIO["illusion-studio<br/>(design, TypeScript + Canvas)"] -->|"scene.json"| LOAD
    LOAD["load_scene()<br/>version check · subset check"] --> RENDER
    PARAMS["task params"] --> RENDER
    CLOCK["trial dt<br/>(measured frame durations)"] --> RENDER
    RENDER["headless_render()<br/>numpy, no display"] --> ARRAY["(h, w, 3) uint8"]
    ARRAY --> SIM["simulated backend:<br/>recorded in .frames"]
    ARRAY --> PSY["psychopy backend:<br/>blitted as an ImageStim"]
```

## What alhazen renders

| Primitive | Rendered | Notes |
|---|---|---|
| `rect` | yes | fill, stroke, `cornerRadius` |
| `circle` | yes | fill, stroke |
| `ellipse` | yes | including `rotation` |
| `line` | yes | polyline, `strokeWidth`, `closed` |
| `polygon` | yes | fill and stroke |
| `stripes` | yes | `vertical`, `horizontal`, `both` |
| `grating` | yes | sine and square; `envelopeSigma` makes it a Gabor |
| `dotField` | yes | positions are a pure function of (seed, index, time) |
| `noise` | yes | uniform and gaussian, from the scene's own seed |
| `group` | yes | nested layers under a shared transform |
| `text` | **no** | glyphs depend on installed fonts, so it cannot be reproduced |
| `pixelProgram` | **no** | per-pixel interpreted code; use a dedicated primitive |
| `path`, `wedge`, `repeat` | **no** | no experiment has needed them yet |

Layer features: `opacity`, `visible` and `transform`
(translate/rotate/scale/origin) are rendered. `blend` modes, `clip` paths and
`ref()` cross-layer reads are **not**.

A scene using anything in the "no" column is **refused at load**, by name and
by path:

```
layers[2].element is a 'text', which is outside the subset alhazen renders
layers[2].element.x uses ref() — outside the subset alhazen renders
```

Refusing is the whole design. A renderer that silently skipped a text layer
would produce a stimulus that looks almost right, and "almost right" in a
psychophysics experiment is a result nobody can interpret.

Every expression in a scene, the `background` included, is **compiled at
load**, and every identifier in it resolved against the function library, the
builtin variables (`time`, `dt`, `width`, `height`, `dpr`, `params`) and any
names passed as `load_scene(..., declared_params=[...])`. So a typo in a
ternary branch this session happens never to take is an error when the file
is opened, not on the frame that finally reaches it — which could be minutes
into a session. The same goes for a syntax error or a malformed number such
as `1.2.3`. Each is a `ConfigError` naming the field (`layers[2].element.cx`)
and the expression.

What cannot be known at load is what the values will be. `params.x - 1` is
fine until `params.x` turns out to be a string; `10 ** params.k` is fine until
`k` is large enough to overflow. Those fail on the frame that meets them, as a
`ConfigError` naming the layer, the scene time, the expression, the operator
and the values involved:

```
layers[0] at scene time 1.5 s: scene expression 'params.x - 1' failed:
cannot apply '-' to 'left' and 1: unsupported operand type(s) for -: 'str' and 'float'
```

Dividing by zero is not one of them: as in the studio, `1 / 0` is infinity
and `1 % 0` is NaN.
`scene_param_names(scene)` reports every `params.<name>` a scene reads, which
is how an experiment finds out what a scene wants before running one.

## Determinism

Same scene, same params, same `time` and `dt` ⇒ same pixels. Three things
make that true:

- **The RNG is ported, not substituted.** `scenes/rng.py` is a bit-exact port
  of the studio's mulberry32, pinned by sequences generated from the
  TypeScript itself. `numpy.random` would give different — equally random,
  entirely other — dots.
- **Nothing reads a wall clock.** The renderer is handed `time` and `dt` by
  its caller and reads nothing else that changes from one frame to the next.
- **Dot fields have no incremental state.** A dot's position is computed from
  its index and the current time, so seeking to a moment gives what playing
  to it would.

### What a run shows

That is a promise about one picture, not about a run. Inside a trial,
`SceneStimulus` adds up the `dt` its phase passes on every frame: `ctx.dt`,
the measured duration of the frame just shown. So scene time follows the
flips as they actually happened, not a count of frames. (A trial's first
frame has no measured frame before it and gets 1/60 s.) On a 60 Hz display,
with and without a drop on the second frame:

| frame drawn | 1 | 2 | 3 | 4 |
|---|---|---|---|---|
| no drop: scene time (ms) | 16.7 | 33.3 | 50.0 | 66.7 |
| frame 2 dropped: scene time (ms) | 16.7 | 33.3 | 66.7 | 83.3 |

Frame 2 stayed on screen for two periods, so frame 3 shows the scene two
periods on, and the picture due at 50 ms is never drawn: the scene skips
ahead to where it should be rather than falling behind. Ordinary flip jitter
moves scene time by fractions of a millisecond. That is enough to move a
change keyed to `time` (say `time > 0.5`) by a whole frame when the
threshold falls near one. An expression that reads `dt` sees the measured
value too. What that means for reproducing a run:

- **Two runs of the same trial show the same frames only if every flip took
  the same time.** A real display does not promise that.
- **Any single frame can be rendered again** from the scene time and `dt` it
  was drawn at, because rendering is a pure function of them.
- **The frame log shows where a scene skipped.** `frames.csv` holds every
  measured interval and marks the dropped ones.
- **A design that needs the identical sequence of frames on every run**
  needs a schedule indexed by frame (`FrameTimeline`), which a scene is not.

## Frames made before they are shown (optional)

By default nothing above changes: `SceneStimulus` renders the scene on the
CPU on every frame and hands the window a new texture each time. A task may
ask for the frames to be made before the trial's timed phases instead. Both
options do their work when the stimulus is constructed, which is in
`build_trial`, before the trial's first phase.

```python
# A scene that does not move: rendered once for the trial.
SceneStimulus(setup.display, setup.screen, scene, params=..., frames="static")

# A scene that moves: every frame of a fixed schedule rendered now.
SceneStimulus(
    setup.display, setup.screen, scene, params=...,
    frames="prepared",
    duration_s=params.stimulus_duration.seconds(setup.refresh_rate_hz),
    refresh_rate_hz=setup.refresh_rate_hz,
)
```

| `frames=` | CPU renders | While frames are shown |
|---|---|---|
| `"live"` (default) | one per draw | render, then a new texture, every frame |
| `"static"` | one, at construction | a draw of the one texture |
| `"prepared"` | `round(duration_s × refresh_rate_hz) + 1`, at construction | a draw of a texture made at construction |

- **`"static"` is refused for a scene that moves.** `scene_time_dependence`
  lists every expression that reads `time` or `dt` and every `dotField` not
  pinned still (literal `speed: 0`, no `lifetime`); a non-empty list is a
  `ConfigError` naming them. It errs toward refusing.
- **`"prepared"` frame `i` is the scene at `i / refresh_rate_hz`**, with `dt`
  the nominal period. The live path renders at the *measured* times instead,
  so the two show the same picture only where the flips were on time.
- **Which prepared frame a draw shows** is `advance="time"` (the default):
  the frame nearest the scene time the measured flips add up to, so a dropped
  frame skips ahead exactly as the live path does, and the first draw shows
  the scene 1/60 s in. `advance="frame"` shows the next frame at every draw:
  the same sequence of pictures on every run, and a dropped frame delays it.
  `stimulus.shown` is the index drawn at each draw.
- **Past the last prepared frame the last one is held**, with one warning
  and a count in `stimulus.overrun`. Prepare the scene for as long as it is
  shown.
- **The host arrays are bounded, and only those.** The build is refused,
  before anything is rendered, when the arrays alhazen keeps for the frames
  would take more than `max_prepared_bytes` (512 MiB by default). Per pixel
  per frame that is 3 bytes for the uint8 frame, plus on a real window 12
  for the float32 RGB array handed to PsychoPy: 15 on a real window, 3 on a
  simulated display. `stimulus.prepared_bytes` is what was kept. This is an
  estimate of that host payload, **not a limit on GPU memory or on the
  process**: textures, the driver's copies, PsychoPy's internal copies and
  temporaries are not counted. A scene with a small canvas, scaled up on
  screen, is the usual answer.
- **On a real window** each prepared frame is its own PsychoPy `ImageStim`,
  made at construction. That its texture is on the GPU from then on, and that
  drawing it costs no upload, is PsychoPy's behaviour and is not measured
  here; nothing in alhazen's tests runs on a GPU.

`stimulus.render_count` and `stimulus.draw_count` say how many times the
scene was rendered and drawn.

### A frame budget, at build time

```python
SceneStimulus(..., refresh_rate_hz=setup.refresh_rate_hz, budget="warn")   # or "refuse"
```

The scene's CPU render is timed (three sample frames on the live path; the
frames it renders anyway on the others) and the slowest is compared with
half the frame period (`budget_fraction`). On the live path a scene that
does not fit is warned about or, with `"refuse"`, stops the build. Frames
made ahead of time do not pay the render while they are shown, so they are
reported and never refused. The result is `stimulus.budget`.

What it does not establish, and says so in every message: it times the CPU
render only, on this machine, at build time, by wall clock. It does not time
the texture upload, the GPU draw, the other stimuli, the tracker read or the
flip. A scene that fits may still drop frames, and a build on a laptop says
nothing about the rig. `frames.csv` is the record of what each frame took.

## Size in degrees (optional)

```python
SceneStimulus(setup.display, setup.screen, scene, width_deg=8.0, pos_deg=(5.0, 0.0))
```

`width_deg` (or `height_deg`, not both: a scene keeps one scale for both
axes) is the scene's **full width, centred, endpoint to endpoint**:
`Screen.size2px`, the same convention as a fixation diameter. `pos_deg` is a
**point**: each coordinate from the screen centre along its own axis,
`Screen.deg2px`. Under the default linear model these are the numbers
`deg * px_per_deg` always gave; under `monitor.visual_angle: tangent` a
centred `width_deg=20` subtends exactly 20°.

What it does not do: the scene is still one image scaled by one factor. A
scene placed away from the centre keeps its pixels and subtends less, and
positions *inside* the scene are scene pixels times `stimulus.scale`, not
angles. Without `width_deg` the scene is letterboxed as before.

## A seed per trial (optional)

A scene's randomness comes from its own `seed` fields. To vary it by trial
and be able to say afterwards which field each trial showed, write those
fields as `{"expr": "params.seed"}` and pass a seed:

```python
from alhazen.scenes import trial_scene_seed

seed = trial_scene_seed(setup.cfg.info.seed, setup.trial_index, setup.attempt)
stimulus = SceneStimulus(setup.display, setup.screen, scene, params=..., seed=seed)
TrialPlan(..., stimuli={"scene": stimulus}, record=stimulus.trial_record())
```

`trial_scene_seed` is an unsigned 32-bit integer computed from the session
seed (in `session.json` and the snapshot), the trial index, the attempt and
a name (to tell two scenes in a trial apart), and from nothing else: not
from a shared generator's state and not from a clock. A trial served again
after an abort has another attempt number and so another seed.

A seed passed to a scene that does not read `params.seed` is a
`ConfigError`: it would be recorded and change nothing (`seed_param=` names
another param). `stimulus.trial_record()` gives the trial's row
`scene_seed`, `scene_frames`, `scene_scale`, the drawn size in px and in
degrees, and the position; with the seed, the scene file and the params, any
frame of the trial can be rendered again with `headless_render`.

## The expression language

Any numeric field can be `{"expr": "..."}`. It is a small language of its own
— arithmetic, comparisons, a ternary, a fixed function set, seeded noise — and
it is **parsed, never `eval`'d**: a scene is data from a file, and handing a
file to `eval` is handing it the interpreter.

Parity with the studio matters more than agreement with Python, so several
behaviors are deliberately JavaScript's:

| Expression | Here (and in the studio) | Plain Python would give |
|---|---|---|
| `round(2.5)` | 3 | 2 (banker's rounding) |
| `round(-2.5)` | −2 | −2 |
| `-1 % 3` | −1 (sign of the dividend) | 2 (sign of the divisor) |
| `mod(-1, 3)` | 2 | — (the language's own, always non-negative) |
| `-2 ** 2` | 4 (unary binds tighter) | −4 |
| `2 ** 3 ** 2` | 512 (right-associative) | 512 |
| `1 < 2` | 1.0 | True |
| `0 \|\| 7` | 7 (returns the operand) | 7 |

Every row is pinned by `tests/fixtures_expr_parity.json`, generated by running
the studio's own `expr.ts` under node — so these agree with what the
TypeScript does, not with a second reading of what it appears to do.

`time` is in **seconds**; `dt` is in **milliseconds**. That is the format's
quirk, kept exactly, so an expression written in the studio means the same
thing here.

## Pixel parity

`tests/unit/test_scenes_golden.py` renders the studio's own reference scenes
and compares against its committed PNGs — which were produced by Skia, a
production 2-D rasteriser. Measured, then pinned:

| scene | mean abs difference | pixels differing by > 8/255 |
|---|---|---|
| stripes | **0.00** (pixel-identical) | none |
| grating (sine) | 0.24/255 | none |
| gabor | 0.24/255 | none |
| circle | 0.15/255 | 0.6% |
| polygon | 0.18/255 | 1.3% |
| grating (square) | 2.27/255 | 0.8% |

Where the differences are, and why:

- **Anti-aliased rims.** Two rasterisers cannot agree pixel-for-pixel on an
  edge: where a boundary falls between pixels, one may write 200 and the
  other 55. That is the 0.6% on the circle and most of the 1.3% on the
  polygon. Interiors and flat fills are exact — there is a test asserting
  precisely that.
- **The square wave's transitions.** A square grating flips between two
  levels; half a pixel of difference at the flip is a whole-value difference
  at 0.8% of pixels.
- **Nothing else.** The procedural primitives match to within a single
  luminance level, because they are the same arithmetic on the same grid.

Getting there required matching two conventions exactly, both of which were
wrong on the first attempt and both of which are the kind of thing that
produces a stimulus that looks plausible and is not what was designed:

- a grating is sampled at **integer offsets from the patch centre**, not at
  pixel centres — half a pixel is a visible phase shift at a high spatial
  frequency;
- a positive stripe `offset` moves the pattern **left**, not right;
- a grating's amplitude is `127 × contrast` — a fixed fraction of the 8-bit
  range, so contrast means the same at every `baseLuminance`;
- stripes default to `period: 1`, `thickness: 1`, and bars are **not clipped**
  to the box in the direction they repeat;
- a polygon fills by **nonzero** winding, so a self-crossing outline has no
  hole in it;
- strokes are **centred** on the edge, lines have **butt** caps and **miter**
  joins, and `dash` runs along the whole path's arc length;
- layer `opacity` **replaces** the inherited alpha, so the innermost declared
  value wins;
- a `dotField` seeds a stream per dot, treats the first
  `round(count × coherence)` dots as the signal set, honours `lifetime` and
  `wrap`, and defaults `speed` to 60 px/s.

## Coordinates

A scene is written in logical pixels with y growing **down** from the
top-left, like a canvas. alhazen's screen is centered pixels with y growing
**up**. The conversion happens once, in `SceneStimulus.scene_to_screen` —
never inside the drawing code, which is why `render.py` can be read against
the scene format directly.

A scene declares its own canvas with the format's own top-level `width` and
`height`:

```json
{ "version": 1, "background": "#808080", "width": 400, "height": 400, "layers": [...] }
```

It is rendered at that size and **letterboxed** onto the screen: one scale
factor for both axes, so a 4:3 scene on a 16:9 screen gets bars at the sides
rather than being stretched into a stimulus whose spatial frequency differs by
axis. The factor is `stimulus.scale`, recorded rather than implicit — an
analysis converting a scene coordinate into degrees needs it — and
`stimulus.size_px` is the drawn rectangle. Pass `scale=` to override it; a
scene that declares no size is rendered at the screen's own size, where the
letterbox factor is exactly 1.

```python
stimulus.scene_to_screen(200, 0)   # the scene's top-centre, in centered px
```

An earlier version of alhazen read the size from an invented `canvas:
{width, height}` block. Scenes written against that still load, with a
warning; move the two fields up a level.

## Versioning

A scene carries `version`. alhazen renders version 1 and refuses anything
else, telling the user to open it in the studio and save it: the studio
carries the format's migrations, and alhazen deliberately does not fork them.

## Using one in a task

```python
from alhazen.scenes import SceneStimulus, load_scene

scene = load_scene(HERE / "drifting_gabor.json")
stimulus = SceneStimulus(setup.display, setup.screen, scene, params={"contrast": 0.8})
# ...then hand it to any phase that draws stimulus keys:
TrialPlan(phases=[...], stimuli={"scene": stimulus})
```

`examples/scene_stimulus/` is that, complete: a drifting Gabor shown inside a
fixation trial, with the experiment varying its orientation and the scene
file owning everything about how it looks.
