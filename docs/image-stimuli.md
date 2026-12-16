# Image stimuli and prepared image sets

`alhazen.stimuli` shows bitmaps as experiment stimuli: photographs, gratings
and other patterns saved as images, presented one after another inside a
trial. Three pieces do it:

- an **image set**: a folder of prepared 8-bit PNGs with a manifest that
  pins every file by checksum (`alhazen.stimuli.imageset`);
- **preparation**: turning local pictures into a set whose mean luminance and
  RMS contrast are under control, without clipping
  (`alhazen.stimuli.imageprep`, `alhazen stimuli prepare`,
  `alhazen stimuli check`);
- **`ImageStimulus`**: one of a set's items on screen, every item made into a
  texture before the first trial (`alhazen.stimuli.image`).

Everything here is opt-in. A task that declares no image set and builds no
image stimulus writes the same files as before.

**Nothing on this page has been run on a rig.** It was tested against the
simulated display, the existing fakes, and a PsychoPy window on a software
(Mesa) OpenGL renderer under X11. The checks that remain are
[listed at the end](#what-remains-to-be-checked-on-a-rig).

## A sequence of pictures in a trial

```python
from alhazen.display.frames import FrameTimeline
from alhazen.stimuli import load_image_set, make_image, session_item_codes
from alhazen.task import phases

image_set = load_image_set("stimuli/my-set")      # checks every file; decodes none
codes = session_item_codes([image_set])           # {"id": 1, ...}: the session's codes


def build_trial(setup):
    # Size and memory are decided from the files' headers; then every item
    # is decoded and made into a texture here, before the trial's first
    # frame. Build it once and reuse it for a long session.
    # size_dva=None draws the files at their own size.
    image = make_image(setup.display, setup.screen, image_set, size_dva=6.0)

    timeline = FrameTimeline(90)
    for position, item in enumerate(["face-01", "house-07"]):
        onset = position * 45
        payload = {"item": item, "code": codes[item], "presentation": position + 1,
                   "role": "test"}
        timeline.at(onset, "image", "item", item)      # stim.item = item
        timeline.show("image", onset, onset + 30)
        timeline.event(onset, "STIM_ON", payload)
        timeline.event(onset + 30, "STIM_OFF", payload)
    return phases.FrameSequence(timeline), {"image": image}
```

`examples/image_sequence/` is the whole thing as a task that runs under
`simulate`, `demo` and `movie`.

### `ImageStimulus`

`make_image(display, screen, images, size_dva=None, pos_dva=(0, 0), item=None,
resample="warn", max_upscale=2.0, max_bytes=512 MiB, max_source_px=64 MP)`
returns an `ImageStimulus` on a rendering backend and a
`SimulatedImageStimulus` on the simulated one. `images` is an `ImageSet` or a
mapping from item id to a uint8 array.

- **Prepared before the first trial.** Construction makes one texture per
  item (on a window, one PsychoPy `ImageStim` each). `stim.item = "<id>"`
  then selects a texture that exists: no file read, no decode and no texture
  upload happens inside the frame loop. An id the stimulus was not built with
  is refused. Drawing with no item selected is an error, not a blank.
- **Plan first, then load one at a time.** Each item's size is taken from
  its file's header (or its array's shape). From those alone the geometry,
  the off-screen refusal, the single-input ceiling and the memory budget are
  decided, so a set that is refused has had nothing decoded or converted.
  Then each item in turn is read, checked against the manifest's checksum,
  decoded from those same bytes, resampled if it has to be, and only its
  drawn-size array is kept; the file-size picture is released before the next
  file is read. Showing a large set small never holds the set at its files'
  size. The header is only the plan: a file whose decoded size differs from
  its header is refused.
- **Size** is the picture's longer side in degrees, as a centred full width
  (`Screen.size2px`); the other side follows the aspect ratio. `None` is the
  files' own size. **Position** is the centre in centred degrees
  (`Screen.deg2px` per axis). Both are converted once. The rectangle is
  snapped to whole pixels, and one that would leave the screen is refused at
  construction, with its extent and the screen's.
- **One texture pixel per screen pixel.** A picture is drawn at exactly its
  texture's size, with no interpolation. When the drawn size equals the
  file's, the screen shows the file's values. When it does not, the picture
  is resampled once, on the CPU, at construction (Lanczos when shrinking,
  bilinear when enlarging), so the window and the stand-in show the same
  pixels; `stim.scale` and `stim.resampled` say so.
- **A resampled prepared set does not have its manifest's statistics.** The
  manifest's mean and contrast are of the files' pixels; resampled pixels
  are other pixels (shrinking a pattern lowers its contrast). For a set whose
  manifest records preparation settings this is never silent, whether the
  picture is shrunk or enlarged:
  `resample="warn"` (the default) logs a warning with both sizes and the size
  that would draw the files as they are; `resample="refuse"` refuses with the
  same message; `resample="allow"` only records it. In every case
  `stim.statistics_as_manifest` is false and the session's record says so
  ([below](#what-a-session-records)). To keep the statistics, draw the set at
  its own size (`size_dva=None`) or prepare it at the drawn size:
  `alhazen stimuli prepare --rig <rig.yaml> --size-dva <deg>` makes the
  canvas that many pixels.
- **Upscaling.** An enlargement beyond `max_upscale` (default 2.0) is logged
  as a warning with the factor; it is not refused.
- **Memory.** A set that needs more than `max_bytes` (default 512 MiB) is
  refused before anything is loaded, and the message has the item count, the
  sizes and every number. The number is an estimate from sizes and formats,
  and has two parts:
    - *kept*, 14 bytes per drawn pixel per item: the uint8 RGB array alhazen
      keeps (3), the image handed to PsychoPy (3), its RGBA8 texture (4) and
      its pixel-unpack buffer (4);
    - *transient*, for the one item being loaded: the file's bytes, its
      decoded picture twice (the decoder's and the array), and the resampled
      picture, in the file's own channels. For a 256 px greyscale file drawn
      at 40 px that is the file plus 132,672 bytes.

  It is the same on a simulated display, so a rehearsal refuses what the rig
  would. It is not read back from the graphics driver, and it does not count
  arrays the caller passes in and keeps.
- **A single oversized input.** A picture of more than `max_source_px`
  pixels (default 64 megapixels, which is 192 MiB as RGB) is refused from
  its header and never decoded.
- **Time.** `stim.construction_s`, with the memory figures, is in one log
  line and in `stim.report()`.

### On the simulated display

`SimulatedImageStimulus` does everything the real one does before the window
and records instead of drawing: `draws` (the item at each draw),
`item_changes` (every value `item` was set to), `draw_count`, and `frames`
(the drawn item's pixels per draw, as `SceneStimulus.frames` does).

Pictures are composited from the same arrays wherever alhazen makes a
picture without a window:

| Where | What shows the image |
|---|---|
| `--mode movie` | `timeline_frames(timeline, stimuli, screen)` yields one screen-sized frame per flip of a `FrameSequence`'s timeline, with each picture painted where the window would put it (`stim.paint(frame)`). `PaintedDisc` stands for the fixation point. |
| `--mode demo` | Demo opens a real window, so the task draws the real `ImageStimulus` (`Task.demo_views`). |
| `SceneStimulus`-style record | `stim.frames`, `stim.last_frame`. |
| Operator's trial view (schematic) | `stim.schematic()` gives the picture's exact rectangle in degrees, named after the item. The trial view draws outlines, not bitmaps; drawing the picture itself there would need a new shape kind in the live monitor's page, which this does not add. |

## Image sets

```
my-set/
  imageset.yaml
  images/
    face-01.png
    ...
```

```yaml
schema_version: 1
name: my-set
version: '1'
preparation: {mode: grayscale, canvas_px: 256, aperture: circle, target_mean: 0.5,
              target_rms_contrast: 0.2, ...}     # every setting used
statistics: {n_items: 40, mean: {min, max, mean, sd}, rms_contrast: {...}}
items:
  - id: face-01                  # [A-Za-z0-9_.:/-]+
    file: images/face-01.png     # inside the set's folder
    sha256: 9f2c...              # of the file's bytes
    class: face                  # a free label
    source: https://example.org/collection   # a URL or text
    licence: CC-BY-4.0
    notes: optional
    statistics: {mean, rms_contrast, michelson_contrast, n_aperture_px,
                 mean_canvas, rms_contrast_canvas, min, max}
    preparation: {source_px, footprint_px, requested_rms_contrast,
                  largest_rms_contrast, achieved_rms_contrast, contrast_lowered}
rejected: []                     # items left out by --drop-rejected, with reasons
```

`load_image_set(folder)` reads the manifest and checks every file against
it **without decoding a picture**: the checksum is computed by streaming the
file in pieces, and the format and size are read from its header. Loading a
set therefore costs no picture's memory, however large the files, and an
image stimulus decides its geometry and budget (`max_bytes`,
`max_source_px`) before the first decode. A file that differs from the
manifest is refused at load, naming the file and both checksums.

A picture is decoded only by `ImageSet.read(id)`, which an image stimulus
calls once per item: it reads the file once, hashes the bytes it read and
decodes from those same bytes. So what is decoded is always what was
verified, even if the file changed after the set was loaded; such a file is
refused at the read. Files are 8-bit greyscale or 8-bit RGB PNGs; a palette,
an alpha channel or 16 bits is refused. Unknown manifest keys are errors.
`load_image_set(folder, verify=False)` reads only the manifest.

**Codes** are the 1-based positions of the sorted item ids, 0 meaning "no
item", as the presentation contract defines them. `item_codes(ids)` is that
assignment. `session_item_codes(sets)` is the one mapping for a session: it
runs over every declared set's ids together, refuses an id two sets share,
and is both what `session.json` records and what a task puts in its events'
payloads.

Both call `alhazen.data.presentations.assign_item_codes`, the one place codes
are assigned. A task that also declares presentation events
(`presentations = PresentationEvents(...)`, [data](data.md)) needs no
`item_set()`: the session takes it from the declared image sets
(`session_item_set(sets)`), so `<base>_presentations.csv` and
`presentations.codes` carry the codes of `display.image_sets`, and the
exposure ledger counts each item under its set's name and file checksum.
`examples/image_sequence` does this.

## What a pixel value means

All statistics are in **display-linear units**: 0 is the bottom of the
display's luminance range and 1 the top. Whether a file value is that
depends on the window's gamma, so this is how a value travels on the PsychoPy
backend (PsychoPy 2026.2.5; read from its source and checked by reading the
framebuffer back):

1. **File to framebuffer.** `ImageStimulus` hands PsychoPy each item as an
   8-bit RGB image (a greyscale file has its one channel repeated).
   `ImageStim` uploads it as an unsigned 8-bit texture and draws it with its
   `imageStim` shader, which with the default colour and contrast writes the
   texture's value unchanged. Drawn one texture pixel per screen pixel with
   no interpolation, the framebuffer value of a pixel is exactly
   `file value / 255`. A test opens a window, draws each item and compares
   the framebuffer with the file, pixel for pixel (`-m display`).

   The same route with a float array is different and is not used: an
   `(h, w, 3)` float array in -1..1 goes through that shader unrescaled, so
   everything below 0 is black. Only a 2-D float array is treated as signed.
2. **Framebuffer to video signal.** alhazen applies a rig's stored gamma
   (`<rig>_gamma.yaml`, from `alhazen calibrate gamma`) by setting
   `window.gamma`, which PsychoPy implements as the graphics card's lookup
   table: `signal = framebuffer ** (1 / gamma)` per gun. Nothing in a
   stimulus's values changes; the table is after the framebuffer.
3. **Signal to light.** The display's own response is the curve that was
   fitted, `luminance = min + (max - min) * signal ** gamma`.

So **with the rig's gamma correction applied**, a file value `v` produces
`min + (max - min) * v / 255`: a fraction of the luminance range, to the
accuracy of the fit. A set's mean of 0.5 is then the middle of the luminance
range and its RMS contrast is a luminance contrast (exactly so when `min` is
0; otherwise the contrast of luminance above the black level).

**Without a stored gamma**, the table is whatever the window opened with,
and a file value is a code value: the light is `v / 255` raised to the
display's exponent, the mean of the picture is not the middle of the range,
and its contrast in luminance is not the manifest's. alhazen does not claim
otherwise:

- a session that declares an image set records, in `session.json`
  (`display.image_sets.sets[].luminance`), `claimed: false` and a sentence
  saying why, and writes the same sentence to `session.log` as a warning;
- `alhazen stimuli check <set> --rig <rig.yaml>` prints `NOT LUMINANCE` and
  the reason for a rig with no gamma file.

`claimed` is true in one case: a stored gamma was applied and the set's
files hold linear values.

**A set encoded for a display.** `--encoding-gamma g` writes file values as
`linear ** (1 / g)` instead (the default, 1, writes linear values). Its
statistics are still in display-linear units, measured after decoding. Such
a set is for a display that runs with no correction and whose response has
that exponent, which is the situation of a high-bit-depth mode (below). It
is recorded as `basis: set_encoding_assumed`, never as claimed: nothing in a
session measures the display's exponent. Shown on a rig that also applies a
stored gamma, the correction would be made twice; the record and
`stimuli check --rig` say `double_correction`.

**The background.** The window's background is PsychoPy's mid-grey, code
127.5, which an 8-bit framebuffer holds as 128. A set prepared to a target
mean of 0.5 has background pixels of 128 (0.502), the same code, so an
aperture's edge meets the window without a step. Another target mean leaves
a visible square unless the task draws its own background.

### High bit depth

A rig's `display.high_bit_depth` (M16 or C48) needs the identity gamma ramp,
so a stored gamma is not applied and `display.gamma` records it as withheld.
`ImageStimulus` does not change that path and adds nothing to it: its
textures are ordinary 8-bit textures drawn into the same window.

What an 8-bit PNG means there: it still has at most 256 levels per channel.
The framebuffer value is `v / 255`, and the device's 16-bit value is that
fraction of its range, so every level of the file is representable, but the
picture gains no intermediate levels from the mode. And because no
correction is applied, a set with linear file values is not luminance on
such a rig (`claimed: false`); a set prepared with `--encoding-gamma` for
the panel's measured exponent is the way to show controlled luminance there,
recorded as an assumption. C48 halves the horizontal resolution, so a
picture's pixels are paired; that has not been examined here.

## Preparing a set

```bash
alhazen stimuli prepare photos/ --out stimuli/my-set \
    --source "https://example.org/collection" --licence CC-BY-4.0 \
    --aperture circle --mean 0.5 --rms-contrast 0.2 \
    --rig configs/rig-lab.yaml --size-dva 6
alhazen stimuli check stimuli/my-set --rig configs/rig-lab.yaml
```

Preparation reads **local files only**; fetching pictures is not alhazen's
job. The source is a directory (every image in it and below; an item's id is
its path without the suffix and its class is its folder; `--source` and
`--licence` are required and apply to all) or a YAML list file:

```yaml
licence: CC-BY-4.0          # default for items that give none
items:
  - {file: photos/a.jpg, id: face-01, class: face, source: "https://example.org/a"}
```

The same as a library call: `prepare_image_set(sources, out_dir, name=,
version=, settings=PreparationSettings(...))`, with `SourceImage(id, image,
class_, source, licence, notes)` where `image` is a path or an array in
display-linear units. `prepare_image(array, settings)` prepares one picture
and returns its 8-bit values and measurements.

What happens to one picture:

1. **Linearise.** A source file's values go through the inverse sRGB
   transfer function (`--source-encoding linear` for files that already hold
   linear values). Files with transparency are refused.
2. **Greyscale** (default): the linear RGB is weighted into one channel with
   the Rec. 709 luminance weights (0.2126, 0.7152, 0.0722). `--colour` keeps
   three channels, and its statistics are of that same weighted sum. The
   weights are nominal: a rig's true weights are its guns' measured
   luminances.
3. **Fit** without distortion onto a square canvas (`--canvas-px`, or
   `--rig` with `--size-dva`): one scale factor, the longer side filling the
   canvas, centred. The rectangle the picture covers is its footprint.
4. **Aperture** (`--aperture circle`): a disc of `--aperture-diameter` (a
   fraction of the canvas side, default 1) whose edge falls from 1 to 0 over
   `--edge-width` (default 0.1 of the side) as a raised cosine. The
   background is the target mean.
5. **Targets.** With window `w` (the aperture times the footprint) and
   target mean `T`, the item is `T + g * w * (x - c)`. **The pixels inside
   the aperture are those where `w > 0`**: the disc out to the end of its
   edge, or the footprint when there is no aperture. `c` and `g` are the
   closed-form values for which those pixels have mean exactly `T` and
   standard deviation over mean exactly the target RMS contrast.
6. **No clipping.** The largest `g` that keeps every pixel in 0..1 is known
   exactly. An item that needs more is reported with its numbers (the range
   it would need, and the largest contrast that fits). By default it is
   rejected and **nothing is written**; the command exits 1. Two explicit
   options change that: `--on-clip lower-contrast` gives the item the largest
   contrast that fits and records the achieved value
   (`preparation.achieved_rms_contrast`, `contrast_lowered: true`), and
   `--drop-rejected` writes the set without the item and lists it under
   `rejected` in the manifest. No value is ever clipped and no item
   disappears without a record.
7. **Quantize and measure.** Values are encoded, rounded to 8 bits, and the
   statistics are measured from the rounded values: mean, RMS contrast and
   Michelson contrast inside the aperture; mean and RMS contrast over the
   whole canvas (lower under an aperture, because the background has none);
   minimum and maximum.

Quantization moves the measured values off the exact targets by a small
amount: a two-level pattern asked for 0.2 measures 0.202, because its two
levels must land on codes.

`alhazen stimuli check <set-dir>` measures every file again, prints the
table and the spread across items, and exits 1 when an item's mean is more
than `mean_tolerance` (default 0.004, about one 8-bit code) or its RMS
contrast more than `contrast_tolerance` (default 0.01) from the set's
targets, both absolute, or when a file's measurement is not the one the
manifest records. An item whose contrast was lowered by the explicit option
is held to its recorded contrast and marked `contrast lowered` in the table;
the spread shows it. `--rig` adds what the set is on that rig (above).

### Synthetic generators

Plain, deterministic functions that return pictures in display-linear units
for the same pipeline:

- `gabor(size_px, size_dva, orientation_deg=0, spatial_frequency_cpd=1,
  sigma_dva=size_dva / 6, phase_deg=0, contrast=1, mean=0.5)`:
  `size_dva` is the angle the image's width is shown at, so the spatial
  frequency is in cycles per degree; orientation is counter-clockwise from
  vertical; a frequency above two pixels per cycle is refused.
- `walsh_pattern(n, sequency_x, sequency_y, size_px=n)`: a two-dimensional
  Walsh (sequency-ordered Hadamard) pattern on an `n` by `n` grid, `n` a
  power of two; `sequency_x` sign changes across and `sequency_y` down.
  `hadamard_matrix(n)` and `walsh_matrix(n)` are the matrices.

## What a session records

A task declares its sets:

```python
class MyTask(Task):
    def image_sets(self):
        return [self.image_set]          # ImageSet objects
```

and `session.json` gets `display.image_sets` before trial 1, completed at
the session's end with how image stimuli used each set:

```json
{"gamma": {"applied": false, "...": "the same record as display.gamma"},
 "codes": {"face-01": 1, "house-07": 2},
 "sets": [{"name": "my-set", "version": "1", "manifest_sha256": "...",
           "encoding_gamma": 1.0,
           "targets": {"mean": 0.5, "rms_contrast": 0.2, "canvas_px": 256},
           "luminance": {"claimed": false, "basis": "none", "statement": "..."},
           "statistics_scope": "... of the file's own pixels ...",
           "usage_scope": "... a draw call is not evidence of a flip ...",
           "image_stimuli": [{"native_px": [256, 256], "size_px": [256, 256],
                              "size_dva": 6.0, "scale": 1.0, "resampled": false,
                              "constructed": 1, "draw_calls": 5400}],
           "statistics_apply": "as_prepared",
           "items": [{"item": "face-01", "code": 1, "class": "face", "sha256": "..."}]}]}
```

Two separate questions are answered per set, and the manifest's mean and
contrast apply to what the session drew only when both say yes:

| Field | Question | Known |
|---|---|---|
| `luminance.claimed` | Do pixel values stand for luminance through this window's gamma? | when the session is built |
| `statistics_apply` | Did the image stimuli that made draw calls use one file pixel per screen pixel? `as_prepared`: all of them. `resampled`: at least one did not. `no_draw_calls`: none drew. `no_targets`: the manifest records no preparation. | at the session's end, because stimuli are built during it; until then `image_stimuli` is empty and the value is `no_draw_calls` |

**What `image_stimuli` is, and is not.** It is the geometry each image
stimulus built from the set was constructed with (one entry per distinct
geometry), with `constructed`, the number of stimuli built with it in this
session, and `draw_calls`, the number of times they were asked to draw. It
says whether the manifest's statistics are applicable to those stimuli. It
is not evidence that a picture reached the screen: a draw call puts a
picture in the back buffer, and only a flip shows it. Which item was on
screen, and from which flip to which, is in the session's events (`STIM_ON`
and `STIM_OFF`, stamped with their flips) and the frame log.

The record belongs to one session. Building a session's record starts each
set's usage afresh, so an `ImageSet` object shared by two sessions in one
process reports each session's own stimuli; a stimulus kept from an earlier
session and drawn again appears in the later one with `constructed: 0` and
that session's draw calls. A session that crashes before its end keeps the
record as it was written before trial 1; its log still has the resampling
warning.

Codes are `session_item_codes` over the declared sets. The manifest checksum
pins the item list and every file's checksum, so the record identifies the
pixels. The session log repeats each set's line, as a warning when its
statistics are not luminance on this display.

`FrameTimeline.event(frame, name, payload)` carries a payload to the flip
that shows the frame, which is how `STIM_ON` and `STIM_OFF` get `item`,
`code`, `presentation` and `role`.

## What remains to be checked on a rig

None of the following has been done; no rig, display, photometer or
high-bit-depth device was available.

1. **Framebuffer equals file on the rig's GPU and driver.** Run
   `pytest -m display tests/unit/test_image_stimulus.py
   tests/integration/test_image_sequence_example.py` on the rig. It passed
   on a software renderer only.
2. **Luminance.** With the rig's gamma applied, show uniform items of
   several levels through `ImageStimulus` and read them with a photometer:
   luminance should be linear in file value. Then measure one prepared item's
   mean (a spot meter over the aperture, or a camera) against its target.
3. **Frame timing with textures.** Run the example with a realistic set
   (item count and size) and read `frames.csv`: no dropped frame on the flip
   that changes the item. First use of a texture may cost more than later
   ones on some drivers; if it does, draw each item once before the first
   trial.
4. **Memory.** Compare the reported estimate with the GPU's own figure for a
   large set, and find the size at which the driver starts evicting.
5. **Construction time** for the real set on the rig's disk, against the
   inter-trial interval if the stimulus is built in `build_trial` rather
   than once.
6. **High bit depth** (M16, C48): that an 8-bit item renders as described,
   that C48's pixel pairing does not alter it, and the exponent to prepare
   for.
7. **Pixel alignment**: on a display with a scaled framebuffer (a Retina
   panel), that one texture pixel is one device pixel.
8. **The background code**: that the window's mid-grey and a prepared
   item's background are the same code on the rig (128), so an aperture has
   no visible square.
