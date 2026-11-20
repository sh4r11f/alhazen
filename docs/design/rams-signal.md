# Rams + Signal: the design of the platform and the dashboard

Status: built on the branches `design/rams-signal` and `design/rams-signal-platform-2` (the platform's arrangement), not released. It applies to the Experiment Platform
(`platform-web`, both the Mana and the standalone hosts) and to the dashboard
(`src/alhazen/cli/assets`). It changes how things look and where they sit, never what they do:
every page, control and flow that exists on `main` stays.

## The idea

One instrument. The body and every control follow Dieter Rams' Braun products: matte warm greys,
raised keys, pill buttons, switches, a knob where a mode is set, a dial only where a value is read
against a range, and one orange. Whatever the rig or the system reports sits in a dark display
window in a monospaced face, as on a measuring instrument: consoles and logs, the live monitor, run
output, commands to copy, counters and readouts. Inputs are white.

The structure follows an instrument app: a rail on the left of every app page, a search bar on
top, dense lists with a detail view, and on the dashboard the signal path of a run (experiment,
rig, eye tracker, subject, mode) above its controls.

## Rules from the review (19 Nov 2026)

1. Search bars, and every other input, are white.
2. One button colour. Filled buttons are orange; there are no black buttons. Everything else is a
   raised light key.
3. The landing's hero picture is the alhazen bird (`platform-web/assets/hero.svg`, the murmuration
   of dots in a dashed circle), not a monitor or dials.
4. The logo is the Penrose triangle (`platform-web/assets/penrose.svg`). Its second colour follows
   `--accent`.

## Colour

Light theme (default):

| Token | Value | Use |
|---|---|---|
| page | `#e6e4df` | the body behind everything |
| surface | `#f1efea` | raised panels (rail, lists, cards) |
| surface-2 | `#e9e7e1` | wells and inset areas inside a panel |
| key | `#f9f8f5` | button faces, the selected rail item, the selected segment |
| field | `#ffffff` | inputs, search bars, selects, text areas |
| ink | `#2b2b29` | text |
| ink-2 | `#55534d` | secondary text |
| muted | `#66635c` | labels, meta (AA on page and surface) |
| line | `#dcd9d1` | hairlines |
| line-strong | `#c9c5bc` | dividers that must show |
| field-border | `#7f7b72` | the outline of every field (4.2:1 on white, 3.7:1 on a panel) |
| accent | `#f06c1e` | filled buttons, the Start control, selected marks, logo |
| on-accent | `#1c1a17` | labels on orange (white on this orange fails AA) |
| accent-ink | `#b23f08` | orange used as text on light surfaces; the focus ring |
| live | `#3ccf7e` | lamps for live or healthy, live readouts inside displays |
| live-ink | `#17703d` | green used as text on light surfaces |
| warn | `#f06c1e` | lamps that need attention (same orange: "needs your hand") |
| bad | `#c2412b` | fault lamps |
| bad-ink | `#a3301c` | red text: danger keys, errors (5.5:1 on the page) |
| display | `#1d1d1b` | display windows |
| display-ink | `#e9e7e1` | text in displays |
| display-muted | `#8f8c84` | timestamps and labels in displays |
| display-warn | `#ff9a5c` | warnings in displays |

Dark theme: one flat near-black, no tinted gradients. page `#0c0c0e`, surface `#141417`,
surface-2 `#101013`, key `#1f1f23`, field `#0a0a0c` with a `#6e6e76` outline, ink `#ededef`,
ink-2 `#c4c4c8`, muted `#a1a1aa`, line `#26262b`, line-strong `#3a3a40`, accent `#f2782f`,
on-accent `#140a04`, accent-ink `#ff9a5c` (also the focus ring), live `#3ccf7e`, live-ink `#5fd895`, bad `#ff6b6b`, bad-ink `#ff8a80`,
display `#050506` (darker than the panels), display-ink `#e9e7e1`.

Every text colour pair must pass WCAG AA (4.5:1, or 3:1 for text of 18.66 px bold or 24 px);
check the numbers, do not judge by eye.

## Type

- Albert Sans (400, 500, 600) for text and controls.
- JetBrains Mono (400, 500) for every number, id, version, path, time, command and readout, with
  tabular figures.
- Sizes: body 14.5 to 15 px; labels 12.5 to 13 px semibold in muted; page titles 28 to 30 px
  weight 500; the landing headline 56 to 64 px weight 500.
- Both fonts are vendored (SIL Open Font License 1.1) as latin variable woff2:
  `AlbertSans-latin.woff2` (sha256 `acf304385d0648fd9377eff186c269f2802a5311d3ae62dca46683b05c9c2b48`) and
  `JetBrainsMono-latin.woff2` (sha256 `1e06740a02a443fb7f3eeda8fcaa685a0f6c620e3f01e6666e847295469ce3ad`),
  with `OFL-AlbertSans.txt` and `OFL-JetBrainsMono.txt`, in `platform-web/assets/fonts` and
  `src/alhazen/cli/assets/fonts`. The Mana host may load the same families from Google Fonts.
- Manrope stays in the platform only for the lettering inside the experiment emblems, which keep
  their drawing.

## Shape and depth

- Panels: radius 20 px, `0 1px 0 rgba(255,255,255,.8) inset, 0 1px 3px rgba(0,0,0,.08)`.
- Keys and buttons: pill (radius 999 px), `0 1px 0 rgba(255,255,255,.85) inset, 0 1px 2px rgba(0,0,0,.16)`.
- Fields: radius 12 px, white, `inset 0 1px 2px rgba(0,0,0,.10)` plus a 1 px `field-border` outline.
- Display windows: radius 12 px, recessed: `inset 0 2px 3px rgba(0,0,0,.55), 0 1px 0 rgba(255,255,255,.8)`.
- Thumbnails of experiments: circles with a light ring.
- No card inside a card: inside a panel, group with spacing and hairlines.

## Components

- **Buttons.** Primary: orange fill, dark label, weight 600. Secondary: raised light key. Quiet:
  text only. Danger: a key with red text. One primary per region where possible.
- **Search bar.** White field, search icon, the shortcut as a small keycap when one exists. It must
  do something on every page it appears; leave it out where nothing can be searched.
- **Segmented control** for tabs and single-choice filters: a recessed pill track (`#dcd9d2`), the
  chosen segment a raised key. Counts in mono.
- **Switches** for on/off filters (keep checkbox semantics: `input type=checkbox` or
  `role=switch`, label clickable, keyboard works).
- **Lamps** (9 px dots) for state: green live or healthy, orange needs attention, red fault, hollow
  ring off or idle. Always with a text label.
- **Display windows** for consoles, logs, run output, the live monitor, commands to copy and
  readouts. Inside: green for live or good lines, orange for warnings, muted for timestamps.
- **Signal path** (dashboard run page): the run's experiment, rig, eye tracker, subject and mode as
  raised keys joined by short wires, each with its lamp, ending in the round orange Start.
- **Dials** only for a value read against a meaningful range (calibration error against the rig's
  limit, trials done of the total). Never decorative.
- **Rail.** A raised panel on the left of app pages: the logo and name, the pages with their counts
  in mono, and where the data exists, the machines with their lamps. The chosen page is a raised key.

## Layout

- Platform Home: a top header (logo, links, sign in or pair). The hero has the headline, a short
  paragraph and the two buttons on the left and the bird on the right. Then the journals of the
  original papers (from the listings' citations), every experiment as circles in one panel under
  a search, Watch every trial (an illustration of the dashboard, always labelled as one), How it
  runs with each host's real commands, and footer columns.
- Platform app pages (Browse, an experiment, My library, My machines, Account): the rail, a white
  search bar on top with the page's actions on its right (the orange one last), then the page.
  Below about 760 px the rail becomes a top bar.
- Browse: the list and a detail pane beside it. Rows are larger (circular logo, id in mono, title,
  one meta line with the version and the number of assumed values, the row's action); choosing one
  fills the pane (stimulus display, facts, actions, activity) and choosing it again opens it. Below
  about 1100 px the pane is hidden and a row opens its page. Grid stays a choice. Filters:
  categories, switches for hardware, subjects and protocol, collections, and a year range.
- An experiment: breadcrumb in mono, the title with version and alhazen pills, segmented tabs, and
  on Overview a main panel (the stimulus display drawn from the task guide in a dark monitor, the
  trial phases, the description, the lead parameters with file and line) beside Design, Versions,
  Recent runs and About.
- My library: one table with an Ask bar above it. My machines: cards (state display, facts, Open
  dashboard and Rig configs, then the rest), a card for pairing, and the list as a choice.
- Only real data is shown: a part with no source (test results and diffs in My library, a total
  trial count or condition matrix the listing does not document, a machine's graphics card) is
  left out, and the landing's trial display is labelled as an illustration.
- Dashboard (arranged as the mockup's four dashboard screens, 2026-11-20; the stylesheet is
  `workspace_layout.css`):
  - Rail (every page): logo and the alhazen version in mono; the machine chip (this machine's
    name and the open experiment) in a display window; the open experiment's pages (Session
    setup, Live session, Sessions, Results; General and Data under a hairline); Experiments here
    with versions in mono; the Rig as lamps with words; Settings at the foot (the workspace's own
    pages, Ask AI, Shut down, the theme). Below 861 px it is the compact band above the page.
  - Session setup: the signal path as the top bar, ending in Simulate first (a light key) and the
    round Start; three panels side by side, Rig check | Calibration | Session (330 px); More
    options folded under them, holding every other option of the launch.
  - Live session: the run's keys, its state and time in a display window, Stop; left, the live
    monitor framed in a bezel, the last trial's events as a phase strip, the console; right
    (352 px), the counter display, dials, trials per condition, the experiment's grouped means
    and the rig's lamps.
  - Sessions: heading with the count and the machine, New session; the modes as a segmented
    control with counts, Sort by; the list with status rings; the totals in a display window;
    the launches.
  - Results: heading with the Session picker and the actions (one orange); a panel of dials;
    the session's figures two across; the run's media.
  - Every value comes from a real source (the rig config and its measurements, `/api/system`,
    the session's live monitor, the saved session). An element whose value is not there is
    left out, never filled from the mockup's illustrative numbers.

## Reference

The mockup this follows (nine screens, illustrative values) is kept outside the repository with
the redesign study; this file is the contract.
