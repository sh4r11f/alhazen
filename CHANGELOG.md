# Changelog

Notable changes, newest first. This project follows [semantic
versioning](https://semver.org): the public API is everything exported from
`alhazen` and the names the API reference lists module by module. Three things are
also compatibility contracts, because they live on disk and outlast any one
version:

- **`core.rng.STREAMS`** is append-only. Removing or reordering a stream
  changes what every seed produces.
- **`RESERVED_EVENTS`** may gain names, never lose them; an analysis reads
  them out of old data.
- **The run-directory layout** (file names, column meanings, the manifest and
  snapshot formats) changes only in a major version, with a documented
  migration.

All three are pinned by `tests/unit/test_contracts.py` against a recorded
baseline, so breaking one fails the suite rather than a stranger's analysis a
year from now. The full policy — what a bump means, how a release is cut, and
what every on-disk schema version is — is in
[docs/versioning.md](docs/versioning.md).

Each section below is `## <version> - <YYYY-MM-DD>`, newest first, and the
newest one always matches `version` in `pyproject.toml`. `Unreleased` collects
changes that have landed on `main` but not shipped; cutting a release renames
it to the new version. `scripts/release_check.py` enforces all of that.

## Unreleased

### Added

- **`link` in `server.json`.** `true` when the dashboard can be reached
  through the terminal link, `false` when it was started without it; absent
  from a dashboard older than this. A tool can tell which it is without
  starting one.
- **This dashboard from a paired page (Mana's Open dashboard).** The terminal
  link has a `dashboard` call that passes one request (GET or POST) of the
  paired page on to this computer's dashboard and hands back its answer
  (`cli/link_forward.py`): its pages, its API and the monitors it passes on, so
  sessions are started and controlled from Mana. The session still runs here;
  no frame waits for the network. `dashboard_assets` and `dashboard_asset` give
  the dashboard page's own parts with their sha256. An answer too long for a
  line (1 MiB) comes in chunks, and a held long poll holds up no other call.
  The dashboard's token and the monitors' tokens stay on this computer.
- Requests from Mana are marked `X-Alhazen-Remote: mana`. For them **Browse…**
  is off with the reason and paths are typed; no chooser or browser window
  opens on this computer. Every change asked for from Mana is one line on the
  dashboard's console and in `remote_writes.jsonl` in its state folder
  (`cli/remote_access.py`).
- From Mana the dashboard shows and acts on only the experiments in the connected
  library; requests naming any other are refused. None is added from there: the
  page has a button that opens the library on the platform, and shows a copy
  once it is put on this computer.
- From Mana a running session of an experiment that is not in the library can be
  watched, not controlled: its monitor, gaze and camera are shown, and every
  request that acts on it is refused with the reason. The link's `runs` call
  says so per run (`watch_only`), and lists no other run of such an experiment.
- The library connection is changed only on this computer: connecting and
  disconnecting are refused from Mana.
- **`alhazen dashboard --link-view-only`** (also
  `ALHAZEN_DASHBOARD_LINK=view-only`, or `{"view_only": true}` in `link.json`
  in the state folder; `alhazen machine link --link-view-only`): Mana can show
  this machine's dashboard and change nothing. Without it, control is allowed.
- The link's `camera` topic: the live monitor's eye-camera frames as PNG, only
  while subscribed, at most 10 a second and 400 kB of pixels each; frames that
  come in between are dropped and the session never waits.
- **The live monitor for a paired page, started by the dashboard.** A page
  paired with this computer through a terminal window (Mana Terminal 2.5 or
  newer) can show a running session's live monitor
  ([docs/workspace.md](docs/workspace.md#this-dashboard-from-a-paired-page-the-terminal-link)).
  `alhazen dashboard` runs the link for its own state folder, on a background
  thread of its own process (`cli/terminal_link.py`, standard library only;
  never in a session's process, and it starts no process of its own). It joins
  the newest live terminal window on this computer that offers the app
  channel, waits quietly while there is none (one line on the console, a look
  every 3 s), and joins another when its window closes. `GET /api/state` has a
  new `terminal_link` field: `{enabled, attached, window, view_only}`. Turn it off with
  `alhazen dashboard --no-link` or `ALHAZEN_DASHBOARD_LINK=0`.
- **`alhazen machine link`**: the same link as a command of its own, for a
  dashboard started with `--no-link` (`--sid` names the window). It does not
  start when the dashboard already runs the link for that state folder, and
  stops when such a dashboard takes the folder over.
- The link offers the window the calls `runs`, `snapshot`, `assets` and `asset`
  (the monitor page this dashboard shows for a run, in parts with their
  sha256) and one topic per monitor channel (`gaze`, `trial`, `trial_state`,
  `commands`, `state`, `streams`), asked only while subscribed, through the
  dashboard's loopback API and monitor proxy.

### Changed

- **A session whose simulated subject never completes a trial now stops.**
  With the task's autopilot supplying gaze (`--mode simulate`, and `--gaze
  autopilot` in the other modes, with a window or `--headless`), a
  `simulation()` whose gaze never satisfied fixation ended every trial
  `NO_FIXATION`, each was served again, and the session ran until it was
  killed: a task's `max_consecutive_failures` only pauses, and with nobody in
  the chair the pause resumes by itself. Now 50 trials in a row that were not
  completed end the session, with the count of each outcome and what to look
  at: "Stopped: 50 trials in a row were not completed (50 NO_FIXATION). The
  simulated participant never did what the task waits for. Check the gaze
  that MyTask.simulation() returns against the fixation window." The files
  are closed and the trials so far kept under the rehearsal root,
  `session.json` has `"status": "stopped"` and the reason, and the command
  exits 1 where it used to print `session complete`, so the dashboard shows
  the run as failed with the reason. The streak follows the rules of
  `max_consecutive_failures` (a completed or `DROPPED_FRAMES` trial ends it;
  `PAUSED` and device-cut trials do neither) on a count of its own, and the
  task's limit works as before. There is no setting for it, and a session
  with a person in the chair is not limited.
- **`alhazen dashboard` comes up sooner.** Importing `alhazen` no longer
  imports everything it exports (the names load on first use), pandas and
  paramiko load when first used, and building the command line no longer
  imports the analysis for `verify-recording`'s defaults. Measured on a
  Windows VM by `scripts/profile_dashboard_start.py`: warm, process start to
  address 0.8 s before and 0.5 s after; with no `.pyc` files, 3.6 to 4.5 s
  before and 1.8 to 2.0 s after. What the pages show is unchanged.

### Fixed

- Live session shows the measured frame-drop count during and after a run,
  including through Mana. Results counts all recorded drops, even when the
  frame table display is capped.
- Live session and Results identify whether Correct is measured over
  completed trials or trial attempts.

- Live session counts fixation breaks and aborts from trials that did not
  complete, and shows a dash when the report does not provide both counts.
- The dashboard sidebar opened from Mana names the rig's computer instead of
  saying it is connected to localhost.

- **The dashboard's terminal link could outlive `close()`.** Its thread waited in
  `select` with a limit and then read a socket that waits without one, while
  `stop()` shut that socket down and closed it from another thread; on macOS a
  read that began in that moment never returned. The socket no longer blocks in
  any thread: every read and write waits in `select` with a limit, `stop()` wakes
  the thread through a socket pair, and only that thread closes its socket. A
  long line still goes out whole however slowly the window reads it.
- **Test mode on a rig with a simulated display and the mouse tracker.**
  `--mode test --rig lab-rehearsal` (and any rig extending it) ended in
  `AttributeError: '_RecordingWindow' object has no attribute
  'getContentScaleFactor'`: the mouse tracker was handed the simulated
  display's stand-in for a window. Test mode is for a person to sit through,
  so on any rig whose display is simulated it is now refused before anything
  is written, in one sentence naming `--mode simulate --headless` or a rig
  with a screen, whatever the tracker and the task. That includes a
  simulated display with no tracker, which used to start with blank gaze and
  never end for a task that waits for fixation. `--mode test --simulate
  tracker --gaze autopilot` (or `--simulate all`) still runs there. The
  command line, the workspace's launch and the duration estimate say the
  same sentence. Simulate there no longer builds the mouse when a task has
  no autopilot tracker. Run and training with something else simulated
  refuse in one sentence too, and run mode's refusals no longer recommend
  `--mode test` on a rig with no window. `make_tracker` refuses the pair for
  any other caller. `tests/unit/test_modes_windowless_rigs.py` runs every mode against
  those rigs with and without `--headless` and `--windowed`.
- **Two `alhazen dashboard` started at once opened a dead address.** The one
  refused the workspace read `server.json` before the other had written its
  own, found the record of a dashboard killed weeks earlier, and opened and
  named that address. The holder now replaces the record as soon as it has
  the lock, and the one refused waits (up to 30 s) for a record whose process
  exists and whose address answers with its token as this workspace's
  dashboard before naming or opening it; if none does, it opens nothing and
  says so. If the holder goes away meanwhile it serves the workspace itself.
  `--no-browser` opens nothing in any of these.
- Collapsed live-monitor warnings put the problem before the explanation;
  a note reporting zero dropped frames no longer warns on that count.
- Session setup keeps the unregistered-subject section open when a
  background response redraws the form.
- The launch blocker keeps its disclosure and keyboard focus on a
  background redraw when the reason has not changed.
- Live monitor plots now fill responsive cards instead of leaving a band of
  unused space beneath the chart. Compact empty cards stay below populated
  charts, and warnings remain visible when chart notes are collapsed.
- The dashboard keeps launch and stop controls at the top of the session
  page, and keeps Setup and General fields readable on very wide screens.

## 4.4.0 - 2026-12-23

### Added

- **`alhazen.agent`: build an experiment from a description**
  ([docs/agent.md](docs/agent.md)). `alhazen.agent.build(...)` takes a title, a
  brief or methods text, optional attached files and a provider, model and
  your own API key, and returns the files of a runnable experiment on the
  `alhazen new` starter with a report (the plan's summary, the checks, the
  completed-session comparison, token usage). With `base=` it changes an
  existing experiment from its files instead. It writes nothing and needs no
  account, service or web server. The draft is planned and written in bounded
  requests, checked statically on every host and, where the host has a process
  sandbox, by running its own tests and a simulated session; failures go back
  for at most two repairs, and a draft that still fails is not returned.
- **`alhazen build`**: the same from a shell:
  `alhazen build --title ... (--brief TEXT | --methods FILE) [--attach FILE ...]
  --provider ... --model ... --out DIR [--knowledge FILE] [--json]`. The key is
  read from the provider's environment variable (`ANTHROPIC_API_KEY`,
  `OPENAI_API_KEY`, `GEMINI_API_KEY` or `GOOGLE_API_KEY`), never from an
  argument, and is never printed, logged or written. An `--out` folder that is
  not empty is refused; a failed draft writes nothing and exits 1 with the
  reason; a host without a sandbox runs the static checks only and says so.
  The description may be 40,000 characters; longer text is refused, never cut.
- The sandbox is bubblewrap on Linux and nothing weaker: no network, writes
  only in the check folder and a private `/tmp`, reads only of the system
  folders, the interpreter with its packages and the check folder (the home
  directory and other disks are not bound). The interpreter's packages are
  found from where they are installed, never from the import path, so the
  folder a program is started from, a script's folder and `PYTHONPATH`
  folders are not bound; an alhazen that is importable only from such a
  folder gets no sandbox, with the reason. A self-test tries each of these,
  including a write and a read outside and a look at the caller's home,
  starting folder and import path, before the sandbox is used; macOS,
  Windows and a Linux without bubblewrap run the static checks only. What a
  check reads back must be a regular file inside the session's own folder
  (no links, linked folders, FIFOs or devices), and a step's output is read
  with a fixed memory bound.
- Checks that gave a wrong answer: a completed session counts only its own
  run's records; a session nobody answers in needs no response column
  (the result and the report note that the named column was not recorded); a
  changed experiment with static problems its base already had still runs its
  tests; a repair of a failed execution check is accepted only after the
  checks ran again; problems inside attached original files are not reported;
  a Google model is accepted as `<name>` or `models/<name>`.
- `knowledge=` / `--knowledge FILE` replaces the packaged guide the prompts
  carry (`alhazen/agent/knowledge/experiment-anatomy.md`) for one build, and
  the report records the sha256 of the text used.
- `alhazen.agent` is a new layer directly below `alhazen.cli` and above
  `alhazen.platform_client`. `import alhazen` and every other command leave it
  unloaded. No new dependencies.

- Tasks can set the window's background colour, including between trials
  and behind instructions and pause screens. Existing tasks keep mid-grey.
  The colour used is saved in `session.json`.

- Rigs can move experimenter commands to different keys, including shortcuts
  such as Ctrl+P. With commands on shortcuts, tasks can use plain letters as
  responses without treating the shortcuts as answers.
  A key pressed with Shift, Alt or Ctrl held is matched to an exact shortcut
  first. If there is none, the held modifiers that no shortcut of that key
  uses are ignored: with the default keys Shift+P still pauses and
  Ctrl+Shift+C still quits, and with pause moved to Ctrl+P a subject's
  Shift+P counts as the answer P. A chord that uses a modifier some shortcut
  of that key uses, but matches none, does nothing and is not an answer.
  During a trial Ctrl is never ignored to reach a command, so Ctrl+P with
  the default keys still does nothing.

### Changed

- On the pause menu, Ctrl+C now does nothing. It used to be read as C and
  start a calibration. During a trial it ends the session, as before.

### Fixed

- The live monitor's gaze: a trial's last samples reach the page when the
  trial ends, not with the next trial's first frame. They used to wait through
  the inter-trial interval (about 530 ms late at an ITI of 500 ms), and the
  session's last trial never sent its last batch. `TrialEngine` takes a new
  optional `on_trial_end(trial_index, t)` hook, called right after the flip
  that takes the trial's last frame off; `GazeFeed.end_trial` is wired to it.
  The batch interval and the 60 Hz cap are unchanged.

## 4.3.0 - 2026-12-21

### Changed

- When a session pays for calibration or validation targets, the
  experimenter's accept now pays at the press by default. Set
  `reward.accept_pays: measured` to keep paying when the target is measured.
  Sessions that pay for no target are unchanged, including which gaze window
  a manual validation uses.

## 4.2.0 - 2026-12-21

### Added

- **Eye traces** in the live monitor ([docs/live_monitor.md](docs/live_monitor.md#eye-traces)):
  a new panel kind, `traces`, and a default "Eye traces" panel in the Gaze
  group of every session with an eye tracker. Each recent trial's gaze path
  is drawn as a line on equal axes in degrees (the record's own
  coordinates), the most recent 100 trials overlaid, coloured by the first
  condition, targets marked, the newest trial on top; a blink breaks the line.
  By default a trace starts at the onset event of the trial's gaze-response
  phase; `from_event` and `window_ms` choose another window. Built between
  trials from the frames the session already records (an incremental cursor
  and a bounded store in `live_monitor/traces.py`), so nothing is added to the
  frame loop. In the saved `figures/live_monitor.html` too, with hover, a
  table and figure export like the other panels.

### Changed

- **Browse…** in the dashboard opens the operating system's own folder
  chooser (File Explorer, Finder, the desktop's dialog) on the computer the
  dashboard runs on, and the folder chosen is taken; for a Python
  interpreter it is the file chooser. A new route, `POST
  /api/manage/choose-path`, opens it in a short-lived process
  (`cli/native_chooser.py`): tkinter first on Windows, with PowerShell's
  Windows Forms dialog behind it; `osascript` first on macOS and `kdialog`
  or `zenity` first on Linux, with tkinter behind them.
- **A path is a field you type or paste in**, with **Browse…** beside it, in
  every place the dashboard asks for a folder or a file (Register an
  experiment's folder and interpreter, Project settings' interpreter, a local
  upload server's folder). The field shows the whole path; Browse… fills the
  same field. A pasted path loses the space around it and the quotes of File
  Explorer's "Copy as path" (`"C:\lab\my experiment"`). The list the field used to be is
  gone, and with it the separate line to type a path: the experiment folder
  no longer lists the folders already registered (reading one again is the
  Overview card's **Reload from disk**), and the interpreters found are
  suggestions under the field, opened by focus or typing and taken with the
  arrow keys and Enter. On focus the list is whole, with the one the field
  holds marked "Current"; typing narrows it. An empty interpreter field reads "Find it in the
  folder" and still means that. Where the system's chooser cannot open (a
  browser on another computer, a dashboard with no display, no chooser
  installed), Browse… is switched off with the reason as its tooltip and in
  a line under the field, and the field is still typed in.
  A path the chooser or a suggestion wrote is never changed (a folder's name
  can end in a space on macOS and Linux), and the dashboard's server uses a
  path as it is sent: registering, the folder check and a local upload
  server's folder strip the space around it only when nothing is there
  under the path as sent. A registered experiment is its recorded folder,
  exactly: **Reload from disk**, **Re-check environment** and Project
  settings' Save read that folder and no other, and when it is gone they say
  "The folder … is no longer there" and change nothing.
- **Unsaved changes** are asked about in a small dialog of its own, centred
  above the page or the dialog it is about, instead of a strip placed in the
  page: "Unsaved changes", what would be lost, and **Keep editing** (the
  default; Escape and a click outside do the same) or **Discard changes**.
  When it asks is unchanged: a link to another page, Back and Forward, a
  dialog's close and Escape, and the browser's own question on a reload.

### Fixed

- **Browse… on Windows** opens File Explorer's own chooser ("Select Folder",
  or "Open" for a file) as a dialog of the browser window: in the middle of
  that window, in front of it and active, so the first click or key goes to
  it, with no taskbar button of its own, and the browser is active again
  when it closes. Before, the tkinter dialog opened with its corner at the
  middle of the screen, reaching to the screen's lower right, under a feather
  icon, and was not the active window: the first click only activated it.
  The chosen path is written the way Windows writes it,
  `C:\lab\exp` and not `C:/lab/exp`. tkinter and then PowerShell's dialog
  are still used when Explorer's cannot be opened.
- A folder or file chosen with **Browse…** in the first seconds after the page
  loaded is no longer dropped. The page's first refresh, two seconds after it
  loads, redraws an open dialog; the chooser then answered to a Browse… key
  that was no longer on the page, and the field stayed empty with nothing
  said. The answer now goes to the same field of the redrawn dialog. Seen on
  Windows, where the first Browse… of a session took longer than that; the
  same on every platform.
- **Browse… on macOS** opens the usual "choose a folder" panel, in front and
  in the middle of the screen, and active: the first click on a folder
  selects it. It is `osascript`'s own panel (JavaScript for Automation), so
  no other application is asked for anything: macOS shows no "wants access
  to control" prompt, and there is no Python icon in the Dock. When the panel
  is answered the browser is made the active application again, so the next
  click on the page works the first time. tkinter is the fallback. The
  tkinter panel was hung from a withdrawn window at a corner of the screen,
  so it opened there, cut off by the screen's edge with its buttons out of
  reach.
- **Browse… on macOS answers with the path that was picked**, not with the
  file a symbolic link points to. A virtual environment's `python` is a link
  to the base interpreter, so picking `.venv/bin/python3.12` put the base
  interpreter's path in the field, and saving it failed with "cannot import
  alhazen". The panel is now an open panel that does not resolve aliases; a
  linked folder stays the link too. The file the field holds is selected as
  the panel opens, in its own folder.
- The tkinter chooser, on every platform, opens in the middle of the screen:
  its parent window is one invisible point there, on top, instead of a
  withdrawn window at a corner. On macOS it is given no parent, so it is a
  panel of its own and not a sheet.
- A required path field (Register an experiment's folder) no longer says
  "… is required." while Browse…'s chooser is open. The chooser takes the
  keyboard from the browser's window and the Browse… key is disabled while
  it waits, and both counted as leaving the field. Moving between a field's
  own controls, or the window losing the keyboard, is no longer leaving it.
  Neither is Reset, which hides itself while it has the keyboard: a folder
  chosen and then Reset no longer says the folder is required.
- The dashboard no longer brings up "Allow Python to find devices on local
  networks?" as it starts on macOS, nor waits for the answer. Python's HTTP
  server looked up the name of 127.0.0.1 as it bound (a reverse DNS lookup,
  for a name the dashboard never reads); the dashboard binds without it, as
  the live monitor already did.
- Browse… no longer says "The chooser is open on this computer. It can be
  behind this window." as it opens, since it opens in front; it says so only
  when the chooser has not answered after eight seconds.
- Register an experiment: the folder list no longer has an empty, ticked
  row. A path field with nothing chosen shows a placeholder ("Choose a
  folder…") and ticks nothing, in every dialog that has one; the folders
  already registered are listed under "Registered here". A folder is still
  required.
- A dialog opened on the dashboard's Overview in the first seconds after the
  page loaded (Register an experiment) is no longer closed by the first
  background refresh. Overview's address dropped the part that names the
  open dialog, so the redraw had nothing to open again; with something typed
  the dialog stayed but Back no longer closed it.
- On a DATAPixx3 with no VIEWPixx, a session no longer prints `ERROR:
  Invalid device for current operation` while it starts. The display record
  read the scanning-backlight register, which only a VIEWPixx has; it is now
  read only when `DPxDetectDevice('VIEWPIXX')` finds one and is otherwise
  recorded as not applicable (`display.vpixx.interface`).

## 4.1.2 - 2026-12-18

### Fixed

- Dashboard: Update config in a rig's settings no longer drops event choices
  without a word. Which events flash the photodiode patch and which pulse a
  sync line are each session's, never written into a machine's rig config, so
  Update config saved the rest, said "updated" and threw the choice away: the
  next session flashed nothing. It now saves the rest, keeps the event choice
  for the next run (as Use for this run does), and says so. The rig's
  settings, opened for the session's rig, also start from the event choice the
  next run will use, rather than from the config's empty lists.

## 4.1.1 - 2026-12-18

### Fixed

- Dashboard: an experiment can be deleted from the dashboard. Every Overview
  tile has a menu (Open, Reload from disk, Archive or Restore, Delete from
  dashboard), and "Unregister" is now called "Delete from dashboard" on the
  General page and in the Experiments list. None of these needs the
  experiment opened first, so an experiment that cannot be read can still be
  deleted. Deleting forgets the registration only: the folder and its data
  are never touched, and registering the folder again brings it back.
- Dashboard: registering a folder that is registered already reads it again
  instead of refusing with "already registered". This is how an experiment
  updated to a newer version (a new alhazen pin, other tasks, a new
  environment) is loaded again. Its notes, archive state and chosen
  interpreter are kept; an interpreter that is gone gives way to the folder's
  own `.venv`; the cached task schemas are dropped. Reload from disk does the
  same from a tile or the Experiments list.

## 4.1.0 - 2026-12-18

### Added

- `reward.accept_pays` (`measured`, the default, or `press`): when a target
  the experimenter accepts is paid. `measured` pays it when the device or
  the walk has sampled or measured it: the TRACKPixx3 after sampling, the
  EyeLink on inferred acceptance, a validation when the window after the
  press is measured, and the mouse stand-in's manual accept not at all.
  `press` pays at the press, as 4.0.0 always did: SPACE, ENTER or the live
  monitor's Resume pays the target as it is accepted, on the EyeLink (once
  the accept has been sent to the Host PC for a target that is up, recorded
  as `manual_sent`), the TRACKPixx3 and the mouse stand-in, and in a
  validation the stable fixation before the press is the measurement and is
  paid with it. Automatic accepts are paid when they were; a target is paid
  once, a skipped or missed one never. No subject kind, rig or stage turns
  `press` on. On the dashboard: **Calibration accept pays** (When measured /
  At the press) in a parameter set's reward fields. Carried by the policy's
  dump, scaling, volume conversion and a training stage's copy.
- `REWARD` events for a target carry `accept_pays`, the mode the session ran
  under. A tracker may take `set_calibration_accept_pays(mode)`; one without
  it reports its accepts when it always did.
- **Rig testing tasks** ([docs/rig-tests.md](docs/rig-tests.md)):
  `alhazen rig-test --rig <rig> --all`. Six alhazen tasks that check a rig
  by running trials, on any rig: RT1 display and timing (refresh, dropped
  frames, and the photodiode: which NI input it is on, found from coded
  flashes, and its latency), RT2 eye tracker, RT3 reward (paid and withheld
  trials, commanded against played), RT4 event lines (every mapped line,
  missing or extra pulses named by event, bit and trial), RT5 recording, and
  RT6 a dress rehearsal with everything on. Bench by default (the autopilot
  as the eye, the pump on a dummy load) or `--tester`. One report per run,
  JSON and text, under `<data_root>/rig-tests/`. Tested on stand-ins and on
  synthetic SpikeGLX recordings; not yet run on a rig.


### Changed

- **A manual accept is paid when measured again by default**, as before
  4.0.0; paying at the press is `accept_pays: press`. In a validation the
  window measured is again the `sample_s` after the press, and a press is
  taken only when the newest `sample_s` before it is a stable fixation
  (otherwise `ACCEPT NOT TAKEN`, the target stays up).
- The mouse stand-in's automated calibration routine pays its targets (it
  paid nothing before).
- The coverage floor is 87% (was 89%): the Experiment Platform's tests left
  with it (they also exercised `alhazen.platform_client`), and CI on
  GitHub's shared runners deselects the `timing` tests.
- Tests that sleep or bound real elapsed time (the analog event lines, the
  sync lines, software-timed NI-DAQ reward) are marked `timing`; CI on
  GitHub's shared runners deselects them, every other run keeps them.


### Fixed

- The automated participant (`AutomatedGazeTracker`, used by `--gaze
  autopilot` and the examples' `--auto`) compared whole tracker messages,
  which arrive tagged (`stim_on ## trial=...`), so it never looked at the
  target and every simulated saccade trial ended NO_SACCADE. It now reads
  the message's text.
- `verify-recording` read a `trial` column that session event tables do not
  have (they write `trial_index`), so its mismatches never named the trial.
- The live monitor no longer prints a `ConnectionResetError` traceback into
  the session's console when the page closes or reloads mid-response.
- mypy passes with numpy 2.2, the last numpy for Python 3.10
  (`hadamard_matrix`).
- The export tests on Windows say the folders are private, as an export there
  has to; they failed before, on a system without file modes.


## 4.0.0 - 2026-12-18

The first public release. alhazen was developed privately until now; the
sections below 4.0.0 are those internal versions, kept for the record. Their
numbers continue here because alhazen reads them (the dashboard decides which
flags a project's own alhazen understands from its version, and every recorded
session names the alhazen that ran it), so the public line carries on from them.
Only tags from 2.x to 3.0.0 are in this repository.

### Changed (breaking)

- alhazen is now licensed under the GNU GPL, version 3 or later. The internal
  versions were under the MIT License.

- The Experiment Platform (`alhazen.experiment_platform`: catalogue, accounts, machines,
  the AI assistant and its web app) has moved out of alhazen into the separate
  `alhazen-platform` package. `alhazen platform ...` is available when that package is
  installed. The `platform` extra is gone.
- What a rig shares with a platform (the library protocol, bundles, sources, access
  rules, upload servers and sealed secrets) is now `alhazen.platform_client`; import
  it from there instead of `alhazen.experiment_platform`. `alhazen library`,
  `alhazen machine`, rig sync and upload servers work as before.

### Added

- Other packages can add `alhazen <command>` subcommands through the
  `alhazen.commands` entry point group: an object with `add_parser(sub)` and
  `run(args) -> int`. A plugin never replaces a built-in command, and one that fails
  to load prints a warning instead of breaking alhazen.

### Fixed

- The scaffold template's hidden files (`.gitignore.template`) ship in the
  wheel, so `alhazen new` from an installed alhazen writes a `.gitignore`.

### Added

- **Monkey calibration and validation**
  ([docs/eye-tracker.md](docs/eye-tracker.md#paying-for-targets)). Not run
  on a rig: tested against the stand-ins for the EyeLink Host PC and the
  TRACKPixx3, and on the mouse stand-in.
  - `reward.on_validation_target`: the amount for a validation target.
    Unset, it pays `on_calibration_target`, as before. It is scaled, converted from a volume, dumped, checked and
    recorded as `on_calibration_target` is.
  - `reward.validation_pays` (`fixation`, the default, or `within_limit`).
  - Two walk commands, on the keyboard and on the live monitor beside
    Reward. **S, Skip target**: leave the target unaccepted and unpaid; it
    is recorded as `skipped`, counts as missed in a validation, and comes
    back after the others in a TRACKPixx3 or mouse stand-in calibration.
    Not offered in an EyeLink calibration: the Host PC cannot leave a point
    unaccepted. **N, New picture**: another picture on a picture target,
    from the same deck and seed stream, recorded in `targets_shown` with
    `new_picture`.
  - Two target motions, `calibration_target.motion: ring_shrink` and
    `ring_knock`, each with its own block, on every tracker and in
    alhazen's validation and drift correction. `ring_shrink`: a thin ring
    shrinks from 2.5× the target to its edge, 3 times a second.
    `ring_knock`: a thin ring goes out to 2× and back once a second and
    knocks each time it is back, until the target is fixated or accepted;
    `targets_shown` records `motion_stopped_t` and `motion_stopped_by`
    (`on_target`, `accepted`, `ended`). In a validation or drift correction
    "fixated" is a stable window of gaze within 4° of the target's centre;
    an eye holding still elsewhere does not stop the ring, and that
    tolerance gates no payment, acceptance or pass/fail. A calibration has
    no position estimate, so its ring stops when the target is taken. The knock is generated in
    code. `--calibration-motion` and the dashboard take both.
    In the rig editor's fields, changing Motion takes the options of the
    motion left out of what is saved, says so beside Motion, and puts them
    back if that motion is chosen again before saving. Text is saved as
    written, so options beside another motion are refused there.
  - `REWARD` events for a target carry `accepted`: `manual`, `auto`, or
    `manual_sent` (an EyeLink calibration accept sent to the Host PC, which
    does not say whether it took the target).

### Changed

- **A manual accept pays at the press.** SPACE, ENTER or the live monitor's
  Resume now pays the target as it is accepted, in a calibration and a
  validation, on the EyeLink, the TRACKPixx3 and the mouse stand-in (which
  paid nothing before). On an EyeLink the payment is made once the accept
  has been sent to the Host PC for a target that is up, recorded as
  `manual_sent` (the experimenter's judgement, not the Host PC's
  acceptance), and the inferred acceptance that follows does not pay the
  target again. Automatic accepts are paid when they were.
- **A manual validation measures the fixation before the accept, not
  after it.** SPACE commits the newest `sample_s` of gaze and pays in the
  same moment; when that window is not a stable fixation the press takes
  and pays nothing, the target stays up and the progress line says
  `ACCEPT NOT TAKEN` with the reason (S records the target as missed).
  Before, the window was the `sample_s` after the press. In the automated
  routine a SPACE takes the window only when it is a stable fixation,
  unless `validation_pays` is `within_limit`. A drift correction is
  unchanged: its window follows the press.
- **A validation target is paid for a stable fixation, whatever its
  error.** Until now it was paid only when its error was within the
  worst-target limit; `reward.validation_pays: within_limit` keeps that.
  Pass and fail are unchanged. A drift correction's target is not paid, as
  before.
- The calibration target hook is called with the target index and how it
  was accepted (`TargetAcceptedHook`, `set_calibration_target_hook`); a
  tracker that calls it with the index alone is read as `auto`.


## 3.23.0 - 2026-12-16

### Added

- **Image stimuli and prepared image sets** (`alhazen.stimuli`,
  [docs/image-stimuli.md](docs/image-stimuli.md)). Not run on a rig: tested
  on the simulated display and on a PsychoPy window with a software
  renderer; the docs page lists the rig checks that remain.
  - `ImageStimulus` (`make_image`): one of a set's bitmaps on screen. Every
    item is read, verified and made into a texture at construction, before
    the first trial; `stim.item = "<id>"` (so
    `FrameTimeline.at(frame, key, "item", id)`) selects one with no file
    read, decode or texture upload in the frame loop. Size is the longer
    side in dva (`Screen.size2px`, or the files' own size), position in
    centred dva; an image that would leave the screen is refused and an
    upscale beyond `max_upscale` (default 2) is warned about. Geometry and
    memory are decided from the files' headers before anything is decoded: a
    set over `max_bytes` (default 512 MiB, an estimate covering the textures
    and the loading of one item) or a single picture over `max_source_px`
    is refused with the numbers, and items are then loaded one at a time
    with only the drawn-size array kept. A prepared set drawn at another
    size than its files' is resampled, which changes its statistics: that
    is warned about (`resample="warn"`, the default), refused
    (`"refuse"`) or only recorded (`"allow"`). Construction time and memory
    are reported.
  - On the simulated display the stand-in (`SimulatedImageStimulus`)
    records draws and item changes, and `timeline_frames` composites a
    `FrameTimeline`'s frames from the set's own pixels, so a movie shows
    the real pictures.
  - Image sets: `imageset.yaml` beside `images/`, with per-item `id`,
    `file`, `sha256`, `class`, `source`, `licence`, `notes` and measured
    statistics. `load_image_set` checks every file's checksum (streamed) and
    header without decoding a picture, and refuses a file that changed;
    `ImageSet.read` decodes one picture from bytes it has hashed again.
  - Preparation: `prepare_image`, `prepare_image_set`, and
    `alhazen stimuli prepare <source-dir-or-list> --out <set-dir>`:
    greyscale or colour, fitted onto a square canvas, optional circular
    aperture with a raised-cosine edge, target mean and RMS contrast over
    the pixels inside the aperture in display-linear units. An item that
    cannot reach the targets without clipping is reported with its numbers
    and rejected (nothing is written), or by `--on-clip lower-contrast`
    given the largest contrast that fits, recorded. `alhazen stimuli check
    <set-dir> [--rig <rig.yaml>]` prints the table and the spread, fails on
    an item outside tolerance, and says whether the set is luminance on the
    rig.
  - Generators: `gabor` and `walsh_pattern` (`alhazen.stimuli.generators`).
  - `Task.image_sets()`: a task that declares its sets gets
    `display.image_sets` in session.json (name, version, manifest checksum,
    items with codes from `session_item_codes`, the gamma in effect). On a
    rig with no stored gamma the record and the session log say the set's
    statistics are not luminance. At the session's end the record gains
    `image_stimuli` (the geometry each image stimulus was constructed with,
    how many were constructed and their draw calls; not evidence of a flip)
    and `statistics_apply`, which is `as_prepared` only when every stimulus
    that drew used one file pixel per screen pixel.
  - `FrameTimeline.event(frame, name, payload)`: an event may carry a
    payload, which `FrameSequence` emits with it
    (`FrameTimeline.event_payloads_at`). Events without one are unchanged.
  - `examples/image_sequence/`: fixation, then three pictures with blanks
    between, with `STIM_ON`/`STIM_OFF` carrying `item`, `code`,
    `presentation` and `role`; runs under `simulate`, `demo` and `movie`.
- **The presentation table** (opt-in). A task that declares which of its
  events are a presentation's onset and offset
  (`presentations = PresentationEvents(onset="STIM_ON", offset="STIM_OFF")`)
  gets `<base>_presentations.csv`: one row per stimulus item that reached the
  screen, interrupted trials included, with frame counts, missed refreshes,
  gaze summaries, lags and counts. Built by the session, journalled per trial
  and rebuilt by `alhazen recover`; listed in `session.json` with the
  item-to-code mapping (`alhazen.data.presentations.assign_item_codes`); read
  by `load_run(...).presentations`; in the pseudonymized and BIDS exports.
  A task that declares image sets gets its item set from them: one mapping
  for `display.image_sets`, the image events and the table
  (`alhazen.stimuli.item_codes` now calls `assign_item_codes`), an id two
  sets share stays refused, and `examples/image_sequence` declares its
  presentation events.
- **The exposure ledger** (`<data_root>/exposure/`): per subject and item,
  the presentations, time on screen, dates and sessions. Written once per
  session by real `run` and `training` sessions only; readable by a task
  before trial 1 (`setup.exposure.count(item)`), by
  `alhazen exposure <subject> [--set <name>]` and by the dashboard's data API
  (`/api/data/exposure`).
- **Rows are held to one item identity.** Each presentation row is checked
  as its trial is tabled: against the declared item-to-code mapping, or, for
  a task that declares no items, for one code per item and one item per
  code; a position is a positive whole number used once; an offset event
  belongs to a presentation the trial showed, comes after its onset and
  repeats its item and code. A run with a fault is flagged, not stopped: everything acquired is
  written as sent, the rows go to `<base>_presentations_flagged.csv`,
  `session.json` says `presentations.valid: false` with the faults, and the
  exposure ledger is not updated by the session, by `alhazen recover` or by
  `alhazen exposure --record`.
- **An exposure count is of an image.** A session looks each item up under
  its own image set, id and file checksum, so an id reused in another set,
  or other bytes under the same set and id, are not counted in
  `n_before_session` or `setup.exposure`. Presentations whose checksum is
  unknown on one side are `unverified`: not counted, and not novel.
  `ExposureLedger.id_totals` adds an id up across sets and checksums, for
  reporting only.

A task that declares no presentations writes the same files as on 3.22.0.
Not run on hardware: [docs/data.md](docs/data.md) §9 lists the rig checks
that remain.


- Opt-in [item spacing](docs/item-scheduling.md) for sequence and constant-stimuli
  schedules, with realized gaps on served attempts and a balanced partner helper.
  Planning uses a bounded search and distinguishes proven infeasibility from
  exhausting the search budget. A randomized sampler avoids fixed item rounds
  by default and records when it falls back to rounds near the count bound.
- **Which item each recorded pulse was.** `alhazen verify-recording
  --presentations` (and `alhazen.analysis.verify_recording.recover_presentations`)
  assigns every recorded onset and offset edge to a row of the session's
  `<base>_presentations.csv` and writes `<base>_presentation_samples.csv`:
  the NI and imec sample and time of each presentation. Trials are anchored
  by the trial marker. A trial with a missing, extra or merged pulse, a count
  mismatch, an interval or duration that disagrees with the session clock
  beyond the stated tolerance, or a code word that disagrees with the table
  is reported and emits no row. `--photodiode-channel` adds the photodiode
  onset and its difference from the event edge.
  See [docs/spikeglx-verification.md](docs/spikeglx-verification.md).
- **A strobed code word** on spare digital lines (`sync.code_word`, worker
  output only): the `code` of `STIM_ON` on named lines, low bit first, with
  an optional strobe, in the same write as the event's pulse, with a minimum
  width and a hold-off, refusing a code that does not fit. `verify-recording`
  decodes it against the presentation table. The DATAPixx visual trigger is
  unchanged. See [docs/nidaq-event-lines.md](docs/nidaq-event-lines.md).
- **A session's recording site**: receptive-field centre and size, area,
  note and source. Given at launch (`--site-rf-center`, `--site-rf-size`,
  `--site-area`, `--site-note`, `--site-rfmap`, `--site-last`; the Run
  page's Recording site fields), read by a task as `setup.site`, required by
  a task with `requires_site = True`, placed with
  `alhazen.task.site.place_site`. The subject's last site is shown and
  applied only on confirmation. Saved in `session.json`, the config
  snapshot and the launch record, shown in History, included in exports.
  See [docs/recording-site.md](docs/recording-site.md).

### Fixed

- **The line worker no longer loses a pulse when it reaches a fall late.**
  With `sync.output: worker`, a pulse waiting for its line was judged free
  from the time the line's fall was *due*. A worker held up for longer than
  the pulse's width plus its low time (a slow write, a busy machine) then
  wrote the fall and the next rise as one word that changed nothing: the
  second pulse never appeared, and its record said it had. A waiting pulse
  now always follows the write that lowers its line, by the full low time.

None of the three has run on a rig; each docs page lists the checks that
remain. A session that uses none of them writes the same files as 3.22.0.


## 3.22.0 - 2026-12-15

### Added

- **Analog event pulses** (`devices.analog_events`, opt-in, off by default):
  short voltage pulses on one NI-DAQ analog-output channel at named task
  events, as backup trial markers for a recording system. Each pulse is one
  hardware-timed buffer (a 0 V sample, the pulse, five 0 V samples) played
  by a worker; the channel is written to 0 V at start, after a stopped or
  failed pulse, on abort and at close. An analog reward on the same device
  shares the device's one analog-output timing engine, so the two are
  serialized through one gate that the markers give back only once their
  tasks are closed: a reward waits `reward_wait_ms` for a queued or playing
  pulse, then has it stopped, and starts after it. A reward is never
  started against a marker call still in the driver: if the markers have
  not let go 250 ms after being told to stop, or a marker task cannot be
  closed (a failed close is never retried: `nidaqmx`'s second close only
  warns), the reward is refused unstarted (`AnalogOutputFaultError`), so is
  every later one, and nothing more is written on the device, 0 V
  included: both lines are logged as not verified. A pulse asked for before
  a reward that did not wait for it is not played after it. Any other failed pulse is logged and recorded, never
  raised. A task that must not play them on a rig that has them on sets
  `analog_event_pulses = False`. Every pulse asked for is an
  `ANALOG_EVENT_OUTPUT` row (new reserved event) with its requested,
  write-start and completion times. `simulated` backend included. **Not run
  on hardware**; the bench checklist is in
  [docs/analog-events.md](docs/analog-events.md). (#342)

## 3.21.1 - 2026-12-15

### Fixed

- **An EyeLink calibration now pays `reward.on_calibration_target`.** The
  EyeLink backend did not offer `set_calibration_target_hook`, so a monkey
  session with the policy on recorded no calibration `REWARD` on an accepted
  fit. PyLink reports no per-target acceptance, so the target is inferred
  taken, once in a walk, when the Host PC shows a position it had not shown
  (the target before it) and, for the last, when it gives a good result for
  the whole calibration (code 0, or `NO_REPLY` and a new text
  `calibration_result: 0`; or, with no new result to read, as on a CL 4.594
  calibrated again, the fit alhazen accepted and the tracker left, with no
  failure code or text). An erase, a cleared display, SPACE, a repeated
  position, a discarded or abandoned walk and a mode exit pay nothing. A
  failed reward ends the calibration and stops the session, as on a
  TRACKPixx3. Limits are in
  [docs/eye-tracker.md](docs/eye-tracker.md#validation-and-drift-correction). (#341)

## 3.21.0 - 2026-12-15

### Changed

- The dashboard opens on **Overview**, a page with every registered
  experiment as a tile, instead of on a pre-selected experiment. While a
  session is running it opens on that experiment. Opening an experiment
  (a tile, the sidebar, Back or Forward) now happens in place: the
  sidebar, bars and logo stay, only the experiment's content loads, and a
  ring turns around the Alhazen mark until it is ready. The hash route
  carries the experiment, so reload, Back and Forward return to it, and
  the mark goes back to Overview. A quick A, B, C lands on C. Overview
  reads `GET /api/manage/overview`. (#340)

### Fixed

- **A DATAPixx3 with no VIEWPixx attached failed `check-rig` at the reward gate
  and at DATAPixx3 sync lines** (`DPX_ERR_USB_SYSDEVSEL_INDEX (Illegal system
  device index)`). The backlight pulse (DOUT 15 gates a VIEWPixx's LCD
  backlight) was read on every rig; with no VIEWPixx in the system libdpx
  answers that read with the fault and 0, and the gate took it for a device
  fault. It is now read only when `DPxDetectDevice("VIEWPIXX")` finds one
  (`devices/vpixx.py` `backlight_pulse`, shared by the gate and the sync
  lines). Without one the gate's state records `backlight_pulse: null` with
  `backlight_pulse_basis` "not applicable: ...", not `false`. When it is read,
  its fault is read and cleared at the read and named. Every other read's
  fault fails the gate and the sync lines as before, and the DOUT 15 refusals
  apply as before whenever the pulse is on. The gate and the sync lines now
  also need `DPxDetectDevice` in pypixxlib. (#338)
- **`check-rig` tested a monocular EyeLink rig against whatever eye the Host
  PC was last set to** and failed with "EyeLink is recording the right eye",
  because it never ran the session's `configure()`. It now sends
  `binocular_enabled = NO` and `active_eye` through
  `EyeLinkTracker.apply_eye_mode()` before the dropout test and reports the
  commands it sent and what `eyeAvailable()` then said; a refused command or
  the wrong eye is a FAIL. Binocular rigs send nothing; TRACKPixx3 is
  unchanged. (#339)
- **Switching the eye tracker in the dashboard's rig form kept the other
  backend's fields**, so a TRACKPixx3 config switched to EyeLink kept
  `species`, `led_intensity`, `camera_image` and the rest, and the save was
  refused. The form now removes the fields the new backend ignores (the
  schema's `x-backend-ignores`), falls back from a calibration grid the new
  tracker does not offer, keeps an existing `host_ip`, and says what it
  removed. On EyeLink the Eye field shows only with *Track one eye only*;
  turning that off removes `eye`, turning it on sets Left. (#337)


## 3.20.0 - 2026-12-15

### Added

- Optional rig features: NI-DAQ event lines and digital reward output,
  recording verification for SpikeGLX, and non-blocking UDP feedback.
  These are software-tested facilities, not a qualification of any particular
  rig, wiring, pump or recording chain.
- New experiment with AI checks a completed simulated session. For a finite
  task with fixed conditions the plan states, before any file is written,
  what one whole session must record: completed trials per condition and,
  when the request fixes the simulated observer's answers, the response.
  The platform runs that session in its sandbox, reads the trial records the
  run wrote and compares them; a session stopped at its time limit is
  never a pass, and a process that exits 0 with the wrong records fails. A
  mismatch goes back to the model with the expected-versus-recorded table
  (it may read the session's trials, log or events first), each revision is
  followed by a fresh run, and after two unsuccessful repairs the draft
  stops with the mismatch and nothing is saved; the refusal carries that
  last comparison as `error.session`. The New experiment with AI dialog
  shows the table (condition, expected trials, completed, responses, pass
  or fail) on the result, and the unresolved mismatch on a refusal. The
  result's `checks.session` holds the table, or says the check was unsupported (no
  fixed conditions stated) or unavailable (no sandbox). The session has what is left
  of the check's total time (330 s), not the crash check's 90 s. One still
  stopped at that limit while it was running trials (the last one ended no
  more than 5 s, or three typical trials, before the stop), with every
  recorded trial as expected and too many trials to fit, is reported
  as `too_long` (seconds per trial, projected length, limit): no repair is
  asked for, the draft is saved as with an unavailable check, and it is not
  called a pass. A timeout with a wrong response, an unexpected condition
  or an attempt that was not completed remains a mismatch, and so does a
  session that stalled after correct trials ("no trial finished in the
  last N s before the time limit") or whose trial times cannot be read or trusted (the check runs its
  sessions with `TZ=UTC` and reads the log's times as UTC). It checks execution
  and recording, not what was drawn. The crash check, forks and ordinary
  simulations are unchanged. "Completed session" in
  docs/experiment-platform/accounts-and-ai.md.



- Device status: the Rig section of Session setup and a *Devices* row in
  Live session and the standalone monitor draw the devices the session
  uses (display, eye tracker, reward, event line, recording, probe) in a
  fixed order, each with a short state in words and shape; focus, hover or
  a tap opens its name, reading, evidence and next action in place. Reward
  and event line on one box are one drawing with both roles. States are
  live, not verified, simulated, fault, unused, ended and stale, from
  what the session already holds (`devices/device_status.py`): a stand-in
  is never shown connected, a reward or event pulse is never shown as
  seen, and the recorder's answer says nothing of the probe. No device is
  opened, probed, polled or written for it
  ([docs/live_monitor.md](docs/live_monitor.md#devices)).
- Calibration and validation in the live monitor are drawn as a map of
  the targets the tracker used: large numbered targets at their positions,
  active, pending and collected while it runs; in review each target
  collected, missing or rejected, with its measured offset, mean and worst
  against the rig's limits, a selectable target, *Find worst* and a
  fixed-scale loupe giving the offset's size and direction. Both eyes of
  a binocular result stay apart. A result without positions or offsets
  keeps its text and table. Targets, timing, thresholds and the tracker's
  own procedure are unchanged.
- Results: **Compare with another session** sets two sessions' saved
  panels side by side on one scale, with *Swap*, a linked condition and
  A, B and signed B minus A in the panel's unit. Conditions pair by key,
  panels by meaning and unit; what is missing, partial, of another task or
  unit, or empty is said and not drawn. It reads the two saved monitor
  pages (`GET /api/data/compare`) and writes nothing
  ([docs/workspace.md](docs/workspace.md#compare-two-sessions)).

- Shared camera setup for EyeLink 1000 CL and TRACKPixx3. The EyeLink
  panel shows available actions, the thresholds reported by the Host,
  a single stream status and expandable results. The camera opens first by
  default. Resume starts targets. Validate starts a separate validation
  using the selected advance mode. Set `calibration_opens_camera: false`
  or `validation_on_command: false` to restore either previous behavior.
- `/api/tracker` accepts named camera actions beside the numeric settings.
  The session rechecks the phase, setup generation and eye before acting,
  runs a request id once, and reports confirmed, sent but not verified, not
  sent or timed out. A tracking change makes the fit stale: a running walk
  stops, Resume is refused and a fresh calibration is required. Display
  changes do not. Requests are recorded in `TRACKER_SETTING` events and the
  calibration record.
- TRACKPixx3: per-eye search limits read and drawn, with their enable state
  shown only when the device reports it; tracking mode and species
  readouts. CR-only tracking stays disabled and the species is never
  written.
- EyeLink: the Host PC's documented camera-setup keys as named actions and
  a click on the image, handed over at pylink's existing key and mouse
  polls while the calibration has its camera section open and the Host PC
  reports its setup screen. During target collection,
  *Show camera* sets the current walk aside and opens the
  image, and the camera buttons among the procedure controls are gone. An
  action clicked while targets are shown, a fit is accepted, in a
  validation or after the calibration is refused, and a key still waiting
  when the section closes is dropped. No procedure key is sent. The camera
  image reaches the page in the Host PC's colours (`CameraFrame.rgb`,
  `X-Frame-Format: rgb8`); the 8-bit grey path is unchanged.
- `eyetracker.camera_bench_actions` (default false): lets a rig press the
  camera actions not yet verified on hardware, which then always report
  sent, not verified. The EyeLink image, next view and threshold keys the
  calibration already sent need no flag. Bench-only actions still require hardware verification.


### Changed

- The standalone live monitor (the session's own server, a new tab, the
  expanded view and the saved page) is set in the workspace's Rams +
  Signal theme, with Albert Sans and JetBrains Mono packaged and served
  by the monitor itself. It takes the dashboard's light or dark theme
  when framed or opened from it (`?theme=`), else its own choice, else
  the system's. Plots, the trial picture's colours, commands and saved
  pages are otherwise as before.

### Fixed


- The reference the drafting model reads indexed a condition as
  `setup.condition["side"]`, which raises `TypeError`; it now reads
  `setup.condition.params["side"]`.

- Live monitor: the page keeps still. The Trial view's picture is sized
  from the window alone, so it no longer changes size at each Resume, and
  the procedure guide, the buttons, the session's answers and the strips
  under the picture each have room of a fixed height and scroll inside it.
  The preview reserves room for the controls on desktop. The compact
  4:3 camera frame supports **Expand**; the camera controls have the rest of the width in 15 px type. Back,
  Reuse calibration and Accept calibration have their own row of buttons
  ([docs/live_monitor.md](docs/live_monitor.md#a-page-that-keeps-still)).

- **Calibrate on an EyeLink runs alhazen's calibration, in one click, with
  the EyeLink as its backend.** See the rig checks in
  [docs/eye-tracker.md](docs/eye-tracker.md#eyelink-hardware-checks).
    - A Resume the tracker did not act on (no steady eye in its image) was
      acknowledged as accepting the target, and one clicked before a target
      was up was acknowledged and dropped. Resume now says SPACE was sent,
      a target still up 1.5 s later is shown as not taken, a Resume with no
      target up waits for the target, and every step is logged with what
      was asked, what was sent and where the tracker was. Resumes clicked
      before a target came up no longer each take a target in turn: the
      first target takes one of them, a later target none, and the rest are
      answered as dropped, with the reason on the page.
    - Calibrate left the subject's screen blank until SPACE was pressed in
      the subject's window, then waited for keys at the tracker's own
      computer. Now alhazen enters the tracker's calibration itself, draws
      each target, and after the last one accepts the fit and leaves; its
      own validation waits for **Validate** by default and checks
      whether trials can start. Nothing is typed at the tracker's computer.
    - The controls are the ones every tracker has: Resume (SPACE) takes a
      target, Back (BACKSPACE) goes back one, Pause (P or ESC) abandons, on
      the live monitor and at the keyboard. `calibration_advance: auto`
      uses the tracker's automatic acceptance, paced by
      `calibration_auto_settle_ms` + `calibration_auto_fixation_ms`.
    - The steps are sequenced through pylink's custom display
      (`get_input_key()` returning `KeyInput`); no operating-system key is
      injected, and keys pressed during the calibration no longer reach the
      tracker as themselves.
    - A calibration is what alhazen saw: every target taken, the fit
      accepted, the calibration left. The tracker's result code and text
      are recorded beside it (`host_calibration`), read apart. A tracker
      that gives no code (`NO_REPLY`; "NO Reply is disabled for function
      eyelink_cal_result") is calibrated and then validated, not left
      "unknown". A failure code, or a new text `calibration_result: <n>`
      with n not 0, is a failed calibration; a text is never read as
      success.
    - Abandoned, refused by the tracker, left early and link lost are each
      reported in those words and are never followed by a validation.
    - The eye image and the pupil and CR thresholds are optional, and are
      worked from the **Camera setup** panel (*Show camera*), not from the
      calibration's buttons.
    - The request before trial 1 named V where Validate was off. After a
      validation there fails, V and the Validate button now run it again
      (on every tracker); a validation that then passes makes A a plain
      start.
    - A recording aborted at the tracker no longer holds the session in the
      tracker's "Trial Aborted" menu: the mode is read first and
      `isRecording()` is not called in a menu. The validation ends as a
      fault, queued commands are discarded, and the menu is answered at the
      tracker. A command unanswered for four seconds says so on the page.
- **An EyeLink session no longer fails on its first trial drawing the Host
  PC's overlay.** The trial's cross and gaze-window boxes were sent to the
  Host PC after its recording had started, as `draw_cross x y` and
  `draw_box x1 y1 x2 y2` with no color. The Host PC's commands end with a
  color (0 to 15) and are taken while it is offline: it answered
  "Unexpected EOL", pylink raised `RuntimeError`, and the session ended
  FAILED at trial 1 with no row. The overlay is now drawn first, offline,
  with its color (`HOST_OVERLAY_COLOR`, 15), and the recording starts on
  it. A drawing command the Host PC cannot parse, with the link still up,
  is logged and kept (`command_failures`) and the trial runs; a link that
  fails, or a recording that does not start, still ends the session. No
  gaze coordinate changed. Not run against an EyeLink: the tests hold this
  against a simulated Host PC only. SR Research's Programmer's Guide gives
  `draw_box <x1> <y1> <x2> <y2> <color>` and says the tracker "must first
  be placed in Offline mode before drawing"; for `draw_cross` its synopsis
  reads `draw_cross <x> <y>` while its argument list names `<color>: 0 to
  15`, so the color sent after a cross is the reading the rig's
  "Unexpected EOL" supports, not one the guide states outright. A Host PC
  that refuses it draws no cross and the trial runs.
- **`read_asc` no longer reads a calibration's coefficient lines as
  samples.** After its `!CAL` messages an EyeLink writes the calibration's
  coefficients as bare lines of numbers between recording blocks. Each was
  read as a sample, adding rows and giving a block an end time that was a
  coefficient. Sample lines are now read only between a block's `START`
  and `END` (in a file that has `START` lines), and a line that opens with
  an exponent form is never a sample time. Fractional (`-ftime`) sample
  times are read as before.
- **The live monitor marks the trial a session failed in.** Its Trial view
  kept showing "Trial 1" as if it were running. It now reads "Trial 1
  failed", with how many trials were completed and the session's error.

- Experiment platform: a refresh that changes only the documentation of a
  version is now always the latest version of its bundle. Its place in the
  listing's history came from the wall clock alone, so a refresh in the same
  millisecond as the one before, or after the clock was set back, could
  leave a bundle id answering with the earlier documentation.

## 3.19.1 - 2026-12-10

- An EyeLink trial starts with PyLink 2.2.596. On an EyeLink CL (Host
  software 4.594) with PyLink 2.2.596.0 from the EyeLink Developer's Kit,
  `alhazen check-rig` connected, opened the EDF and stopped in
  `start_trial()` with `AttributeError: module 'pylink' has no attribute
  'RIGHT_EYE'`: that PyLink has no `LEFT_EYE`, `RIGHT_EYE` or `BINOCULAR`.
  The eye `eyeAvailable()` reports is now compared with pylink's names where
  it has them and with the values of SR Research's `eyelink.h` (0, 1, 2)
  where it does not, as that PyLink's own `eyeAvailable()` docstring gives
  them; a monocular right-eye recording on that tracker returned 1. -1 (no
  eye data) is refused as before. The eye named in a calibration result
  goes through the same lookup.
- The calibration screen's named keys (F1 to F10, Page Up and Down, the
  arrows, Enter) fall back to the codes of SR Research's `core_expt.h` for
  a pylink that does not name one, instead of raising `AttributeError`. Not
  seen on hardware.

## 3.19.0 - 2026-12-06

### Added

- A TRACKPixx3 calibration says what the tracker measured. On a tabletop TRACKPixx3 rig, calibrations the device kept
  and alhazen reported as calibrated had targets for which the device
  returned no raw vector for the eye the session reads, and failed their
  validation. "What a TRACKPixx3 calibration measured" in
  docs/eye-tracker.md.
  - `CalibrationResult` has `required_eyes` (a `CalibrationEye` per eye the
    walk required, under the shown name: `n_measured`, `unmeasured_targets`,
    `worst_error_deg`, `worst_target`, `mean_error_deg`,
    `reflection_at_accept`), `targets_verified`, `max_fit_error_deg`,
    `device_state` and `measurement_record()`. The `CALIBRATION` event and
    the calibration ledger entry carry the same four fields for a
    TRACKPixx3 walk; `tests/fixtures/contracts.json` pins them.
  - `devices.eyetracker.calibration_max_fit_error_deg` (TRACKPixx3 only,
    unset by default): a required eye whose worst fitted error is over it
    fails the calibration, with the target named. VPixx's guideline: under
    1° good, under 0.5° great, under 0.2° excellent.
  - The corneal reflection is read beside the pupil
    (`TPxGetCRCoordinatesInPixels`). The eye line and the live monitor tell
    tracked (pupil and reflection) from pupil but no corneal reflection from
    no eye; the Camera panel marks each reflection, and `CameraEye` has
    `reflection_x` and `reflection_y`, `CameraFrame` `reflections_read`.
    `devices.eyetracker.calibration_requires_reflection` (TRACKPixx3 only,
    default false) refuses a target whose required eye has none. The array
    order and the value of a lost reflection are assumed, not measured:
    `scripts/trackpixx_reflection_check.py --guided` checks both on a rig.
  - A walk clears the device's pupil-size calibration with its calibration
    (`TPxPpSizeCalibrationClear`). `configure()` warns when the device holds
    one from before the session, and `reported_settings()` has
    `pupil_size_calibrated`.
  - Search limits are kept, logged at `configure()` and at the start of each
    walk, shown on the Camera panel and recorded with each calibration.
    `devices.eyetracker.clear_search_limits` (TRACKPixx3 only, default
    false) clears them at the start of a walk.
  - A TRACKPixx3 rig with no `species` says so: a WARNING before trial 1,
    `eyetracker species` in `alhazen check-rig`, a note on the Camera panel,
    a notice in the dashboard. The Run page's species choice goes into the
    session's rig file.
  - The Camera panel suggests an expected iris size from the lens and
    distance the device reports (pypixxlib's formulas, a 12 mm iris), with a
    button that applies it, a number field, and steps of 2 and 10 px. The
    circle fits the outer edge of the iris, not the pupil.
  - Migration: a walk that used to finish as calibrated can now finish as
    failed. A target at which the device returns no measurement for the eye
    the session reads is refused: with manual advance press SPACE again once
    the corneal reflection is back in the Camera panel; with automatic
    advance the walk ends as failed after 3 samples of one target. When a
    calibration fails, check the reflection (illuminator level, position,
    focus, glasses, the iris circle on the outer edge of the iris) and
    calibrate again. A failed calibration is not offered for reuse, so the
    request before trial 1 asks for a new one. A rig file with none of the
    new fields otherwise calibrates and reads as before; each walk now also
    clears the device's pupil-size calibration, so a rig that relied on one
    made in VPixx's tools has to make it again after calibrating.
- On a TRACKPixx3 rig, left and right mean the subject's own eyes, through
  one mapping that the rig file states and every run records (scientific
  review B2-01). VPixx's left and right are the sides of the camera image;
  on a rig whose camera faces the subject, VPixx's left is the subject's
  right eye (the rig measurement of 3 December 2026, a tabletop TRACKPixx3
  rig). "Which eye is which on a TRACKPixx3" in docs/eye-tracker.md.
  - `devices.eyetracker.camera_left_is: subject_right | subject_left`
    (TRACKPixx3 only, unset by default): which of the subject's eyes is on
    the left of the camera image. Set, `eye` names the subject's eye, also
    with `monocular: true`, and the backend converts it to the camera eye
    for the gaze pair read, the raw vector and pupil checked, the
    `eyeToVerify` mask, the marks and the calibration fits. One pair of
    functions converts (`devices/eyetracker/eye_naming.py`).
  - With the field set, the eye line of the calibration guide, the camera
    circles' L and R, messages about an eye, the calibration targets, plot,
    `CALIBRATION` event, ledger and Measure rig report name the subject's
    eyes. Unset, they stay the camera's and say so ("camera's left"); the
    event, the ledger and the report carry `eye_naming` and `camera_eye`
    either way.
  - Every trial writes `SUBJECT_EYES file:Left=right file:Right=left` (or
    `file:Left=left file:Right=right`, or `unknown`) after `EYE_USED`.
    `session.json` (`eyetracker.configured`) has `camera_left_is`,
    `camera_eye`, `subject_eye` and `eye_naming`.
  - An unset field is said, and refuses nothing: a WARNING before trial 1,
    a line in `alhazen check-rig` (`eyetracker eyes`), a note on the live
    monitor's Camera panel, a notice beside the rig's eye tracker in the
    dashboard. The rig editor has the field ("Left of the camera image").
  - `read_run_binocular` names `left_*` and `right_*` by the subject's eyes
    when the run's `SUBJECT_EYES` marks say which is which, and takes
    `camera_left_is=` (keyword only) for a run that does not.
    `BinocularRecording` has `eye_naming`, `naming_source`, `camera_left_is`,
    `file_sides` and `file_side(eye)`; `GazeRecording` has `subject_eye`.
  - `scripts/trackpixx_eye_order.py --guided` runs the cover test and prints
    the line for the rig file.
  - A calibration is offered for reuse only when the camera eye matches as
    well as `eye`.
  - Migration: a rig file without `camera_left_is` reads the same camera
    channel, accepts the same targets and sends the device the same
    `eyeToVerify` as before; what changes for it is the warnings and the
    wording ("camera's left" where a text said "left"). Setting the field
    changes which camera channel `eye: left` or `eye: right` reads on a rig
    whose camera faces the subject (`subject_right`): run the cover test,
    set the field, and set `eye` to the subject's eye that is wanted; a
    calibration kept before is then not offered for reuse. A run recorded
    before this change, or on a rig without the field, does not say whose
    eyes its columns are: a binocular analysis that takes vergence as left
    minus right passes `read_run_binocular(..., camera_left_is=...)`, and
    without it gets the file's names and a WARNING that the sign is not
    known. On disk: `EYE_USED <eye> file:<columns>` is unchanged in form
    (its `file:` word is the columns read, which with the field set need
    not carry the name of `<eye>`); `SUBJECT_EYES` is a new mark on every
    trial; `CALIBRATED_EYE <eye>` is now `CALIBRATED_EYE <eye>
    file:<Left|Right>`, and the two-word form of earlier runs is still read,
    as naming the file's side. `session.json`, the `CALIBRATION` event and
    the calibration ledger gain keys and lose none; no schema version
    changes. Code that calls `parse_calibrated_eye` gets the side of the
    file, as before.
- Records and data sharing (scientific review E-10, E-11, E-12).
  - The rig's command keys and a pause a fault opened are recorded as
    `OPERATOR_COMMAND` events, as the live monitor's buttons are: `source:
    keyboard` or `fault`, `request_id` `keyboard-<n>` or `fault-<n>`, the
    result and a note, and `timing: software_record` (the time is the
    session's record, not a key press). "The rig's keys and a fault's pause
    leave the same trail" in docs/live_monitor.md. A session behaves as
    before; it writes more events.
  - `alhazen export --data-root DATA --out OUT` writes a pseudonymized copy
    of a data root: export ids for subject ids (with a private key file),
    age ranges for ages, no initials, experimenter, paths or dates, and a
    check that refuses the export when a known identifier is still in it.
    Not every identifier can be found: the copy is to be read before it is
    shared. The export folder and the key are owner-only, and the export
    checks that; where it cannot (Windows) it refuses unless
    `--accept-unverified-permissions`. The export is written in a folder of
    its own and deletes or overwrites nothing that was there; a key path
    holding anything but a private key with `P001`-style ids is refused;
    exports sharing a key take turns.
    `--layout bids` adds a minimal BIDS dataset (trials and events as
    `beh/` TSV with sidecars). NWB is not written. "Sharing data" in
    docs/data.md. Nothing is exported unless the command is run.
- Every reward delivery has a `request_id`, carried on all its events and listed on the trial row (`reward_request_ids`), and a `timing` block on the session clock: `requested`, `queued`, `dispatched`, `returned`, and `hardware_start` / `hardware_end` for the output command and its confirmation, as intervals between software clock reads with their source, or unknown (`null`) where the dispenser reports none.
- `SpikeData.label_source`: whether Kilosort `cluster_group` labels are a curator's or Kilosort's automatic ones, as far as the files say.
- Juice per pulse accepts a gap of 0 ms, to measure a continuous train.
- `devices.spikes.delay_reference` (`sorted_stream`; `source: spikeglx`, `host`, `port`, `stream`, `poll_ms`): measures a live sorter's delay against SpikeGLX's own sample count on the session clock. Reported on every `SpikeBatch` (`delay`), in `describe()`, by `check-rig` and in `session.json` (`spikes.sorter_delay`), with its uncertainty and provenance; unknown, with the reason, whenever it cannot be measured.
- `SpikeBatch.gaps`, `gaps_known` and `gaps_unknown_reason`, and `gaps_between(start, end)` on the live sources: dropped or renumbered sorter messages and SpikeGLX ring-buffer losses are handed to the consumer with their sample and session-time extent, on empty batches too, and totalled in `session.json` (`spikes`). A stream without `seq` reports gaps as unknown, not as none.
- The sorted-stream contract accepts an optional `stream` key on `units`; `alhazen sim-sorter` sends it.
- **Recording verification for SpikeGLX** (`devices.recording.verify: off | record | require`, default `off`; with `host`, `port`, `expected_run`, `poll_s`). The session asks SpikeGLX's command server (`isRunning`, `isSaving`, `getRunName`, `getLastGT`, `getDataDir`) whether it is acquiring and saving, and to which run, gate, trigger and directory. The status is `saving`, `acquiring_not_saving`, `not_acquiring` or `unavailable`; it is verified only when every query gave a usable answer and the recorder is saving a file of the run the rig declares (`expected_run`, and `run_glob` for the run folder). A failed, unsupported or malformed reply, or a recorder that changes while it is asked, is `unavailable`. `record` writes the status and refuses nothing; `require` refuses to start a session that is not verified. Nothing changes for rigs that do not set `devices.recording.verify`.
- `recording_pointer.yaml` gains `verification`: the status taken at the start of that run, with the run name, gate, trigger, file base (`<run>_g<N>_t<M>`), the subject/session/run it was asked for, and `files_on_share`, the SpikeGLX data binaries and metadata files this machine saw for that trigger under `data_dir` (never used to decide `verified`).
- A `RECORDING_STATUS` session event when the recorder's status changes between trials (stopped saving, another run, gate or directory, unavailable), read from a background monitor so the trial loop does not wait. The session carries on.
- `session.json` gains `recording`: the status at the start and the end, the number of between-trial reads, how many found the recording unverified, and the number of changes.
- `check-rig` reports the recorder's status in its recording evidence when `verify` is set, marked as a rig-level answer bound to no session; under `require` an unverified recorder fails the check.
- `alhazen report --probes`, `--catgt DIR`, `--catgt-edges STREAM=FILE`, `--tprime STREAM=IN,OUT`, `--tprime-tostream FILE`: each probe or OneBox stream is mapped to the NI stream by the run's shared sync wave (from the binaries, CatGT's edge files, or TPrime's conversion) and saved as `alignment_spikeglx_<stream>.yaml` with its paired edges. Each map records which recording's clock it refers to and whether that was verified against the raw NI binary; an unverified map is kept standalone and is not chained with the session fit. Every map states that a shift by whole sync periods cannot be detected.
- `alhazen report --max-residual-ms`, `--max-residual-peak-ms`, `--max-drift-ppm`: acceptance limits for the session fit and each probe map. Without them nothing more is refused; the artifact records `limits: null` and a warning for a fit past 1 ms rms or 500 ppm.
- `devices.sync.recorded_bits` and `alhazen report --sync-bit EVENT=BIT`: which bit of the recording's digital word an event's sync output is wired to. DATAPixx lines (`DATAPIXX3/dout<N>`) and `visual_trigger.event_bits` are now read for alignment.
- The report gives photodiode minus TTL per armed event, measured in the NI stream alone (signed, bounded, one to one).
- OneBox (`obx`) metas are read (`obSampRate`, `snsXaDwSy`).
- Visual events on the neural clock (scientific review 5.1: C-01, A-10,
  B2-02, C-17, A-11, A-22). All optional; a rig that sets none of it runs as
  before. Not yet run on a DATAPixx3 or with a photodiode.
  - `devices.sync.visual_trigger` (DATAPixx3 or simulated): one word per
    flip, the flip's events on `event_bits` and the trial index on
    `trial_bits`, written with `DPxWriteRegCacheAfterVideoSync` before the
    flip. A reserved `VISUAL_TRIGGER` event records the word; its time is
    the session clock after the flip, not the hardware onset. A mark
    that goes missing mid-session is a `VISUAL_TRIGGER_MISSING` event, a
    warning and a count in `session.json` (`visual_trigger.missing`), never
    a stopped session
    ("A word latched on the video sync" in docs/rigs.md).
  - `eyetracker.message_delivery`: `inline` (default), `after_frame`, or
    `thread`; the offset from the flip is kept in each (docs/eye-tracker.md).
  - `alhazen measure --measure monitor.photon`: flashes the patch with the
    rig's trigger, and from a SpikeGLX NI recording reports diode minus TTL,
    signed, with edges paired one to one (docs/measure-rig.md).
  - `analysis.photodiode.pair_edges` and `photon_timing_from_recording`.
- Training criteria can require balance before a promotion: a `balance` block names trial-record fields (the side, condition factors) whose values must be evenly presented (`max_imbalance`, `min_per_level`), optionally each performed above `min_success_rate`, and optionally bounds response bias (`response_key`, `response_of`, `response_labels`, `max_response_bias`). Completed trials with a missing value fail the check unless `min_coverage` or `min_response_coverage` allows a stated share. A failed check delays promotion and never demotes. Ladder recommendations report it, with its counts.
- Correction trials, off by default: `paradigm.correction_trials: {max_repeats: 3}` repeats a missed trial immediately. They are outside the scheduler's plan, are marked `correction_trial` and `correction_repeat` on their rows, are left out of training criteria, and are dropped when the training stage changes.
- `alhazen.testing.observer.ReferenceObserver` and `run_observer`: a seeded simulated observer with a known Weibull psychometric function, for testing adaptive procedures without a subject.
- `paradigm.retry: random_later` with `retry_min_distance` (2): a trial that
  did not complete comes back at a random later position, not at the end of
  the queue. Sequence, constant stimuli and adjustment. The default, `end`,
  is unchanged.
- `paradigm.balance_over_time`: each repeat of the conditions is shuffled on
  its own, so every condition is served once before any comes again.
- `paradigm.balance_other_factors`: under a staircase or QUEST+, the task's
  other condition factors are served beside the adaptive value, each
  combination once per shuffled pass within each interleaved level.
- `paradigm.adjustment` (`start_parameter`, `start_min`, `start_max`): the
  method of adjustment starts each trial at a uniform random value, written
  on the trial's row as that condition parameter.
- Trial rows have `plan_trial`, the planned trial's number in the
  scheduler's plan (kept by its retries), and `plan_attempt`: 1 for its
  first presentation and one more for each retry. `attempt` keeps its
  meaning.
- Trial rows of a staircase have `staircase_trial`, `staircase_n_reversals`,
  `staircase_direction`, `staircase_successes` and `staircase_failures`;
  rows of QUEST+ have `quest_trial`, `quest_threshold_mean`,
  `quest_threshold_sd` and `quest_entropy`: the state before the trial
  (`core.trial.SCHEDULER_RECORD_COLUMNS`). A scheduler says what it writes
  with an optional `row_state()`, and which planned trial it served with an
  optional `plan_key()`.
- `reward.pay_recycled_once`: a planned trial is paid for a response at
  most once. After an attempt at it was paid (a trial recycled for dropped
  frames), its later attempts are not paid again and have `reward_withheld:
  paid_on_recycled_attempt` on the row; another planned trial of the same
  condition is paid as usual. Refused on a scheduler that defines no
  `plan_key()`. Off by default.
- Up-down staircases: `<base>_paradigm.csv` has `threshold`, the mean of the
  reversals after the first `discard_reversals` (new, 4 by default), without
  those at `min_value` or `max_value`, and of an even count;
  `n_reversals_used`, `n_reversals_discarded` and `n_reversals_at_bound` say
  what was averaged. `reversal_mean` and the other columns keep their names
  and meanings, and when a staircase stops is unchanged.
- Up-down staircases: `n_clamped_low` and `n_clamped_high` count the steps a
  bound cut short.
- Up-down staircases: `step_up` and `step_down` (weighted up-down); unset is
  `step`. The summary has both and `converges_on`
  (`staircase.convergence_point`).
- Up-down staircases: `starts` gives each interleaved staircase its own
  start.
- **Scenes can be rendered before they are shown** (scientific review 3.5).
  `SceneStimulus(..., frames="static")` renders a scene that does not move
  once per trial, and `frames="prepared"` with `duration_s` and
  `refresh_rate_hz` renders every frame of a fixed schedule when the
  stimulus is built, so no scene is rendered on the CPU while frames are
  shown. A static request for a scene that changes with time is refused
  (`scene_time_dependence` says where), prepared frames whose host arrays would pass a limit
  are refused (an estimate of those arrays, not of GPU or process memory), and `advance` chooses between following the measured scene
  time and showing the next frame at every draw. The default, `"live"`, is
  the per-frame render every scene had.
- **A scene's size and position in degrees**: `width_deg` or `height_deg`
  is the full centred extent (`Screen.size2px`) and `pos_deg` a point
  (`Screen.deg2px`), under either visual-angle model.
- **A seed per trial for a scene's randomness**: `trial_scene_seed` derives
  it from the session seed, the trial index, the attempt and a name, and
  `SceneStimulus(seed=...)` hands it to the scene as `params.seed`, refusing
  a scene that does not read it. `SceneStimulus.trial_record()` gives the
  trial's row the seed, how the frames were made, and the scene's scale,
  size and position.
- **A build-time frame budget for scenes**: `budget="warn"` or `"refuse"`
  times the scene's CPU render against half the frame period
  (`check_frame_budget`, `FrameBudget`). It times the CPU render only, on
  the machine that builds the session, and says so in every message; it
  does not establish that no frame will drop.
- **An opt-in high-bit-depth video mode on a VIEWPixx** (scientific review
  3.4). `display.high_bit_depth` in a rig config names `M16` (16-bit
  greyscale) or `C48` (16 bits per gun at half the horizontal resolution).
  The launch follows VPixx's documented PsychoPy route: a window opened with
  `useFBO=True, depthBits=16`, the display's video mode set and read back,
  and `pypixxlib.shaders.setUpShaderAndWindow` (or an adapter the rig
  names), on the identity gamma ramp. The mode found is written back when
  the window closes, and a step that fails stops the launch rather than
  fall back to the ordinary window. A rig with a gamma file is refused
  unless it says `gamma: identity`, and then the file is recorded as not
  applied. `session.json` `display.bit_depth` records the requested mode,
  the mode read back, the shader set-up that was called and what that does
  not establish, and the encoded bits; the precision of the light is
  recorded as unknown, and none of it is taken from the GL framebuffer.
  Without the option nothing changes. docs/rigs.md lists the photometer
  checks to make on the rig before collecting contrasts below 1%.
- **`Task.shown_contrasts`**: a task may declare the (contrast, mean) pairs
  it asks the display for. Each is checked when the session is built
  against the bits the display encodes (8 assumed, or a confirmed mode's),
  one that cannot be encoded as asked is warned about, and the results are
  written to `display.bit_depth.contrasts`. The check rounds the endpoints
  of a symmetric modulation about a fixed mean to codes; it is not a
  measurement. A task that declares nothing is not checked.
- `monitor.visual_angle: tangent` (default `linear`): the exact flat-screen model for placing stimuli and reading positions back, recorded in the config snapshot and in `session.json` `display.visual_angle`. Gaze errors under it are the true angle between the two lines of sight.
- `Screen.size2px` / `Screen.px2size`: a full centred width or diameter (`2 * d * tan(deg / 2)` under `tangent`, `deg * px_per_deg` under `linear`), used for the fixation point, calibration pictures and the ruler; `Screen.separation_deg` for the angle between two points.
- `alhazen.analysis.visual_angle`: converts a linear run's degrees to true visual angle (`linear_to_visual_angle`, `visual_angle_to_linear`, `eccentricity`, `separation`), reads which model a run used (`visual_angle_model`) and refuses to convert a tangent run again (`require_linear`).
- The display and the environment on record (scientific review 3.2: A-04,
  E-09, A-14, A-19; "The display on record" in docs/rigs.md). The VPixx
  reads and the GL depth are not yet checked on a rig.
  - Added: `session.json` `display`, before trial 1, also holds the measured
    refresh and its spread, fullscreen, the framebuffer, the GL renderer,
    bits per channel, whether a compositor is running, and the declared
    variable refresh. On a VPixx rig it holds the DATAPixx3 interface's video
    mode and scanning-backlight register; the panel's own video state is
    recorded as unknown, since the panel is not queried.
  - Added: rig options `display.refuse` (any of `windowed`, `compositor`,
    `variable_refresh`) and `display.variable_refresh`. The default refuses
    nothing: each state is recorded. A refused state that cannot be read
    stops the session.
  - Added: `session.json` `hardware` (VPixx part number, firmware revision,
    ID and serial) and `environment`, and a `packages.lock` in the run folder
    listing the installed distributions (an inventory, not proof of which
    versions were imported). New keys and a new file; no file or key is
    renamed.

- The TRACKPixx3 Camera panel shows the grey levels of the camera image
  beside the black threshold: per found eye the median inside the pupil and
  in the ring between the pupil and the iris circle, and the image mean, on
  the camera's 0 to 255 scale. "Grey levels of the camera image" in
  docs/eye-tracker.md.
  - `grey_levels()` in `devices/eyetracker/trackpixx_setup.py` computes them
    from the full-resolution frame already read, with no device call.
    `CameraFrame` has `grey` (a `CameraGrey`: `mean` and an `EyeGrey` per
    eye with `eye`, `pupil`, `iris`), `CameraEye` has `pupil_semi_px`, and
    `LiveMonitorController.publish_camera()` takes `grey=`; the camera
    stream carries them in the header `X-Frame-Grey`.
  - With the IR intensity under 8 on a rig whose species is not `nhp` the
    panel says "VPixx: leave the illuminator at 8 and set the brightness
    with the lens aperture ring." Nothing is changed for the operator.
  - VPixx does not state the scale of the pupil threshold; the panel says
    what the numbers are and that.
- A TRACKPixx3 calibration has a record for each calibrated eye, read by the
  session or not. "Both eyes after a calibration" in docs/eye-tracker.md.
  - `CalibrationEye` has `required`, `n_looks`, `pupil_fraction` and
    `reflection_fraction` (the share of the walk's eye looks in which the
    eye had a pupil, and a pupil with a reflection; counted in the walk
    loop, with no device read added). `CalibrationResult` has `other_eyes`
    (the calibrated eyes the session does not read), `calibrated_eyes` and
    `better_other_eye()`.
  - The Calibration panel shows the eyes side by side. When the eye the
    session does not read has a mean fitted error under half the read
    eye's, with at least as many targets measured, one line says so and
    names `eyetracker.eye` and `monocular: true`. It never changes `ok`.
  - Migration: each entry of `required_eyes` in a `CALIBRATION` event and a
    calibration ledger entry has four more keys (`required`, `n_looks`,
    `pupil_fraction`, `reflection_fraction`), and the record has
    `other_eyes`, a list of the same entries. No key is renamed or removed;
    a record written before this has neither, and reads as no other eye.
    `tests/fixtures/contracts.json` pins both.
- The calibration background is documented and pinned: the calibration, the
  validation and a task's trials are drawn on the one window, cleared to
  `WINDOW_BACKGROUND` (`display/psychopy_backend.py`, mid-grey). "The
  calibration background" in docs/eye-tracker.md.

### Changed

- A pulsating TRACKPixx3 calibration target is sampled at its minimum size,
  as VPixx's calibration does. Once a target is accepted and every check
  has passed, the standard target is drawn to the next minimum of its pulse
  (under one pulse period), held there, and the per-target device call is
  made then; it stays at that size until the walk moves on or the sample is
  refused. A still target and a picture are sampled as before, with no
  wait.
  - Migration: each entry of `targets_shown` in a `CALIBRATION` event that
    the device sampled has one more key, `sample_scale`: the size the
    target was drawn at for the sample, as a multiple of its still size. An
    entry of a target that was not sampled, a validation's entries and
    records written before this have no such key.
- The TRACKPixx3 eye line on the calibration guide and during the walk is
  read from a register cache it refreshes itself (`DPxUpdateRegCache`,
  under the device lock, at most once per screen refresh), so it follows
  the eyes with the camera stream off. `read_device_gaze()` takes
  `refresh=` (default true); the walk's raw vector reads use the eye
  look's refresh.
- The advice on the TRACKPixx3 illuminator follows VPixx's: leave IR
  intensity at 8 for people, set the brightness with the lens aperture ring
  (about 50 to 60 percent open), then focus; search limits against extra
  reflections. docs/eye-tracker.md and the commented `led_intensity`
  example in `rig-vpixx.yaml`.
- A TRACKPixx3's `reported_settings()` (the run's tracker settings record)
  has `distance_mm`, the value `TPxGetDistance` answers, and `distance_cm` is
  that over 10. `distance_cm` held the device's value unconverted.
  - Migration: in a tracker settings record written before this,
    `reported.distance_cm` of a TRACKPixx3 is in mm; read it as
    `distance_mm`.
- A run ended by an interrupt (the dashboard's Stop run, Ctrl+C) is
  `status: stopped` in `session.json`, the database and `session.log`, with
  `status_reason` saying who stopped it and where; it was `failed`. A crash,
  and a stopped run whose teardown did not finish, are still `failed`.
  The dashboard's live view treats a reported `stopped` as ended, as the
  live monitor's own page does.
- Reward volume calibration is keyed to pulse spacing: a `volume_ul` reward needs a measurement of its width at its `inter_pulse_ms`, a zero-gap (continuous) train is refused on a calibration measured with separated pulses and needs a measurement of that exact opening (same width and pulse count), an entry with no recorded spacing is accepted for separated pulses and marked `not_recorded`, and µL totals price deliveries the same way.
- A zero-width reward is never recorded as paid: `NO_REWARD` with `reason: zero_width` at the end of a trial, `REWARD_CANCELLED` with `cancelled_by: zero_width` for a manual or calibration-target reward.
- The manual reward key during a trial no longer holds the frame: it queues the reward, and its `REWARD` is written when the pump finishes. A failed manual reward is recorded as `REWARD_FAILED` and pauses after the trial.
- With no `subject_kind` declared and the eye tracker set to `species: human`, the reward line stays closed, as for a declared human session.
- Kilosort's `cluster_group` labels are described as Kilosort's automatic labels until curated, not as a human's judgement.
- `check-rig`'s sorted-stream `lag` is now the sorter's measured delay. Without a `delay_reference` it reads `lag unknown` and `lag_ms` is null; the number it used to report, the age of the last message, is kept as `message_age_ms`.
- A sorted-stream `seq` that is not a whole number is refused.
- The SpikeGLX digital word is located from the meta's layout (saved counts, acquired counts, `snsSaveChanSubset`), not taken to be the last channel. A recording that did not save the word, or whose layout fields are damaged or contradict each other, is refused; before, its last channel was read as sync lines.
- Display latency: a photodiode edge is matched to one event only (the earliest that can claim it). Before, two armed events on neighbouring flips could both be measured against one edge, the second reading short.
- `alignment_<system>.yaml` gains `limits`, `warnings`, `bit`, `bit_source`, `recording` and `recording_name`; `report.yaml` gains `photodiode_ttl`, and `bit_source` per sync line.
- Photodiode patch, on rigs that set `display.photodiode` (scientific review
  5.1; nothing changes on a rig without one). Analysis that pairs diode
  edges with events should know both:
  - Between trials. Old: the blank flip that ends a trial did not draw the
    patch, so the corner showed the background colour until the next
    trial's first frame. New: the patch is drawn black on that flip and
    stays black through the gap. On a background that is not black, the
    diode level between trials is now the patch's black, and the step from
    background to patch at each trial's first frame is gone.
  - Armed events that are not queued on a flip by a phase. Old: only events
    a phase queued with `emit_on_flip` flashed; `TRIAL_START` and `REWARD`
    never did, armed or not. New: a mid-trial `REWARD` flashes the flip it
    is stamped with, and `TRIAL_START` flashes the trial's first flip, with
    a `PHOTODIODE_FLASH` event (`events`, `marks`) saying which events that
    flash stands for. A rig that arms either gets those extra edges; a rig
    that arms neither gets no new edge and no new row.
  - Runs recorded before this have neither row and read as before:
    `analysis.photodiode.measure_from_recording` asks only for the armed
    events' times and never reads `PHOTODIODE_FLASH` or `VISUAL_TRIGGER`.
- The staircase example's `--auto` mode writes to the rehearsal data root (`<data root>-rehearsal`).
- A training-ladder stage whose `success` outcome has no reward entry in the
  params file, and which gives no `reward.success`, is refused. It used to
  be paid the file's first entry, whatever outcome that was for. Fix: give
  the stage `reward.success`.
- The staircase example's "easy" and "hard" staircases both started at 0.5;
  they now start at 0.9 and 0.1.
- QUEST+ (scientific review 4.1: D-01, D-02, D-18; "Schedulers" in
  docs/architecture.md). No QUEST+ session has been run yet.
  - Changed: the guess rate has no default. A `quest` block gives
    `n_alternatives` (the lower asymptote is 1/n) or `lower_asymptotes`;
    a block with neither is refused, and so is one where they disagree.
    The old default of 0.05 put the threshold of a two-alternative observer
    too low. A file that relied on it reads as before with
    `lower_asymptotes: [0.05]`; a file that states `lower_asymptotes` needs
    no change. `QuestPlus` and `QuestPlusEstimator` follow the same rule.
  - Changed: interleaved levels are drawn at random among the levels with
    trials left (they were served in a fixed cycle). `interleave_order:
    round_robin` keeps the cycle. `QuestPlus` built by hand with several
    levels now needs `rng=` or `interleave_order="round_robin"`. A block
    with one level draws nothing, so its seeded sessions are unchanged.
  - Added: `<base>_paradigm.csv` has the posterior SD beside each mean
    (`threshold_sd`, `slope_sd`, `lower_asymptote_sd`, `lapse_rate_sd`),
    `prior` (`uniform_over_grid`) and `n_alternatives`. The old columns
    keep their names and meanings.
  - Added: `lapse_grid: monkey` (lapse rates 0, 2, 5, 10, 20%). The default
    stays `lapse_rates: [0.02]`.
  - The prior (uniform over the grid) is documented.
- `session.json` `display` has a `bit_depth` block in every run; for a run
  that asked for no special mode it says so and gives no precision.
- The TRACKPixx3 reader converts a run's gaze with the model in that run's own snapshot. Runs without the option read exactly as before.
- Gamma on every launch path (scientific review 3.1: E-03, A-03, A-20;
  "Calibrations and measurements of a shared rig" in docs/rigs.md). Not yet
  checked with a photometer on a rig.
  - Fixed: a rig's `_gamma.yaml` was applied only when the session was built
    from a rig path. The command line (and so the dashboard) loads the rig
    first, and ran uncorrected. It is now applied on run, simulate and demo,
    for a shared rig too.
  - Added: `session.json` records `display.gamma` before trial 1 (applied or
    not, file name, SHA-256, exponents). A rig with no gamma file runs as
    before and records `applied: false`.
  - Changed: Measure rig opens its window on the identity ramp, and
    **Apply gamma** refuses readings made through a correction.
  - Added: `monitor.luminance.through=correction` verifies the stored gamma,
    and `monitor.luminance.guns=rgb` (or a `gun` column in the CSV) fits one
    exponent per gun (`gamma_r`, `gamma_g`, `gamma_b`). Files with only
    `gamma` read as before.
- EyeLink: each connect opens its EDF on the Host PC under a new name
  (follow-up to scientific review 2.3; "The EDF's name on the Host PC" in
  docs/eye-tracker.md). Not yet checked on an EyeLink.
  - Changed: `eyetracker.edf_host_filename` now gives only the first two
    characters of that name (`alhazen.EDF` gives `AL` + six characters from
    the clock + `.EDF`); the name written is never opened. Rig files need
    no change. The EDF in the run directory is named as before, and
    `session.json` holds the Host name
    (`eyetracker.reported.applied.edf_host_file`).
  - Changed: an earlier run's EDF still on the Host PC no longer refuses a
    connect (`HostFileNotRecovered` is no longer raised). It is left as it
    is and each connect warns with its Host name and where it belongs. One
    record per file is kept in `<data_root>/eyelink/host-files/`; review
    2.3's `.on-host.json` markers are still read and kept.
  - `check-rig` opens `<PREFIX>CHK.EDF`, never a session's file, and writes
    no record.
  - Migration: `edf_host_filename` must be ASCII letters and digits; a
    stem with another alphabet's letters or digits (`é`, `٣`), accepted
    before, now fails when the rig is loaded with `edf_host_filename
    '<name>' must be 8.3 format for the EyeLink Host PC: at most 8 ASCII
    letters or digits plus '.EDF'`. Rename it.

- Tracker settings on record (scientific review 2.4). See "Tracker settings
  on record" and "Species and the IR illuminator" in docs/eye-tracker.md.
  Not yet checked on an EyeLink or a TRACKPixx3.
  - New: `session.json` has an `eyetracker` key: the rig's tracker settings
    (`configured`), what the device reports before trial 1 and at teardown
    (`reported`, `reported_at_end` with what changed), each setting it
    cannot report and why, and warnings. The EyeLink is read over the link
    (`readRequest`), the TRACKPixx3 through libdpx. A read that fails is
    recorded and the session runs. No schema bump; older cards have no such
    key.
  - `<base>_data-quality.json`'s `tracker` block is that `configured`
    record: the keys it had are unchanged, and it gains the rest (the drift
    limit and rule, `sample_time`, `recording_path`, `message_tags`, the
    species and camera settings).
  - New: the TRACKPixx3 `species` is checked against the task's
    `subject_kind` before trial 1; a mismatch is a warning in the log and
    in `session.json`. New key `eyetracker.species_mismatch: refuse` refuses
    such a session when it is built (default `warn`).
  - `eyetracker.led_intensity` accepts 9-15 in a rig file with `species:
    nhp` (VPixx's range for non-human primates), and a level above 8 is
    applied only in a session whose task declares `subject_kind: monkey`.
    For a human or an undeclared subject such a rig is refused when the
    session is built, before the tracker is opened; the level is never
    lowered. The backend and the live monitor's control hold the same rule.
    Without `species: nhp` the limit stays 1-8.
  - EyeLink readback ends at the first variable the Host PC does not answer
    in 500 ms, since pylink cannot tie a late reply to its request. New key
    `eyetracker.eyelink_read_variables` names the variables to read.
  - `reported.values` holds device answers only. What the session wrote and
    cannot read back (TRACKPixx3 species, pupil threshold) is under
    `reported.applied`; the TRACKPixx3 sampling rate, estimated from the
    recorded samples' timestamps, is under `reported.measured`.
  - Documentation: what `species` does, that the device cannot report it,
    and that leaving it out leaves the device's mode unknown.

- Drift correction and EyeLink commands (scientific review 2.3). See
  "Validation and drift correction" and "A command the Host PC does not
  take" in docs/eye-tracker.md. Not yet checked on an EyeLink or a
  TRACKPixx3.
  - Changed default: `eyetracker.drift_max_deg` left out is now the accuracy
    limit (`accuracy_max_deg`, 1.0 deg by default) where it was 3.0 deg, and
    a refused correction says to recalibrate. A rig that writes
    `drift_max_deg` is unchanged; write `drift_max_deg: 3.0` to keep the old
    rule. The limit and its rule are on every `DRIFT_CORRECTION` event.
  - Changed reader: `viewpixx.read_run` applies the session's drift
    corrections, so `x_dva`/`y_dva` differ from before in a run that had
    one; `x_dva_raw`/`y_dva_raw` hold the device's positions, `drift_x_dva`/
    `drift_y_dva` each row's offset, and `drift="raw"` restores the old
    columns. New `EyeLinkRecording.drift_corrected(events)` for an EDF.
  - EyeLink: every command's result is checked (a refused setup command or
    a data file the Host PC will not open stops setup with a named error; a
    refused command during a session is logged and kept); the EDF transfer
    is verified; a connect is refused while an earlier run's EDF is still
    on the Host PC under the rig's file name. `file_sample_data` sends
    `PUPIL` in place of the undocumented `RAW`.

- Validation targets, precision and data loss (scientific review 2.2). See
  "Validation and drift correction" in docs/eye-tracker.md. Not yet checked
  on an EyeLink or a TRACKPixx3.
  - Changed default: a TRACKPixx3 rig with `species: human` that names no
    `calibration_type` now calibrates with HV13 (it was HV5). A rig that
    names a layout keeps it, and every other rig keeps HV5. To keep the old
    behaviour write `calibration_type: HV5`.
  - New rig key `validation_targets` (`calibration` by default, as before;
    `held_out`, `HV5`, `HV9`, `HV13`), `validation_extra_points_deg`, and
    `Task.validation_points_deg()` for a task's stimulus positions. The
    pass rule and limits are unchanged and apply to the points walked.
  - VALIDATION events gain `target_set`, `t`, `mean_physical_error_deg`,
    `max_physical_error_deg`, `quality_note`, and per target
    `physical_error_deg`, `source`, `in_calibration` and `quality`
    (`rms_s2s_deg`, `sd_deg`, `data_loss`, `sample_source`). Nothing was
    removed or renamed.
  - Precision and data loss come from the TRACKPixx3's recorded 2 kHz
    frames on the schedule recording path, and from the once-per-frame
    reads, labelled `frame_reads`, everywhere else.
  - New run file `<base>_data-quality.json`, for a session that ran a
    validation.
- Calibration reuse and acceptance (scientific review 2.1). See
  "Validation" and "Reusing a calibration" in docs/eye-tracker.md. Not yet
  checked on an EyeLink or a TRACKPixx3.
  - No change in the validation pass rule; the limits are now recorded.
    Every VALIDATION event carries `mean_threshold_deg`,
    `worst_threshold_deg` and `limit_rule`
    (`accuracy_max_deg/accuracy_worst_max_deg`, or `default 2x`), and the
    ledger keeps them under `accuracy_limits`. A lab that wants no target
    over the limit sets `accuracy_worst_max_deg` equal to
    `accuracy_max_deg` (finding B1-07); that is not the default.
  - Reuse at the request before trial 1 is offered only for the same
    `eye`, `monocular`, `species`, `tracking_mode`, `device_id` and
    reported tracker version, besides the subject and setup. What neither
    side states is listed beside the request. `tracking_mode` and
    `device_id` are new free-text rig keys; `calibration_reuse_max_age_h`
    (none by default) refuses an older record. Ledger records written
    before this still read and are not offered for reuse.
  - R now runs a validation before trials (`validate_reused_calibration`,
    on by default). One that does not pass holds trials until the operator
    calibrates or accepts it with A, recorded as `reused previous without a
    passed validation`. CALIBRATION_CHOICE carries the reuse's `validation`.
  - EyeLink: the Host PC's calibration and validation results are read
    apart (`host_calibration`, `host_validation` on the CALIBRATION event
    and in the ledger). A poor Host validation no longer reads as a failed
    calibration.
  - Trial rows of a session with an eye tracker gain `validation_status`,
    `validation_t`, `validation_mean_error_deg` and
    `validation_max_error_deg`: the validation in force as the trial began.
- Frame and trial timing (scientific review 1.5). See "Frame and trial
  timing" in docs/architecture.md (§2.4). Not yet checked with a photodiode.
  - A trial's first timed phase counts from its own first flip and lasts
    the same number of frames on every trial. It lasted N or N+1.
  - Frame QA's budgets count missed refreshes (`frame_qa.count`); rows gain
    `n_missed_refreshes` and `longest_frame_interval_s`. `n_dropped_frames`
    is still the late flips.
  - The flip that blanks the display at a trial's end is stamped
    (`t_display_blank`) and is a frame interval; `t_first_flip` is the
    trial's first.
  - The session's frame period comes from a 240-flip measurement, recorded
    with its spread in `session.json` (`display_timing`).
  - A stimulus drawn through `draw_stimuli` is not advanced on its first
    frame.
  - `iti` is counted from `TRIAL_END`. Rows gain `iti_s`,
    `iti_error_timeout_s` and `iti_before_s`.
  - Migration: `frame_qa.count: late_flips`,
    `display.refresh_measurement_flips: 0` and the params'
    `iti_timed_from: after_bookkeeping` restore the earlier behaviour. The
    first-phase length and the zero start have no switch. Runs written
    before this read unchanged.
- TRACKPixx3 sample time and recording path (scientific review 1.4). See
  "TRACKPixx3 sample time and recording" in docs/eye-tracker.md. Not yet
  run on hardware.
  - A gaze sample's time (`GazeSample.t`, `InputFrame.gaze_t`, the
    journal's `t_sample`) is the timestamp the device returns with the gaze
    read, mapped to the session clock by a running fit of the two clocks.
    It was the read time. `GazeSample.time_base` / `t_read`,
    `InputFrame.gaze_time_base` / `gaze_read_t` and the journal's
    `time_base` / `t_read` columns say which it is on each sample
    (`device_sample`, `first_read`, `read`).
  - A sample older than `eyetracker.max_sample_age_ms` by its own time is
    missing. Left out, the limit is the age at which a report already
    stopped counting, now measured from the sample and not from its read.
  - `<base>_gaze-messages.csv` gains `session_before_s` and
    `fit_session_time_s` after the existing columns.
  - Samples are recorded through VPixx's schedule calls and written by
    alhazen, with gaps, lost samples, ring wraps and overflow counted in
    the new `<base>_gaze-report.json` (`read_gaze_report`,
    `sample_continuity`). The schedule is proved at session setup and
    refused there if it does not deliver.
  - Migration: `eyetracker.sample_time: read` and
    `eyetracker.recording_path: legacy_csv` restore the earlier behaviour.
    Online measures taken from gaze sample times (`rt_ms` is not one)
    move earlier by the read delay. Recordings and journals written
    before this read unchanged; the new columns are empty for them.

### Added

- Foreperiod distributions, an error timeout and a vsync-locked test
  display (scientific review 1.5).
  - `Foreperiod` (`fixed`, `uniform`, `exponential` with an explicit
    `at_max`, `list`) for `HoldFixation(foreperiod=...)`; the row records
    the draw and the duration shown. `duration_s` / `jitter_s` are unchanged.
  - `ErrorTimeout` for the params' `iti_error_timeout`: extra inter-trial
    time after the trials its `after` names.
  - `alhazen.testing.VsyncDisplay`: flips on a refresh grid, for tests that
    count frames.

- Saccade latency is measured offline from the recorded samples; the online
  figure is named for what it is (scientific review 1.3). See "Saccade
  latency from the recorded samples" in docs/eye-tracker.md.
  - `StimulusResponse` writes `<rt_record_key>_window_exit_frame`
    (`rt_ms_window_exit_frame`): flip to the frame that read the first
    sample outside the window, on the frame loop's clock. `rt_ms` is still
    written with the same value; `legacy_rt_column=False` leaves it out.
  - `alhazen.analysis.saccades`: the Engbert and Kliegl (2003) velocity
    detector (`detect_saccades`, `SaccadeParams`), per-trial onsets
    (`saccade_onsets`: `saccade_onset_ms_sample`, a status and a gap
    report), the EyeLink parser's own onsets (`parser_onsets`:
    `saccade_onset_ms_parser`), both side by side (`eyelink_onsets`), the
    detector on a TRACKPixx3 run (`viewpixx_onsets`), and
    `compare_onsets` / `compare_with_window_exit` by condition.
    `SaccadeParams(blink_pad_s=...)` has no default.
  - `read_asc` keeps every eye recorded (`eye_samples`), the coordinate
    type, the pupil's units, the sample rate, whether times carry fractions
    of a millisecond, and the parser's saccades and blinks.
    `EyeLinkRecording.event_times(event)` gives each occurrence's time.
  - The run's journal holds each frame's gaze input on a session with a
    tracker (`gaze` lines; `read_journal(...).gaze`, `GAZE_COLUMNS`): flip
    time, sample time, validity, position and the drift correction in
    force. Older readers skip the lines; the schema version is unchanged.
  - `eyetracker.message_tags` (`auto`, `true` or `false`; default `auto`)
    and `TrackerMessageSubscriber(clock=..., tags=...)`.
  - `EyeLinkRecording.blocks`, `sample_block`, `blocks_between` and
    `uniform`: what each recording block of an ASC recorded.
- Gaze phases can score a missing gaze sample as unknown instead of as what
  the eye did. All of it is opt-in except the two grace defaults under
  Changed.
  - `StimulusResponse(on_track_lost=...)`: a frame with no gaze sample is
    waited out for `missing_grace_s` (about two frames by default) and then
    ends the trial as that outcome; it is never a response. Without
    `on_track_lost` a missing sample still ends the phase as a departure,
    as before.
  - `StimulusResponse(min_latency_s=..., on_anticipation=...)` and
    `(max_latency_s=..., on_late=...)` end a response outside the bounds as
    the outcome given. `rt_ms` is still recorded. An anticipation outcome
    with `success=True` is refused when the phase is built.
  - `<rt_record_key>_status` (`rt_ms_status`) is one of `departed`,
    `sample_missing`, `anticipation`, `late`, `track_lost`, `no_response`.
    `sample_missing` marks the legacy case: the "response" was a frame with
    no sample.
  - `HoldFixation(on_track_lost=...)` ends a hold whose gaze stayed missing
    past the grace as that outcome instead of `on_break`.
    `<prefix>_status` is `held`, `gaze_left` or `track_lost` either way.
  - `AcquireFixation(hold_region=...)`: gaze must enter `region` to start
    the hold and stay in `hold_region` to keep it.
  - `LandingCheck(endpoint_dwell_s=...)` records the endpoint that long
    after gaze entered the region and judges the hit there, not at the
    crossing. `<prefix>_rule` is `first_in_window` or `after_dwell`, and
    the crossing is kept as `<prefix>_entry_x_dva`/`_y_dva`.
    `<prefix>_dwell_samples` counts the measured samples read after the
    entry frame. With none (a blink right after the crossing) the endpoint
    is unknown: `<prefix>_measured` is False, no endpoint position is
    written, and the verdict is `on_unmeasured`, or `on_miss` without one.
  - `LandingCheck(on_unmeasured=...)` and `LandingSample(on_unmeasured=...)`
    end a trial with no gaze sample to judge as that outcome instead of
    `on_miss`. `LandingCheck` now writes `<prefix>_measured` too.
  - Every gaze phase records its gaps: `<prefix>_n_gaps`,
    `<prefix>_gap_max_ms`, `<prefix>_gap_total_ms`, and
    `rt_ms_gap_before_ms` for the gap that closed on the response frame.
- Key presses can be timed by the keyboard instead of the frame. A rig that
  sets `devices.response: {backend: ptb}` reads the subject's keys through
  PsychoPy's psychtoolbox keyboard, and `ResponseWindow` records
  `rt_ms_keyboard` (cue flip to the press's own timestamp on the session
  clock), `rt_ms_frame` (the frame-based figure), `rt_ms_timing`
  (`keyboard`, `unsynchronized` or `unavailable`) and `response_key_t`.
  `rt_ms` stays the frame-based figure unless the phase is built with
  `rt_source="keyboard"`; a press that was not timed then leaves it empty.
  `rt_ms_keyboard` is signed: which presses count is still decided by the
  frame they were read on, so a key that went down just before the cue's
  flip returned has a negative figure. `rt_ms_before_onset` says so (`True`
  when the press is timed before the reference, `False` when timed and not
  before, empty when not timed); nothing is clamped or dropped.
  `devices.response.device` or `device_name` reads the subject's answers
  from one keyboard or response box (not on Windows). `device_name` is the
  device's whole product name, case ignored, and must match exactly one
  attached keyboard. Without a
  `devices.response` section keys are read as before and every press is
  `unavailable`. The keyboard figure has not been checked against a
  photodiode and a driven key on any rig.
- `FEEDBACK_TONE`, a reserved event after each feedback tone that was played.
  Its time is the session clock just before the sound backend's `play()` was
  called (`onset: "software_request"`), not the acoustic onset.
- A session that dies without a teardown (a killed process, a segfault, a
  power cut) now loses at most the trial in progress. Each run writes
  `<base>_journal.jsonl` beside its tables: every trial's row, events and
  frame intervals are forced onto the disk between trials, and reward events
  as they are recorded. `alhazen recover --run <dir>`
  (`alhazen.session.recover.recover_run`) rebuilds `trials.csv`, `events.csv`,
  `frames.csv` and `reward.delivered` from it and marks the run `recovered`.
- `session.json` gains `status` (`running` before trial 1, then `complete`,
  `stopped`, `cancelled`, `failed` or `recovered`), `status_reason`, `started`
  and `ended`.

### Changed

- Tracker messages say which flip they report (scientific review 1.3).
  Migration:
  - **EyeLink EDFs.** A task event's message whose text is alhazen's own
    (the event's name lowercased) now ends with a tag:
    `stim_on ## trial=7 event=12 offset_ms=3.412` (trial, the event's
    number in the session, and the session clock when the message was sent
    less the event's own time). An analysis that compares such a message
    whole no longer matches it; read the text with
    `alhazen.devices.eyetracker.messages.split_tag`, or use
    `EyeLinkRecording.message_times` / `event_times`.
    **Unchanged:** every message a task's `message_map` supplies (a string
    or a callable's result), and every message SR Research's tools read
    (`TRIALID`, `TRIAL_RESULT`, `SYNCTIME`, `DISPLAY_COORDS`, `FRAMERATE`,
    `!V ...`, `!CAL ...`), which is never tagged under any setting. So a
    ported experiment's EDF strings and Data Viewer's trial parsing are as
    they were. `eyetracker.message_tags: true` tags mapped messages too;
    `false` tags none. A `TrackerMessageSubscriber` built without `clock=`
    sends the old text.
  - **EyeLink message length.** pylink sends at most 130 characters. A
    message that fits but would not with its tag is sent untagged, with one
    warning a session. A `message_map` fixed string longer than 130
    characters, which was cut short silently before, is now refused when the
    session is built (`ConfigError`), before the first trial: shorten it. A
    callable's result that long is still sent and cut by the EyeLink, as
    before, and the session carries on; it now logs an error once per event
    name and records a `TRACKER_MESSAGE_TRUNCATED` event (`event`, `length`,
    `limit`) in `events.csv` each time. That name is now a reserved event.
  - **TRACKPixx3 runs.** `<base>_gaze-messages.csv` has three more columns
    after `message`: `trial_index`, `event_index`, `event_time_s`. The text
    is unchanged, so every event's row carries them unless `message_tags`
    is `false`.
  - **`viewpixx.event_times`** returns `t_message`, `event_index` and
    `time_base` after its two columns, and on a run recorded from this
    version `t_session` is the event's own time (the flip's), earlier than
    the message's by a few milliseconds; `trial_index` is the one the
    message names. Runs recorded before read as they did (`time_base`
    `"message"`).
  - **`ensure_asc`** converts with `edf2asc -ftime`, so a newly converted
    ASC has fractional sample times. An existing ASC is still used as it is.
  - **`read_asc`** reads every ASC it read before, and a binocular file's
    right eye instead of dropping it; `gaze_x`/`gaze_y`/`pupil` are still
    the first three fields of each sample line.
- **Migration: `HoldFixation` and `AcquireFixation` now wait out one or two
  frames with no gaze sample.** This is the one default that changed. An
  experiment that upgrades without passing `missing_grace_s` behaves
  differently on a 1-2 frame tracker dropout:
  - `HoldFixation` no longer ends the hold as `on_break`. It used to, on the
    first frame with no sample.
  - `AcquireFixation` no longer restarts a hold already started. It used to
    reset the hold timer on the first frame with no sample.

  So such an experiment records fewer fixation breaks and shorter
  acquisition latencies than it did, on the same eye. The grace is
  `missing_grace_s=None`, 1.5 frame periods: two consecutive missing frames
  are waited out and the third ends the hold, at any refresh rate (a 150 ms
  blink still ends it). A gaze *measured* outside the window still breaks
  at once. **Pass `missing_grace_s=0` to either phase for the old rule.**
  `StimulusResponse`, `LandingCheck` and `LandingSample` are unchanged
  unless given one of the new arguments. No outcome name, column or event
  changed meaning, and old session records read as before; they simply
  lack the new columns.
- `StimulusResponse(rt_record_key=...)`, `LandingCheck(record_prefix=...)`
  and `LandingSample(record_prefix=...)` refuse a prefix that is not an
  identifier, or that would make one of alhazen's own columns, with a
  `ValueError` when the phase is built, as `HoldFixation` and
  `AcquireFixation` do.
- A `ResponseWindow` key or an `AdjustmentLoop` commit key that is also an
  experimenter command key (`p`, `c`, `r`, `h`, `escape`, the brackets by
  default) is refused with a `ValueError` when the trial starts. Such a
  press ran the command and never reached the task. Bind another key.
- `trials.csv`, `events.csv` and `frames.csv` are written under a temporary
  name and renamed into place, so a failure while writing one never leaves a
  partial table. Their contents are unchanged.
- A session an operator quit ends as `stopped`, with where it was quit, in
  `session.json`, `session.log`, the experiment database and the live
  monitor. It used to be reported as `complete`.

### Changed

- Run and training mode refuse a rig that names a stand-in for any device
  (`display.backend: simulated`; an eye tracker `mouse_sim` or `scripted`; a
  `simulated` reward, sync, recorder or spike source), before anything is
  written or connected, unless the launch simulates on purpose (`--simulate`,
  a rehearsal). Until now such a session was filed under the real data root
  with `simulated: null` (audit finding E-02). A device a rig does not have,
  and `sync.backend: none`, are absent and not refused. `build_session`
  applies the same rule to a device handed in as an object (a stand-in unless
  its class says `is_stand_in = False`) and to the devices it constructs.
  docs/rigs.md §5.
- `session.json` records what each device was under a new `devices` key
  (backend, role `real`/`stand-in`/`absent`/`unused`, source, class), and
  `simulated` now lists every device that was a stand-in, including one named
  in the rig file or handed in, not only those `--simulate` chose. A test- or
  simulate-mode session on a rig that names a fake backend, which used to
  record `simulated: null`, now names it. No schema bump: a new key.
- **Migrating** code that calls `build_session` directly with `mode="run"` or
  `mode="training"` and a simulated display, a `mouse_sim`/`scripted` tracker
  or an injected fake (a test harness passing `tracker=SimulatedParticipant()`):
  it is now refused. Declare the rehearsal with the new keyword,
  `build_session(..., mode="training", rehearsal=True)`. The session is then
  not refused, its data goes to `<data_root>-rehearsal` instead of
  `data_root` (so a harness that reads the run back looks there), and
  `session.json` lists the stand-ins under `simulated`. A call with no
  `mode` (`mode=None`) is unaffected. A custom hardware class handed in for a
  real session declares `is_stand_in = False`.

### Changed

- The Experiment Platform has a new look, Rams + Signal (`docs/design/rams-signal.md`), on Mana
  and on the standalone hosts. Matte warm greys and raised pill keys; filled buttons are orange
  with a dark label, there are no black buttons; inputs and search bars are white; state is a
  lamp with words; commands, a machine's state and other system output sit in dark display
  windows in JetBrains Mono. Text is Albert Sans. Light and dark themes both; every text colour
  pair passes WCAG AA.
- Home opens on a header with the Penrose logo and the hero with the alhazen bird in orange. Below
  it, a strip names the journals the classics were rebuilt from (read from their citations), then
  every experiment as a circle in one panel with a search above it, Watch every trial (an
  illustration of the dashboard, labelled as one), How it runs with the real commands, and footer
  columns. Shared with you and Featured stay below the catalogue.
- The other pages have a rail on the left (pages with counts, collections, and on Mana the paired
  machines with lamps) and a search bar on top that searches the catalogue (`/` puts the cursor
  there); My library and My machines put their actions on the right of it. Below about 760 px the
  rail becomes a top bar.
- Browse is three columns: the rail, the list and a detail pane. Choosing a row fills the pane
  without leaving the list: the experiment's stimulus display from its task guide (its emblem until
  the guide is there), its facts, its actions (Run on a machine with a menu of machines, Change
  with Mana, a copy) and its activity (recorded versions and the runs of your copy); choosing it
  again, or Open page, opens it. Below about 1100 px a row opens its page. Above the list:
  categories as a segmented control, hardware, subjects and protocol as switches, collections, and
  a range for the year of the original paper. Rows are larger, with the number of assumed values;
  grid stays a choice.
- An experiment page keeps its actions on the top bar (the orange Run on a machine last) and opens
  on Overview: the stimulus display drawn from its task guide in a dark monitor, the trial phases
  from its timeline, the description, and its first parameters with the file and line each value
  is read from, with Design, Versions, Recent runs and About (who can see it, needs, subjects,
  alhazen, licence, source links) beside it. Tabs: Overview, Methods, Tasks & parameters,
  Versions and Files (a copy adds Changes and Runs).
- My library is one table: the experiment, its last change, its kind, its last run, and Change,
  Run and More (publish, delete, remove from library). An Ask bar above it sends a change to one
  of your copies on Mana.
- My machines shows each machine as a card: what it is doing in a small display (running a copy,
  its dashboard open, idle with its terminal windows, or offline), its system, user, alhazen
  version, rig configs and when it was paired, Open dashboard and Rig configs, then Shut down,
  History and Delete; a last card says how to pair one. The list stays a choice.
- The standalone build vendors Albert Sans and JetBrains Mono with their licences; Manrope stays
  for the lettering inside the experiment emblems. Exported method figures keep a white page.
- The dashboard (`alhazen dashboard`) has the Rams + Signal look
  (`docs/design/rams-signal.md`): matte warm-grey panels and raised pill keys,
  white fields, one orange for filled buttons and Start (no black buttons),
  dark display windows in JetBrains Mono for the console, the live monitor and
  the rig's readout, and lamps with words for every state. Text is set in
  Albert Sans and every number, id, path and time in JetBrains Mono, both
  shipped with the page; Inter is gone. Light and dark both, as before.
- The dashboard is arranged as the Rams + Signal screens. The rail shows the
  logo with the alhazen version in mono, a machine chip (this machine's name
  and the open experiment) in a display window, the open experiment's pages
  (Session setup, Live session, Sessions, Results, then General and Data),
  Experiments here with each version in mono, and the rig as lamps with words
  (display, eye tracker, reward line, disk). Settings at the foot holds
  Experiments, Rigs, Servers, Account, Ask AI, Shut down and the theme. The
  favicon is the Penrose triangle in the new ink and orange. Old addresses
  still land: `?view=run` is Session setup and `?view=history` is Sessions.
- Session setup (the Run page) opens with the signal path: experiment, rig
  config, eye tracker, subject and mode as keys joined by wires, Simulate
  first (switches the form to Simulate and starts it) and the round orange
  Start. Under it, three panels side by side: Rig check (the rig config, then
  one lamp row per part with its readout in mono, lit by its latest
  measurement, plus the disk, the experiment's alhazen against the
  dashboard's and the upload servers; the display's measured timing in a
  display window once Measure rig has timed it), Calibration (the preset, its
  preview on the grey field and its settings; accuracy is measured during the
  session) and Session (subject, the mode knob over the real modes, seed and
  trials, task parameters, the estimate and the launch summary). Every other
  option (session number, experimenter, headless, mouse as gaze, windowed,
  live monitor streams, movie options, extra arguments, the rig as the session
  runs it) is under More options; none was dropped.
- Live session is a page of its own. It opens when a run starts from Session
  setup and shows the last run when none is running: the run's keys, its
  state and running time in a display window and Stop; the session's live
  monitor framed large, the last trial's events with their times, and the
  console; on the right, the trial count and outcomes in a display window,
  dials for correct and median reaction time, trials per condition, the
  experiment's own grouped means (its bias by condition) and the rig's lamps.
  The values come from the session's live monitor (`GET /api/runs/<id>/live`,
  kept beside the run as `live.json` once the monitor closes); anything a
  session does not report is left out.
- Sessions (the History page) is one list in the mockup's form: a heading
  with the count and the machine, New session, the modes as a segmented
  control with counts (and Failed), Sort by, status rings, then the totals in
  a display window (sessions, trials recorded, launches, failed launches, not
  uploaded) and the launches.
- Results shows one session: a Session picker (the runs from this dashboard),
  dials from its trials file (correct, median reaction time with its IQR,
  rewarded, completed), each saved figure as a panel with the notes alhazen
  wrote beside it, Open in Data, the saved live monitor, Download trials, and
  the run's own images and movies. The Data page can read a figure's notes
  (`figures/<name>.txt`).
- Console lines that report something good are green and warnings orange.
  The top bar holds a page's search where it has one (Experiments, Sessions).

### Fixed

- Workspace, Task settings: a parameter set of a task that is not the experiment's default task is now drawn from that task's own parameter schema. It was drawn from the default task's, so the task's own fields (such as its reward settings) were missing, the default task's fields were shown in their place, and Save sent the default task's values for the other task's file. When the task's schema cannot be read, the dialog says so and offers nothing to save.
- 2-down-1-up was described as converging on about 71%; it is 70.7%.
- Reward hardware faults are made safe and stop further rewards (audit C-04,
  E-14, C-05, and the labelling part of C-13). An animal-welfare fix.
  - `NidaqReward.deliver` commands 0 V in a fresh task after any exception,
    interrupts included, and logs the outcome. A fault once the train may
    have started raises `RewardUncertainError` (with
    `safe_write_succeeded`) instead of `RewardError`; a fault before it stays
    `RewardError`. `close()` forces the line to 0 V once instead of doing
    nothing.
  - Every session's dispenser is now behind `QueuedReward`, which latches on
    a `RewardUncertainError` from any backend: waiting deliveries are
    cancelled (`REWARD_CANCELLED`, `cancelled_by: "reward line faulted"`),
    new ones are refused without touching the hardware
    (`RewardLatchedError`), and `latched` / `fault` report it. Only the
    operator's reset clears it: `reset_fault()`, reached from the pause
    menu's reward row while the latch is set, recorded as
    `REWARD_FAULT_RESET`.
  - The session pauses at once ("REWARD LINE FAULTED") and holds there until
    the reset; the trial row is written first with
    `fault: reward_line_faulted`, a system fault rather than a subject
    outcome. An unattended run ends with its data saved. New events:
    `REWARD_FAULT_LATCHED`, `REWARD_FAULT_RESET`, both written to the run
    journal as they happen. A session that ends on the latch (unattended, or
    the operator quitting at the reward-fault pause) is `stopped` in
    `session.json` with that reason, never `complete`. The pause menu's
    reward row acts as it reads (it is redrawn after every press), a latch
    set and reset inside one pause is recorded in that order (and again if
    the same fault latches again after the reset), and a block
    break holds for the latch before the next block's first trial.
  - A manual reward that fails after it may have started, and a pay or
    manual reward interrupted (Ctrl-C) while the worker still plays it, are
    recorded as `REWARD_FAILED` with `uncertain: true` before the error
    goes on up.
  - `REWARD_FAILED` carries the commanded `pulses`. `session.json`'s
    `reward.delivered` gains `lower_bound` and `uncertain` (count and
    commanded amount of uncertain deliveries, in no total), and the juice
    panel shows the total as "≥" when a delivery is uncertain. `alhazen
    recover` rebuilds the same qualified totals from the journal.
  - This is software only. A killed process, USB loss or power loss runs
    none of it: the valve driver still needs a hardware cut-off (watchdog or
    interlock).
- **A validation or drift correction is computed only from new gaze
  samples.** The walk read the tracker's newest sample once per frame and
  counted every read, so a link that stalled and kept handing back its last
  position passed a validation on one sample and could apply a drift shift
  from it. Each sample now keeps its identity through the window (the
  EyeLink's sample time; on the TRACKPixx3 a report number,
  `GazeSample.seq`, that advances only when the report's device time moved
  on and its gaze values changed, so a device alive on USB with its tracking
  stopped is a repeat as well), and a
  repeat is not counted. A target is measured only with at least
  `eyetracker.validation_min_unique_samples` new samples (5) and a position
  in at least `eyetracker.validation_min_valid_fraction` of its window
  (0.8); otherwise it is missed, with the reason. The walk asks the trial's
  tracker health check every frame, and a recording that died or a sample
  repeated past `max_sample_gap_ms` stops the procedure as a tracker fault
  (`fault` in the event). A drift correction is applied only from a measured
  fixation. The VALIDATION and DRIFT_CORRECTION events carry
  `n_unique_samples`, `valid_fraction` and `sample_t_span` for each target.
  A validation that passed on fewer new samples or less coverage than the
  defaults now reports its targets as missed.
- **Trials no longer start by themselves on a calibration whose validation
  did not pass.** Before trial 1, a calibration the tracker called good
  started the trials whatever the validation after it said. A validation
  that failed, was aborted, was stopped by a tracker fault or did not run now
  brings the request back: calibrate again, or A to accept the calibration,
  which records `accepted without a passed validation` in
  `CALIBRATION_CHOICE` with the reason and the failed numbers
  (`on_failed_validation`, as RESUMED does; that record also gained
  `n_targets`, `aborted`, `fault` and `summary`).

## 3.18.0 - 2026-11-30

### Added

- TRACKPixx3 rigs can request human or non-human primate (`nhp`) species
  optimization in the rig YAML or Eye tracker settings. Leaving it unset
  preserves the device setting.

### Fixed

- Clearing TRACKPixx3 species removes the setting in both rig editors. The
  Experiment Platform checks rig field types and choices before saving and
  removes incompatible settings when changing device backends.

## 3.17.0 - 2026-11-23

TRACKPixx3 calibration, validation and live gaze, brought into line with
VPixx's own calibration code and pypixxlib's documentation after a review
(calibrations were hard to get and fixations broke during trials).

### Changed

- **A calibration target is sampled only once the eye rests on it**
  (`eyetracker.calibration_fixation_check`, on by default). The walk waits
  `calibration_auto_settle_ms` after a target appears (VPixx: no sooner than
  about 500 ms) and for the device's raw eye vector to hold still for
  300 ms, within `calibration_fixation_tolerance_deg` (1.0). A SPACE pressed
  earlier waits for that, up to 2 s, instead of sampling at once; the
  automated routine requires it too.
- **The walk clears the device's calibration before its first target**
  (`TPxClearDeviceCalibration`), as VPixx's demo does. A walk stopped after
  it began therefore leaves the device with no calibration; a stop at the
  guide still keeps the previous one.
- **A target is accepted only with the eye the session reads in the camera
  image**, also when both eyes are calibrated. Before, either eye was enough.
- **Pupil sizes and pupil centres are read left eye first**, as pypixxlib
  documents `TPxGetPupilSize` and `TPxGetPupilCoordinatesInPixels`. They
  were read right eye first, by analogy and unmeasured; they decide the
  calibration screen's `eyes:` line, which targets are accepted, and the
  camera panel's L and R circles. The gaze report's order is unchanged.
- **Every live gaze read refreshes the register cache first**
  (`DPxUpdateRegCache`), as VPixx's gaze loops do.
- **A validation passes on its mean error**, at most `accuracy_max_deg`, with
  the worst target at most the new `accuracy_worst_max_deg` (twice
  `accuracy_max_deg` when left out). Before, the worst target was held to
  `accuracy_max_deg`. Each target's gaze is the median of its window, not
  the mean. The VALIDATION event gains `worst_threshold_deg`.
- A calibration stopped after its walk began drops the session's
  validation and drift correction with the calibration it cleared, so a
  block break asks for a new validation.

### Added

- `scripts/trackpixx_eye_order.py`: the cover-one-eye rig test as one
  command. It prints, for the device's gaze, raw-vector, pupil-size and
  pupil-centre arrays, which of the two positions holds an eye, so covering
  one eye shows each array's eye order.
- `HoldFixation(missing_grace_s=...)`: how long gaze may be unverifiable
  before the hold breaks (0 by default, as before). About 0.1 s keeps a
  single lost sample of the TRACKPixx3's unfiltered live gaze from ending a
  trial, while a blink still does. A gaze measured outside the window
  breaks at once.

## 3.16.1 - 2026-11-19

### Fixed

- A rig config's Settings form, on the Rigs page and the Run page, can change
  a device's backend. Changing the eye tracker from `viewpixx` to `mouse_sim`
  left the TRACKPixx3's settings (`eye`, `led_intensity`…) in place, and the
  save was refused with "backend 'mouse_sim' ignores eye" with no way to
  remove them from the form. A change of backend now takes out the settings
  the new backend does not use, lists them as removed, and puts them back if
  the backend is changed back. The same holds for the reward and spike-source
  backends.
- A reward with `backend: nidaq` on the device `DATAPIXX3` is refused when the
  rig is loaded or saved. It loaded before, and failed at the first delivery;
  changing a DATAPixx3 reward to NI-DAQ in the form leaves that device name
  behind.
- A save from the Rigs page's Settings form is recorded as made from the
  general page, like its other saves, not from the run page.
- The Run page no longer carries a setting from an earlier session onto a rig
  whose backend refuses it (an EyeLink EDF file name onto the mouse), which
  had the launch refused; it is listed with the settings left out.

## 3.16.0 - 2026-11-19

### Added

- `alhazen.plotting`: publication figures drawn with matplotlib to journal
  rules (89 mm and 183 mm widths, 5 to 7 pt sans-serif, 0.5 pt axes, the
  Okabe-Ito palette, editable text in PDF and SVG, 600 dpi PNG). Each figure
  is drawn from the same data and to the same design as the live monitor's
  panels.
- Figures are set in Helvetica or Arial where installed and otherwise in
  Liberation Sans, which now ships with Alhazen (SIL OFL), so they look the
  same on every machine.
- Every session writes one figure per live-monitor group (`session`,
  `behavior`, `gaze`, `conditions`, `reward`, `eye_tracker`) into the run's
  `figures/` as PDF, SVG and PNG when it ends. A failure to draw is logged
  and never fails the run.
- `LiveMonitorPanel(error="ci95")` draws a grouped mean's whiskers as its
  95% confidence interval (Student's t) instead of ± s.e.m., and
  `LiveMonitorPanel(y_label=...)` names a grouped panel's y axis.
- `LiveMonitorPanel(baseline=...)` for grouped panels: a reference value the
  y axis always keeps in view, with a rule at it (0 for a signed effect).
- A figure carries its title, one line of headline numbers, axes and key;
  each figure has a caption file beside it (`session.txt`, ...) with every
  panel's full numbers and caveats.
- `alhazen figures --run <dir>` draws a finished run's figures again, with
  `--format` and `--out`.

### Changed

- matplotlib (3.7 or later) is a declared dependency.
- A task that defines live-monitor panels in the Conditions group no longer
  also gets the generic `Accuracy by <factor>` and `Landing error by
  <factor>` panels.
- The live monitor's group is spelled **Behavior**. `section="Behaviour"` in
  an existing task is still read and filed under Behavior.

### Fixed

- The Responses panel of a saccade-only task says so from the start of the
  first trial, not only after its outcome is saved.

- In a session answered by saccade alone, the live monitor's empty Responses
  panel says "This task is answered by saccade; no key responses to show"
  instead of "No response key recorded yet".

## 3.15.1 - 2026-11-18

### Fixed

- The live monitor's result line no longer says "No response" after a
  saccade. A trial answered by eye alone reads `Saccade · correct · 212 ms`,
  or the outcome alone when gaze never left fixation. Tasks that take a key
  are unchanged.

## 3.15.0 - 2026-11-18

### Added

- The live monitor offers a **Calibration routine** choice, Manual or
  Automated, while paused and during a calibration. The automated routine
  shows the next target once the eye has stayed on the current one for
  `eyetracker.calibration_auto_fixation_ms` (500 ms by default), counted
  after `eyetracker.calibration_auto_settle_ms`. Both are set in the rig
  config and only shown on the page. SPACE, BACKSPACE and the pause key, and
  the page's Resume, Back and Pause, work as in the manual walk. Each choice
  is recorded as a `CALIBRATION_ROUTINE` event.
- The live monitor's **Reward** button works during a calibration,
  validation or drift correction that reads the page: one manual reward is
  delivered and recorded while the target on screen stays as it is.
- The live monitor warns when a button is clicked again before the session
  has answered the last click, instead of ignoring the click silently.

### Changed

- The TRACKPixx3 and mouse automated walks time the fixation on the session
  clock from the rig config instead of counting five status refreshes, and
  an automated validation or drift correction averages gaze over the same
  fixation time (it was 300 ms).
- The Workspace dashboard is reorganised. The sidebar lists experiments only,
  each open one as a marked group holding its General, Run, Data and History
  pages; Experiments, Rigs, Servers, Account and the theme are in a Settings
  menu at the foot of the sidebar. **Project settings** and **Archive** are
  buttons at the top of an experiment's General page.
- Project settings shows the experiment's interpreter, alhazen, PsychoPy and
  protocol, with **Re-check environment**, Archive and Unregister. Registering
  checks the folder as it is typed (`GET /api/manage/folder`): whether it has
  a `run.py`, which interpreter would be used, whether it is already
  registered, and nearby folders that could be meant.
- The Run page drops the Rig, Mode and Experimenter subtitles, and the
  duration's disclosure is the sum itself (trial, then session).
- Measure rig is no longer an experiment Run mode. To measure a machine
  config in the dashboard, open **Settings → Rigs → Measure**.
- **Add a config** starts from an Alhazen shared preset or a copy of a
  machine config, not from a registered experiment. Existing configs,
  measurements and calibrations are unchanged.
- The dashboard has a white page, the Inter typeface (bundled, replacing
  Manrope) and flatter buttons and fields.

## 3.14.0 - 2026-11-18

### Added

- The Workspace Rig section offers a calibration preset dropdown with a live
  preview. Experiments can define presets in `configs/calibration.yaml` to
  set the dot's diameter, color and pulse or to use picture targets.
- The Workspace Run page has Settings dialogs for task parameters, rig
  configs and calibration presets. Edit structured fields and lists, apply
  them to the next run, update the selected config or save a named copy.

### Changed

- Documentation clarifies database roots, schematic versus runnable examples,
  stimulus geometry and the public API list; all documentation pages now
  appear in the site navigation.
- Removed two unreferenced React documentation components from the shared
  standalone/Mana source.
- Removed an unused private scene-stroke distance helper.
- NI reward waveforms repeat one pulse buffer instead of rebuilding it for
  every pulse, preserving the samples and final zero level.
- Removed an unused private trial-choice text helper.

### Fixed

- A simulated sorter whose socket setup fails closes that socket, preserving
  the shared ZeroMQ context and allowing a subsequent bind to retry setup.
- Manifest updates replace the file atomically, preserving the session's
  recorded hashes if a report or alignment update cannot finish writing.
- Mana uploads reject case variants of `.git` paths, matching the Python
  bundle validator on case-insensitive filesystems.
- Resetting a live spike detector clears refractory and coverage indices from
  the previous timeline while retaining its noise estimate.
- Dashboard requests whose bodies end before their declared Content-Length
  are refused with HTTP 400, even when the received prefix is valid JSON.
- Session reports still count frames and drops when a frame table has no
  `interval_s` column, instead of crashing while computing its worst interval.
- Millisecond durations reject NaN and infinity at config validation instead
  of allowing invalid phase timing to reach session setup or execution.
- Gamma and reward calibration saves replace files atomically, keeping the
  previous measured values intact if writing the new calibration fails.
- Bundle paths refuse case variants of `.git`, so Git metadata cannot bypass
  the exclusion on case-insensitive filesystems.
- A measurement device whose factory fails is released immediately, before
  another job can retry it, rather than kept open until the whole run ends.
- Loading training state validates stage, counts, window and history types,
  refusing malformed hand edits before they can reset progress or fail later
  while judging trials. The original state file is left untouched.
- Sorted-spike subscriber setup closes its socket if configuring or connecting
  it fails, without terminating the shared ZeroMQ context.
- Reward policies refuse negative or non-finite scales at load time and when
  rescaled, instead of silently withholding reward or failing at delivery.
- A PsychoPy window rejected during opening (for example, for the wrong
  framebuffer size) is closed even outside a session, including demos and
  calibration tools. Cleanup failures do not replace the opening error.
- Trial histograms assign values on decimal bin edges to the bin shown by
  the axis, instead of occasionally putting them in the preceding bin.
- Analysis can read a session that ended before recording a trial: its blank
  trials table is returned as an empty DataFrame rather than a CSV parse error.
- The juice panel accumulates calibrated volumes before rounding, so its
  cumulative total does not drift from `session.json` over many trials.
- Saving a trials table that fails no longer prevents the session's events
  table from being saved; both writes are attempted and errors stay visible.
- The live juice monitor accounts for new rewards incrementally instead of
  rescanning the session's event history between trials.
- The Live Monitor frame-interval histogram no longer also counts frames exactly
  on its final bin edge in the off-axis overflow note.
- The DATAPixx reward docs (`DatapixxReward`'s docstring and
  `docs/datapixx-reward.md`) scope digital-output restrictions and the sync
  exclusion to DOUT gates and describe DAC gate checks separately.
- Experiment upload keys stay the same across Git URL rewrites and when a
  secondary remote URL is added.
- The Live Monitor camera preview at the top of All panels and in Trial
  shows the green TRACKPixx3 pupil markers from each camera frame.
- A session whose display fails to close at teardown is recorded as
  `failed`. The saved Live Monitor, session.log and the database used to say
  `complete` while the error was raised.
- A finished Workspace run no longer blocks the next launch if its final
  history record cannot be saved. The run details show the save error
  separately from the experiment's exit status.

## 3.13.0 - 2026-11-18

### Added

- Monkey task configs can set `reward.on_calibration_target` to pay for each
  accepted TRACKPixx3 calibration target and each Alhazen validation target
  within the rig's accuracy limit. The amount uses the same pulse or volume
  settings as trial rewards.

## 3.12.0 - 2026-11-16

### Changed

- Experiment Platform: *My experiments* is now **My library**, everywhere (the address
  `?ehv=mine` still works). It lists the copies in your library, each marked and grouped as
  *Made by you* (started here, uploaded from a machine, or copied from an experiment of yours
  that is not on the marketplace) or *From the marketplace* (yours included), plus *Shared with
  you* when there is one; a copy whose listing is gone says so. Every item has *Remove from
  library*, with a confirmation saying what goes and what stays. Your experiments with no copy
  are in a folded section with Add to library, Publish and Delete experiment.
- Experiment Platform: My library and My machines show a list or a grid, remembered per page
  (`ehlay` in the address and local storage).
- Experiment Platform: each machine has its own page (`?ehv=machines&ehm=<machine>`) with its
  history, newest first: runs, dashboards, shutdowns, closing reports, its agent's jobs and rig
  measurements. The page-wide Runs (Mana) and Recent activity (standalone) lists are gone; records
  of machines no longer listed have their own page.

### Added

- Experiment Platform: **Delete** a machine, with a confirmation listing what goes and what
  stays and *Shut down first* when its dashboard reads open. Standalone hosts:
  `POST /api/machines/<machine>/delete {rigs?}` removes the machine, its tokens, reports, rig
  bindings and agent jobs, and the rig configs only when asked (`Machines.delete`,
  `MachineJobs.forget_machine`; capability `deleteMachine`). Mana: unpairs the Mana Terminal
  device and, when asked, revokes its library links and deletes its rig configs, through
  `hubkit.forget_machine`. `GET /api/machines` returns the newest 100 reports (was 20).


## 3.11.0 - 2026-11-16

### Added

- Experiment Platform in Mana: what the standalone hosts already had.
  *Add experiment* from a GitHub repository (read through your GitHub
  connection in Mana, so no token is asked for) or a zip, with *Check for
  updates* on a listing added from GitHub; each add makes a listing only you
  can see and a copy in your library, built with alhazen's own catalogue
  builder by a job in your own Mana. *Delete experiment* for your own listings
  that are not on the marketplace, with the choice of which library copies go
  too. *Download this revision (.zip)* beside Run, and *Upload a changed copy*
  folded under Change with Mana; both are built and checked in the browser by
  a port of `bundles.py` that gives the same bundle ids.


## 3.10.1 - 2026-11-16

### Changed

- Experiment Platform: the count on the My experiments tab is the number of
  copies in your library. It used to count every listing and copy on that page,
  so it read 23 with three copies.


## 3.10.0 - 2026-11-13

### Added

- **Measure rig answered on the dashboard.** Both Measure rig forms (Rigs and
  an experiment's Run page) take the ticked measurements' parameters before
  **Start** (Juice per pulse: trains, pulses, width, gap; sent as
  `--measure-input`, an empty one asked during the run) and offer **Answer
  prompts: At the rig / On this page**. On this page the run's questions,
  arming the reward and readings such as the beaker's volume appear in its
  queue as a form; the rig's screen says the answer is awaited there. New
  `--measure-answers PATH` (`alhazen.modes.measure_answers`): prompts go into
  the status file, answers come back in `PATH`, each naming its prompt.
  `MeasurementJob.results` names the inputs read during a run, which are never
  offered in advance. New capability `measure-answers`; an older experiment
  alhazen asks at the rig, and the page says so. The reward's arming and
  storing prompts no longer name keys (each way of answering adds its own).

### Fixed

- **CI.** Every CI job had failed for two weeks:
  - mypy stopped at PyQt6 6.12.0's own stubs (`QtGui.pyi`: "'/' parameter must
    appear before '*' parameter"). PyQt6 arrives with PsychoPy, a core dependency
    since 3.8.15, and alhazen never imports it: mypy no longer follows it.
  - A machine renamed on the platform's Machines page was stamped with the clock
    alone, which could be a millisecond behind the name it replaced (`offer_name`
    stamps a taken name one past the row's), so a dashboard's stale offer could
    win over the page's rename. A rename is now never stamped before the name it
    replaces. The tests that hit it on fast runners now state their times.
  - The same race on the dashboard's side: a rename made during the sync that
    sent the previous name lost to it within one millisecond. Once the platform
    took the name sent, the dashboard now offers the new one as a rename of that
    naming (`machine_rig_sync`).
  - The AI review's sandbox self-test called `~/.psychopy3` a leak: PsychoPy adds
    its packages folder to the import path, and the sandbox binds the
    interpreter's import path back on purpose. The probe now allows what the
    sandbox keeps. The test says why when the sandbox is refused.
  - mypy on Windows: the sandbox's POSIX-only calls (`resource`, `os.killpg`) are
    behind `sys.platform` checks, which mypy narrows on.
  - Windows, hidden behind the failing mypy step until now: the AI review's checks
    started their Python with no `SYSTEMROOT`, so on Windows it could not start
    ("Provider DLL failed to initialize correctly") and no test step ran; they now
    get the system's own variables and a Windows PATH. `alhazen new` wrote CRLF
    line endings on Windows (text mode); it now writes the same LF bytes on every
    system. Tests that read UTF-8 files with the system's code page, or wrote
    text-mode files and compared bytes, now say what they mean.


## 3.9.10 - 2026-11-13

### Fixed

- **pypixxlib on VPixx rigs.** pypixxlib is not on PyPI, so no `uv.lock` can
  carry it and `uv sync --locked` builds an environment without it (and takes it
  out of one that had it). On a rig the Measure rig's Reward connection then
  failed with "pypixxlib is not installed … (docs/eye-tracker.md says how)".
  - The reward gate, its Measure rig connection check and the DATAPixx3 sync
    lines now give the same message as the tracker: the environment that failed
    the import, the Software Tools archive found on the machine, and the exact
    `pip` and `uv pip install --python` commands (`devices/vpixx.py`,
    `pypixxlib_missing_message`).
  - Experiment copies the dashboard downloads: after `uv sync --locked`, on a
    machine with VPixx's Software Tools, pypixxlib is installed into the copy's
    `.venv` from that archive. A failure goes to the build log and does not stop
    the download.
  - The PsychoPy install hint is now `uv sync --locked --inexact`, which keeps
    pypixxlib; the README says to sync a rig's clone with `uv sync --inexact`.


## 3.9.9 - 2026-11-11

### Fixed

- **Measure rig on Windows no longer fails with "Access is denied" on
  `measure-status.json.tmp`.** The dashboard reads a measurement's status
  file while the measurement rewrites it; on Windows a rename onto a file
  another process has open fails (WinError 5). `replace_atomically` now
  retries the rename for about two seconds on Windows, and a status-file
  write that still fails is logged instead of ending the measurement (the
  status file only feeds the dashboard's view; the report is saved
  separately). Every other atomically rewritten file (participants, training
  state, machine rigs) gets the same retry.


## 3.9.8 - 2026-11-06

### Changed

- The light theme of the Experiment Platform (standalone and Mana) and the dashboard,
  including the live monitor, is near-white instead of warm beige: paper `#fafaf9`
  (was `#fbf9f5`), white cards and fields, and neutral greys for the sidebar, hover,
  instrument pane, media and borders. Text, the oxblood accent, status colours and the
  dark theme are unchanged; every text and edge pair still meets the contrast floors
  in `tests/js/workspace.test.mjs`.


## 3.9.7 - 2026-11-06

### Security

- Saved upload credentials (the Servers page's password, private key and key passphrase)
  are no longer written to `upload_servers.json` in clear. Each is sealed with AES-256-GCM
  (a fresh nonce per value, bound to its server and field) under a 256-bit key kept by the
  operating system's credential store through `keyring`: the macOS Keychain, the Windows
  Credential Manager, or a Secret Service keyring on Linux. Plain-file keyring backends do
  not count. A computer with no such store saves no credentials; the page says so and the
  password is typed at each login, which is never stored. A file written by an earlier
  alhazen is rewritten sealed the first time it is read, or without its credentials when
  there is no store. New dependencies: `keyring>=24` and `cryptography>=42` (already
  installed through paramiko).
- A server edited to log in somewhere else (another protocol, host, port or login user)
  drops every saved credential the edit does not type again, on the dashboard and on the
  platform's Account page, so a saved password is never sent to a host it was not saved
  for. Edits to the name or the remote base path keep them, as before.
- The platform's `secret.key` is created owner-only (0600) from its first byte instead of
  being narrowed after it is written, and an existing one others can read is narrowed when
  read. `ALHAZEN_STORE_SECRET_FILE` keeps the key outside the store folder, so a backup of
  the databases alone opens nothing.
- The dashboard's `server.json`, which holds the page address with its token while the
  dashboard runs, is written owner-only (0600).


## 3.9.6 - 2026-11-03

### Added

- `eyetracker.monocular: true` tracks one eye, `eyetracker.eye` (left or right), end to
  end, on the EyeLink and the TRACKPixx3. The EyeLink's Host PC is sent
  `binocular_enabled = NO` and `active_eye = LEFT|RIGHT` over the link at set-up and
  before every calibration, and a trial whose recording reports another eye is refused.
  The TRACKPixx3 calibrates only that eye (VPixx's `eyeToVerify` 1 or 2 instead of 3), so
  the other eye can no longer hold up a target; the eye line, camera circle and fitted
  errors follow that eye, and every trial writes `CALIBRATED_EYE <eye>`, which
  `read_run` and `read_run_binocular` use to refuse the uncalibrated eye. Off by default:
  binocular rigs behave exactly as before. On the EyeLink, `eye` is now accepted with
  `monocular: true` (it was refused on that backend). docs/eye-tracker.md, "Tracking one
  eye". Not yet tested on either tracker.


## 3.9.5 - 2026-11-02

### Fixed

- AI-drafted experiments (New and Fork on a standalone platform) are reviewed as a whole
  before they are saved. Static contracts, run on every host without executing anything,
  catch imports between generated files that do not resolve, alhazen names that do not
  exist, simulated devices whose methods alhazen cannot call (a response device's
  `poll(self)` written as `poll(self, ctx)`, the 3.9.4 live draft's simulate failure) and
  overridden `Task` methods with other arguments. Where the host has a process sandbox
  (bubblewrap, or Linux user namespaces) that passes a self-test, the draft's own tests and
  a headless simulated session also run inside it, without network, home directory, store
  or the server's environment. Failures go back to the model in at most two repairs; a
  draft that still fails is not saved. Forks are not blamed for what the listing already
  fails. The response's `checks` and the revision message state what ran; on macOS and
  Windows only the static checks run, and the draft says so. A simulated session must
  complete at least one trial: a session whose every attempt aborts fails the check.
- The whole-draft deadline is 2,400 s (was 1,800 s) so the review and its repairs fit; a
  reverse proxy in front of a standalone host must allow that long.
- A plan or batch answer that is not accepted (a path the rules refuse; not the JSON asked
  for, other files, a Python file that does not parse or names an unknown parameter
  section) is asked for once more with the reason, instead of ending the draft. A plan cut
  off at the output limit (8,000 tokens was too little for a real plan) is asked once more
  with more room; the first plan request now gets 12,000 tokens.
- Prompts state, from alhazen's own signatures, how alhazen calls an experiment's
  simulated devices and task methods, and that tests of rounded record values keep a
  tolerance that includes the rounding.

## 3.9.4 - 2026-11-02

### Fixed

- Standalone AI drafts no longer serialize an entire experiment into one model reply.
  New starts with the deterministic `alhazen new` scaffold; a bounded manifest plans
  experiment-specific files, which are written in separate requests. Fork applies the
  same staged change pipeline. Cut-off batches split and retry down to one file; a file
  that still cannot fit is refused, with no partial experiment saved.
- Keep generated documentation and tests proportionate; preserve attached originals and
  all final bundle safeguards. Bound the complete draft's request, token and time use.
  The synchronous New and Fork dialogs explain the waiting state and atomic save.
- Generated Python is parsed as each file arrives and literal parameter `section(...)`
  names are checked against alhazen's closed list, which the prompt now states; a bad
  file stops the draft early instead of saving a project that cannot be imported.
- Provider reads are bounded by the remaining whole-request time, not only an idle timer.

## 3.9.3 - 2026-11-02

### Fixed
- Standalone AI New and Fork use model-aware generation output budgets and long-request streaming where required, rather than a fixed 16,384-token ceiling for complete experiments.
- A draft stopped at a model output limit is refused with an explicit cut-off message before parsing or saving, including a response whose partial JSON happens to be complete. Refusals also save nothing.
- Complete JSON draft/change objects may have surrounding prose or Markdown fences; file/path/byte/count and attached-source safeguards remain unchanged. Prompts request compact, complete files and one JSON object only.

## 3.9.2 - 2026-11-02

### Fixed
- Photos and files can be attached to every AI request on the Experiment Platform: New, Change and Fork on Mana; New, Fork and support chat on standalone hosts. One Attach control also accepts drops and pasted images, shows removable file chips and refuses more than ten files or files larger than 20 MiB.
- Standalone AI endpoints enforce bounded multipart attachments with legacy JSON compatibility. Supported providers receive validated image previews and bounded text excerpts; draft copies keep the original files at explicit, safe stimulus paths. Unsupported image models are labelled. Keys never leave the server.
- Portable bundle binary ceilings now match request attachments (20 MiB per file, 200 MiB per bundle), so successful experiment drafts remain self-contained rather than silently losing an attached photograph.

## 3.9.1 - 2026-11-01

### Fixed
- Live trial results no longer read planned key mappings such as `competing_key`, `target_key`, `present_key` or `absent_key` as subject responses. Arbitrary `_key` suffix guessing is removed. The runner excludes initial plan/condition columns and reads canonical response columns, response-phase `key_record_key` fields and explicitly declared `TrialPlan.response_fields` only.
- Custom response phases declare their additional report columns with `TrialPlan(response_fields=("detect_key",))`. Standalone `trial_result` and `match_choice` accept `response_fields` and `planned_fields` keyword arguments for the same provenance contract.

## 3.9.0 - 2026-11-01

### Added
- Task-defined live Trial view choices and a persistent recorded-result strip,
  with readable response labels beside unchanged raw keys. Keyboard, typed and
  saccade reports share one optional API.
- Shape colour, phase visibility and true-size `Text` stimuli; reusable dva
  helpers for fixation marks, arrows, corner marks, grating outlines, annuli,
  letter grids, seeded dot samples and probe boxes.
- Planned-frame filmstrips and marked streams, phase-event highlighting, and
  non-blocking, rate-limited live adjustment values with grouped final history.
- Optional true logarithmic x axes on numeric grouped-mean panels, and explicit
  binary `value` columns on grouped-rate panels (Wilson 95% intervals).

### Changed
- Keyboard rigs hide eye-tracker-only chrome and omit only automatic gaze panels;
  task-declared panels and tracker-required run validation are preserved.
- All new trial metadata is optional. Display-frame publication uses a bounded
  handoff with JSON serialization confined to the monitor child, never the loop.

## 3.8.15 - 2026-11-01

### Changed
- **PsychoPy is a core dependency.** `pip install alhazen-vision`, `uv sync --locked` in alhazen
  and in every experiment that pins 3.8.15 or later now install PsychoPy, so Demo, Run, Test and
  Measure rig no longer stop with "has no PsychoPy" in an environment built without the extra.
  The requirement is `psychopy>=2026.2.4` (the first PsychoPy without wxPython, which has no
  Linux wheels on PyPI; `uv.lock` resolves 2026.2.5) on the Pythons PsychoPy installs on:
  3.10 to 3.12, and 3.10 to 3.11 on Windows, where it needs pyWinhook. Outside them alhazen
  installs without it and opening a window says which Python it is and to choose another
  interpreter. Everything that uses PsychoPy still imports it lazily: importing alhazen, the
  platform server, analysis and the headless test suite never start it.
- **The `psychopy` extra is kept as an alias.** It names the same requirement, so
  `alhazen-vision[psychopy]`, the experiments' own `psychopy` extras and `--extra psychopy`
  keep working and add nothing.
- **Missing-PsychoPy guidance.** The error a launch prints and the dashboard's launch-footer
  warning no longer say to install an extra: an environment without PsychoPy was built for an
  older alhazen, so they name the interpreter and its alhazen and say to update it
  (`uv sync --locked` in a project pinning 3.8.15 or later, or
  `pip install --upgrade "alhazen-vision"`) or choose another interpreter in Project settings.
  The platform's Run tab shows `uv sync --locked` for copies pinned to 3.8.15 or later and keeps
  `--extra psychopy` for earlier pins.

### Fixed
- **The "has no PsychoPy" warning outlived the fix.** The dashboard recorded whether a project's
  interpreter had PsychoPy only when the project was registered, so an environment updated
  afterwards kept the warning until Project settings was saved again. Each time the dashboard
  starts it now asks every project recorded without PsychoPy again
  (`Workspace.recheck_psychopy`, in the background) and keeps the new answer.

## 3.8.14 - 2026-11-01

### Added
- **Account page on the dashboard.** An *Account* entry after Servers in the sidebar
  (`?view=account`) shows, read only, the account behind the library: the connection (platform,
  address, kind, connected / cannot be reached / signed out / token expired, last synced), the
  account (name, username, email, account id, created, role where there is one), this machine
  as the account knows it (name, id, its token's name and last use), and what the account holds
  by name: upload servers (protocol, host, default), AI providers, GitHub tokens, rig configs,
  copies and listings. Each section has one *Change on the platform* link to the platform page
  where it is changed (`?ehv=account&ehtab=profile|ai|github|servers`, `?ehv=machines`,
  `?ehv=mine`), opened in a new tab. Without a library the page says so and how to connect one.
  The Servers page stays editable.
- **`GET /api/account/summary` on the platform.** Names only, never a password, key or token:
  built from an explicit list of fields (`account_summary.py`) and cleaned again on the dashboard.
  Only the account's own machines read it (a machine token, or the local platform's token); a
  browser session is refused (403), a missing or revoked token too (401). A platform without it
  (older than 3.8.14) is said plainly on the page.
- **Section anchors on the platform's Account page.** Profile, AI providers, GitHub tokens and
  Upload servers carry ids (`eh-account-<section>`) and the page scrolls to the one the address
  names (`ehtab`).

## 3.8.13 - 2026-11-01

### Added
- **Upload servers on the account.** The Experiment Platform's Account page (local and server
  hosts) has an *Upload servers* section: named servers with a protocol (SFTP, rsync over SSH, or
  a folder on the machine), host, port, remote base path, login user and, for SFTP, a password, a
  private key and its passphrase; one is the default. Credentials are write-only on the page (it
  shows only that one is saved; an edit without retyping keeps it, *Clear it* removes it), sealed
  at rest under the store's secret like AI keys and GitHub tokens, and sent only to the person's
  own machines (a machine token, or the local host's token). New routes `GET/PUT/DELETE
  /api/upload-servers...` (design.md Appendix A); each change names the revision it was made from
  and a stale one is refused (409).
- **Servers page on the dashboard.** A *Servers* entry beside Experiments and Rigs
  (`?view=servers`) lists the upload servers with the same fields, *Add a server*, *Edit*, *Make
  default*, *Delete* (asked in place) and *Test connection* (logs in with the saved credentials
  and checks the remote base path; a new host key or a second factor is asked in place). With a
  library connected they sync both ways with the account, like rig configs: revision checks, a
  conflict shown with both versions and *Keep this machine's* / *Keep the account's*, deletions
  carried as tombstones, offline work on the local copy (`upload_servers.json` in the dashboard's
  state folder, mode 0600). A platform without upload servers (Mana's library, an older alhazen)
  leaves them on the machine. The upload settings of earlier versions (`upload.json`) become the
  first server.
- **SFTP logs in with saved credentials.** The saved private key first, then agent and `~/.ssh`
  keys, then the saved password for the host's password question; only what they do not answer
  (a second factor) is asked on the page. A refused saved password says so and where to change
  it.

### Changed
- **Uploads start from the Data page only.** Tick sessions (*Select all shown* takes every run the
  filters show, *Select none* clears), choose the server (the default preselected) and *Upload*:
  preview, *Upload now*, progress and each session's result, with receipts as before (now naming
  the server). The run table has an *Upload* column marking each session's latest receipt. With
  no server set up, the bar says so and links to the Servers page. The Run page's upload card and
  History's upload bar and checkboxes are removed; History keeps each session's upload state in
  its *Upload* column (formerly *Archive*).

## 3.8.12 - 2026-11-01

### Fixed
- **Psychophysics thumbnails on every host.** Campbell & Robson contrast sensitivity, Hiris & Blake
  motion aftereffect and Anstis & Cavanagh minimum motion resolve to their distinctive experiment
  emblems even when a standalone catalogue import uses the generic `fixation` art default. Direct
  listings, private copies and republished copies use the same mapping. Scientific guides, source
  bundles, visibility and execution are unchanged.

## 3.8.11 - 2026-11-01

### Added
- **Portable experiment guides.** `docs/guide-overlay.json` carries task drawings and timelines with a standalone experiment. Import and refresh resolve it against that exact source bundle; stale external overlays are never silently rebound.
- **Experiment Platform guides: honest gratings.** A guide's `grating` can now say what the
  experiment draws: `waveform: sine`, a `gaussian` (with `sigma`) or `raised_cosine` (with `ramp`)
  window, `phase`, a mean `luminance`, chromatic `colors` and a `drift` direction that the reader
  draws normal to the stripes. Sine carriers and windows are drawn within about 1% of the analytic
  profile; the figure description says the waveform, stripe tilt, window and drift in words. All
  fields are optional: a grating without them is still the square-wave schematic. `orientation`
  keeps its meaning (wave vector, degrees counter-clockwise from rightward), now documented, with
  PsychoPy's clockwise `ori` mapping to `-ori`.
- **Experiment Platform guides: detail insets.** A stimulus diagram can carry up to two `insets`, each
  redrawing a window of the same scene larger below the full drawing with its magnification and
  scale bar, so a stimulus too small to see at display scale stays to scale and readable.
- **Experiment Platform: identity marks** `contrast`, `motion-aftereffect`, `minimum-motion` and
  `equiluminance`, chosen with a listing's `art` field.

- **Experiment Platform: unlisted classics.** A collection folder whose `docs/listing.json` says
  `"listed": false` stays in the repository but is no longer listed: `alhazen platform classics`
  (and the sync `serve` runs at start) skips it and takes an earlier listing of it off Browse,
  keeping its versions so copies people made keep working, and reports both. Expanding a
  `[[collection]]` without `folders` and `refresh --all-folders` skip unlisted folders too; a
  folder named explicitly is still refreshed.
- **Experiment Platform: run things on your machines from the page.** `alhazen machine agent`
  runs on a rig with its library connection's machine token, asks the platform every few seconds
  for that machine's jobs and does them: open the dashboard, run a copy from your library (the
  dashboard's own download and `uv sync --locked`, then its Run page with the chosen rig config;
  you start the session at the rig) and shut the dashboard down (refused while a session runs). A
  fixed list of jobs, never commands; a machine's token fetches only its own machine's jobs; jobs
  expire, bodies and rates are bounded. The Machines page shows each machine's agent with *Open
  dashboard*, *Shut down* and how to start the agent; each library copy has *Run on…*, listing your
  machines (online first) with the rig configs each syncs, and its Run tab follows every run.
  `alhazen machine start-at-login` writes a launchd agent, a systemd user unit or a Windows logon
  task and prints the command that turns it on (`--apply` runs it). Both `platform serve` and
  `platform local`; Mana keeps Mana Terminal. Routes `GET /api/machines/runner`,
  `POST /api/machines/<machine>/jobs`, `DELETE /api/machines/jobs/<job>`,
  `POST /api/machines/agent/poll`, `POST /api/machines/agent/jobs/<job>`; capability
  `machineRunner`.
- **Dashboard: rename this machine.** The Rigs page names the machine at the top with a pencil
  beside it (Enter saves, Escape puts the name back). The name is kept in the state folder and
  sent with the next sync, where it renames the machine's row on the platform; a rename on the
  platform's Machines page reaches the dashboard the same way. The latest rename wins, and
  pairing again with a new token keeps the current name. On Mana (and older platforms) the name
  stays the dashboard's. `POST /api/machine-rigs/machine-name`; the sync sends `name` and a
  standalone platform answers with the machine row (`machine: {id, name, namedAt}`).
- **Experiment Platform: Delete experiment.** A page of yours that is not on the marketplace
  can be deleted from My experiments: the confirmation lists what goes (the page, its versions
  and documentation) and what stays (your copies unless you tick them, copies other people
  made, folders on your machines). A page on the marketplace is taken off first. Capability
  `deleteExperiment` (local and server).
- **Experiment Platform: saved GitHub tokens.** Adding an experiment from a private repository
  offers *Remember this token* (on by default): the token is stored encrypted on the server
  (`<store>/tokens.sqlite3`, sealed under the same `secret.key` as AI provider keys, per person
  and repository), so *Check for updates* and adding another folder of the repository no longer
  ask for it. The listing's Source row says whether a token is saved, with *Replace* and
  *Forget*; Account lists saved tokens with *Forget*. A token GitHub refuses, or one the server
  can no longer read (`secret.key` missing), asks for the token again (`TokenNeeded`). No
  answer, listing or log carries a token. `GET`/`PUT`/`DELETE /api/github-tokens/...`,
  capability `githubTokens`.
- **Experiment Platform: Add experiment puts it in your library.** Adding from GitHub or a zip
  also makes your copy of the new listing in the same request, so a connected rig's dashboard
  lists it at once. Adding again never makes a second copy; when a new version is found, a copy
  you have not changed moves to it, and one with changes of your own is left as it is.
- **Experiment Platform: self-service accounts.** A server with `open_signup = true` (the
  default `server-init` now writes) lets people create their own account from the sign-in
  card and land signed in. Signed-in people have an Account page (their name in the top
  bar): profile (name, email, affiliation), password change (every other session ends,
  theirs continues) and their sessions. `POST /api/signup` and the `/api/account` routes;
  the `accounts.sqlite3` of an older server gains the profile columns in place. Home and
  Browse are open to everyone by default (`public_catalogue = true`); an account is needed
  to keep copies, publish, run and use AI.
- **Experiment Platform: the classics.** `alhazen platform classics` clones (or fetches) the
  alhazen-experiments collection into the store and lists every `classics/` folder under
  the publisher *Alhazen Classics*; a `[classics]` table in the server configuration runs
  the same sync when `serve` starts.
- **Experiment Platform: AI providers.** Each account keeps API keys for Anthropic, OpenAI
  and Google (Account > AI providers), checked with the provider when saved and stored
  encrypted under a per-store secret. The keys power *Ask AI*, a support chat in a side
  panel of the platform page, and *New experiment with AI*, which drafts a complete
  experiment from a brief and saves it as a private copy. The system prompts carry a
  reference on writing alhazen experiments distilled from the classics and the lab's own
  experiments (`experiment_platform/ai/knowledge/experiment-anatomy.md`).
- **Dashboard: Ask AI.** The rig's dashboard has the same support chat in its top bar,
  relayed to the connected library's platform with the machine token, so the owner's key
  never reaches the rig.
- `docs/experiment-platform/accounts-and-ai.md`: the design record of all of the above.
- **Experiment Platform: Add experiment.** My experiments has *Add experiment*: a signed-in
  person adds an alhazen experiment of their own from a GitHub repository (address, optional
  branch, tag or commit and folder; a token for a private repository, used for that one
  download and never stored) or from a zip of its folder. It is checked (a pyproject.toml and
  a run.py naming alhazen; a collection is told which folder to name), read without running
  anything, and listed for its owner only until they publish it. Adding the same repository
  and folder, or the same folder name, again adds a version to that listing instead of a
  second one; a GitHub-sourced listing has *Check for updates* on its page. Routes `POST
  /api/experiments/github`, `POST /api/experiments/upload`, `POST
  /api/catalogue/<pub>/<exp>/refresh`. Not on the Mana host yet.
- **Experiment Platform: Fork with AI on the standalone hosts.** An experiment's page has
  *Fork with AI* under *Add to library*: describe the change and the person's own AI provider
  key changes a copy of it (the model returns only the files to write and delete; the result
  is checked like an upload and saved as the copy's second revision, `POST /api/ai/forks`).
  Without an account or a key the dialog says which is missing. Mana keeps its own Fork with AI.

### Changed
- **Experiment Platform guides: readability.** Callout badges of neighbouring small shapes no longer
  overprint; timeline event names, track labels and outcomes carry a halo so branch lines behind
  them never cut through the text; the trial's end outcome gets room for its full name before the
  inter-trial interval.
- **Experiment Platform guides: labels off the stimulus.** Callout badges and measurement labels now
  keep off stimulus shapes and glyphs (a digit, a colour word, a letter array) and stay inside the
  panel; a timeline whose last label is longer than its phase grows to fit it; long undocumented
  parameter keys wrap on a phone instead of widening the page.
- **Experiment Platform guides: panel labels and timeline scale.** Annotation text near a panel edge
  stays inside the panel instead of being clipped (stimulus text never moves); a long parameter value
  (a list of levels) wraps inside its chip on a phone; a timeline may grow by up to 30% (never past
  1100 px) so short timed phases are drawn to scale rather than marked "not to scale".
- **Experiment Platform: My experiments shows one row per experiment.** Each of your
  experiments says where it lives: its page (only you, shared, on the marketplace) and
  whether it is in your library, with Add to library, Open copy, Remove from library, Publish
  and Delete on the row. Copies of other people's experiments and copies whose page is gone
  are listed below and say so. Removing a copy keeps its page; adding it to the library again
  from the row stays on the list.
- **Experiment Platform: uploads name no host.** A dashboard's upload sends no machine or host
  name; the platform names the machine from the token's machine record (the name its owner gave
  it) and keeps it on the copy only. Publish never writes a machine's name or the upload key into
  a listing's `source`, and listings written before are shown to others without them.
- **Experiment Platform: an upload does not change a shared or published listing.** The revision
  and the version are recorded, but the listing keeps the version its owner published until they
  publish again on the platform; the answer is `status: "uploaded"` and the dashboard says
  *Uploaded vX; publish to update*. A private listing still moves to every upload.
- **Experiment Platform: Add from GitHub is bounded.** At most two fetches run at once, each person
  starts at most ten in ten minutes, a repository GitHub says is over 2 GB is not fetched, and a
  fetch passing 512 MB on disk is stopped; too many is a 429 (`Busy`) with when to try again.
- **Experiment Platform: secrets are left out everywhere files arrive.** An Add experiment zip, a
  revision upload and a *Fork with AI* change drop credentials, private keys and session data
  (`bundles.withhold`) and say which (`withheld`); an AI change keeps the base files' executable
  flag.
- **Rigs: a config in use keeps its name.** Renaming a config the Rigs page is measuring, or one a
  session runs on, is refused with the reason; a rename from the platform waits for the next sync
  after the config is free. Deleting checks for a measurement under the same lock as the delete,
  and the machine-token database upgrades under its write lock.
- **The theme switch is an icon.** The platform's top bar shows a sun or a moon instead of
  the words Light and Dark, and the dashboard's Auto / Light / Dark switch shows a screen, a
  sun and a moon; each button keeps its name for screen readers and on hover.
- **Experiment Platform: copies show who made a revision.** A revision drafted with AI reads
  *AI* in a copy's Changes, no longer *You*.

- **Experiment Platform: a machine is one row.** On a standalone host a machine is no longer a
  token: it has the name you chose (rename it with the pencil) and one or more tokens (*New
  token* on its row). A dashboard that syncs its rig configs with a token is bound to that
  token's machine (`rig_bindings` in `machines.sqlite3`), so its configs, from every state
  folder, its reports and whether its dashboard is open show on that one row whatever the token
  or the computer are called; label matching remains only for dashboards synced before this.
  A fresh token used by a dashboard already known joins its machine (re-pairing keeps the row);
  a token used on two computers keeps both under its machine and the page says so, naming them;
  a revoked token keeps its machine, which then says it has no live token. A dashboard
  shown apart before merges into its token's row at its next sync. `PUT /api/machines/<id>`
  renames; `POST /api/machines` takes `machine` to add a token to one.
- **Dashboard: rig syncs name the computer.** Each sync sends `host`, an opaque salted hash of
  the OS machine id, so the platform can tell a token used on two computers from one computer
  with two state folders.
- **Dashboard: where each experiment is.** With a library connected, every registered
  experiment carries its place in the library: *Only on this machine*, *In your library*
  (a private copy, or listed for you only), *Shared* or *Published* (on the marketplace). An
  icon beside its title in the sidebar, a mark on its Experiments-page row (a link to the
  listing on the platform) and a Platform block on its General page. Read from the copies
  the platform lists: a downloaded copy by the marker in its folder, an uploaded one by its
  key.
- **Dashboard: Upload to my account.** An experiment only on this machine can be uploaded
  to the connected library (Upload on its row, or the General page): its last commit by
  default, its files with uncommitted changes only when you choose that, a folder outside
  git as it is. Credentials (`.env`, keys), session data (`data/`, `data-*/`),
  environments and caches are left out and the page says so. The platform keeps it as your
  copy and a private listing with its methods and README; uploading the same experiment
  again adds a version to the same listing (`1.2.0`, then `1.2.0+2` when the files changed
  but the version did not), and a listing you shared or published keeps its access.
  Publishing stays on the platform (*Publish to the marketplace*). `POST /api/uploads` (a
  machine token or a signed-in session; size bounded by `max_upload_mb`) on `platform
  serve` and `platform local`; `GET /api/forks` now says the platform takes uploads
  (`library`) and gives each listed copy's `listing` (key, visibility, version). Mana's
  library service does not take uploads yet: the dashboard says *Not available with this
  library* there.
- **Platform pages:** a copy uploaded from a dashboard reads *Uploaded from <machine>*,
  and its listing's Source names the machine, the commit and whether uncommitted changes
  were included.
- **Dashboard: measure a rig config on the Rigs page.** Each rig config has **Measure**: the
  latest result per measurement (with a later attempt that gave none, what it bears on, and a
  note when the config has changed since), the checklist of alhazen's own measurements with
  **Start** and **Stop**, and the history. It runs measure mode on the config's own file with
  the dashboard's alhazen and no experiment; never beside a session. Prompts and arming stay at
  the rig.
- **Rig measurements are kept with the rig config.** Every Measure rig report, from the Rigs
  page or an experiment's Run page, is copied into `<config folder>/measurements/` with where it
  came from, the config revision and file hash it was taken on, and what was applied to the
  config (a stored reward calibration; a gamma applied with **Apply gamma**, which keeps the one
  it replaces). The experiment's own copy under its data root stays. The Run page's checklist
  shows what each measurement last said on the chosen config. See docs/measure-rig.md.
- `alhazen run --mode measure --measure-out DIR` writes the report into `DIR`.
- Measurement jobs say what they bear on (`MeasurementJob.affects`, in the catalog).
- **Experiment Platform: latest measurements per rig config.** The dashboard sends the latest
  result per measurement with each config's calibration; the platform shows it read only,
  bounded to 32 KiB.

### Fixed
- **Dashboard and platform: a config renamed on both sides.** A rename on the dashboard was lost
  when the platform had changed the same config before the next sync; now the platform's text
  is taken and the latest rename wins.
- **Experiment Platform: uploading again after removing the copy.** A dashboard upload whose
  library copy had been removed made a second private page; it now updates the page it made
  and brings the copy back.

## 3.8.10 - 2026-10-23

### Fixed
- **Experiment Platform: the My experiments count.** The number beside *My experiments* in the top
  bar counted only your copies. It now counts everything that page lists: your listings not on
  the marketplace, listings shared with you, your listings on the marketplace, and your copies.

## 3.8.9 - 2026-10-22

### Changed
- **Experiment Platform: actions on your own listings.** A listing you publish no longer offers
  *Add to library*. Without a copy: Run on a machine and Change with Mana (each makes the copy
  first), and Make a copy. With a copy: Open my copy, Duplicate, Duplicate with Mana. Other
  people's listings keep Add to library and Fork with AI.
- **My experiments: copies under their listing.** A copy of a listing shown in My experiments sits
  under it; the remaining copies are listed as Other copies.

## 3.8.8 - 2026-10-22

### Changed
- **Mana: experiment docs are stored once in Firebase Storage.** Methods, readme, tasks and the
  task and parameter guides of each listing were long texts in the workspace tree, copied again
  into private listings and each copy's snapshot. Texts over 1024 characters now live in Storage,
  content-addressed by sha256, with a small pointer in the tree; a copy points at the same object.
  Listings shared with specific people keep their texts inline. Older records still read.

## 3.8.7 - 2026-10-22

### Changed
- **Dark theme is near-black, not warm brown.** The dark palette of the Experiment Platform, the
  experiment dashboard and the live monitor now uses neutral near-black surfaces (paper `#0c0c0e`,
  surfaces `#141416` to `#27272b`, hairlines `#2e2e33`, ink `#ececef`, muted `#a1a1aa`) instead of the
  brown-tinted ones. Accents, state colours, the light theme and stimulus colours are unchanged.

## 3.8.6 - 2026-10-21

### Added
- **Experiment Platform: Publish to the marketplace.** A listing only you (or people you chose)
  can see has a Publish button on its My experiments row and a *Publish to the marketplace* link
  on its listing sheet, with a confirmation that says who will be able to read and fork it.

### Fixed
- **Mana: moving a listing in or out of the marketplace keeps its figure records and guide
  descriptor.** They were left behind (hub to private) or deleted (private to hub).

## 3.8.5 - 2026-10-21

### Fixed
- **Experiment Platform: Browse shows only the marketplace.** Browse listed every listing the
  viewer could see, so a publisher's private and shared-with-people listings sat among the public
  ones on their own Browse page. Browse now shows public listings only, for everyone; private and
  shared listings stay in My experiments. The "Visible to" filter is gone with them.

## 3.8.4 - 2026-10-21

### Fixed
- **`alhazen` commands where no home directory can be determined.** The machine-rig command
  looked up the default state folder when the module was imported, so on a machine (or CI
  runner) with no resolvable home directory every `alhazen` command failed with "Could not
  determine home directory", including `validate`. It is now resolved when the command runs.
- **Library page: a background refresh is no longer missed.** The workspace library took its
  "refreshing" snapshot after starting the background read, so a fast read could finish first
  and the page reported a stale list or swallowed a failed read. The snapshot is now taken
  before the read starts.

### Changed
- Development only: `platform-web/test/gen_rigsync_cases.py` formatted to the line limit (the
  generated cases are byte-identical) and four type errors in `workspace.py` fixed, so `ruff`
  and `mypy` pass in CI again.

## 3.8.3 - 2026-10-21

### Changed
- **Experiment Platform (Mana): waiting for Mana Terminal is shown.** While Run on my machine, Open
  dashboard or Shut down waits for your confirmation in Mana Terminal, the machine row and the run
  say "Waiting for confirmation in Mana Terminal" (the request is in the tooltip) instead of
  Starting or Shutting down. The prompts and dialogs say where to answer. Platform only: the
  dashboard and the experiments are unchanged.

## 3.8.2 - 2026-10-21

### Changed
- **Dashboard: the sidebar opens and closes when you say so.** A toggle beside the logo opens
  the sidebar (labels, 248 px) or closes it to an icon rail (64 px), and the dashboard remembers
  the choice. The window's width no longer decides it and the closed rail no longer opens on
  hover; until you choose, it starts open on windows 1500 px and wider, closed otherwise, as
  before. Phones keep the band above the page. Closed-rail icons have their page names as
  tooltips.

### Fixed
- **Dashboard: long experiment names in the sidebar** wrap instead of running off the
  "Running ·" pill or under the experiment's running lamp.

## 3.8.1 - 2026-10-21

### Fixed
- **Dashboard: the duration estimate refused a chosen rig config.** Once a machine had a rig
  config, the Run page sent its id with the estimate request as it does with Launch, and the
  estimate rejected the field (`1 validation error for EstimateRequest rig_config Extra inputs
  are not permitted`, alhazen 3.6.0 to 3.8.0). The estimate now takes `rig_config` and resolves
  the same config the session would run on. The "no rig config yet" message points to the Rigs
  page instead of an experiment's General page.

## 3.8.0 - 2026-10-21

### Changed
- **Dashboard: rig configs have their own page.** This machine's rig configs live on **Rigs**, in the
  sidebar beside Experiments (`?view=rigs`), shared by every experiment instead of shown inside each
  experiment's General page. The page has everything the General panel had (list, Add a config with
  every registered experiment's rigs and the shared rigs as starting points, Edit, Rename, Make
  default, Delete, History, Sync now, connection and migration notes). General keeps its notes and
  people with one line linking to Rigs; the Run page's **Edit this config** opens that config's
  editor on Rigs, and its notes about a config that doesn't load point there. Placement only: rig
  storage, validation, sync and the Run page's per-session choice are unchanged.
- **Experiment Platform: rig configs belong to the machine.** My machines (Machines on standalone
  hosts) is one list of machines; each row shows its rig configs in one line and has **Configure**,
  which opens the machine's configs in a window: the list with the default and each config's state,
  the editor (settings and YAML, save, refusals, conflicts, make default, delete) and adding a
  config, all in place. Machines are matched to their synced records by label; a paired machine
  whose dashboard never synced says so and offers Open dashboard. The window is in the address
  (Back closes it); the old `?ehv=machines&ehid=…&ehtab=…` editor links open it.

### Added
- **Experiment Platform (Mana): Shut down a dashboard.** Each machine row shows its dashboard's last
  known state (starting, open since, closed), and **Shut down** stops Mana's dashboard there from
  the platform (refused while a session runs) and marks the runs still open on that machine closed.
  Runs, a copy's Run tab and Last run show dashboard jobs as Open or Closed, and the dashboard
  address only while open.

## 3.7.2 - 2026-10-21

- **Experiment Platform on Mana: bundle files in Storage.** A bundle's files (source and
  stimulus images) are kept in Firebase Storage and only its metadata stays in the Mana
  workspace, which every device loads when it opens Mana; bundles there had made the owner's
  workspace too large to open on a phone. Public bundles sit under the hub's `bundles` storage
  grant, private ones (copies, non-public listings) in their owner's own Storage. Older bundles
  are still read, and move to Storage whenever they are copied, moved or published. Design:
  `docs/experiment-platform/design.md`, section 5a (*Bundle files are in Firebase Storage*).

## 3.7.1 - 2026-10-21

- **Open dashboard on a machine (Mana).** My machines has an *Open dashboard* button on each
  paired machine with a terminal window open: Mana opens its alhazen dashboard there without
  going through an experiment. The dashboard lists the experiments set up on that machine and
  the person's whole library. An already running dashboard is only brought up in the browser;
  otherwise alhazen's newest release is installed into a small environment of its own
  (`mana-experiments/.alhazen-dashboard`). Dashboard jobs appear with runs and are closed when
  the dashboard reports. Design: docs/experiment-platform/design.md section 8.

## 3.7.0 - 2026-10-21

- **Who can see an experiment (platform, server side).** A listing carries `access`:
  Only you (`private`), Specific people (`people`, account ids) or Everyone (`public`; a
  listing from before has no `access` and stays public). A principal who may not see a
  listing gets 404 for it, its documentation, its versions' files and archives, and
  copying it; copies made earlier stay theirs. Only the publisher changes it
  (`PUT /api/catalogue/<pub>/<exp>/access`, the publish form's optional `access`, or
  `alhazen platform access` for operators); people are existing, enabled accounts, found
  with `GET /api/people?q=` (at most 10, signed in only) and named with `?uids=`. Session
  capability `shareWithPeople` (server true, local false). A refresh keeps an existing
  listing's access; a new one takes `--visibility`/`--people` (default public).
  `alhazen platform users list` now shows uids. Design: docs/experiment-platform/design.md
  section 5a.

- **Who can see an experiment (web app and Mana).** Listings that are not public carry a badge
  (Only you, Shared, Shared with you); the publisher's sheet shows who can see it with a
  Change button (Access dialog with a people picker); publishing a copy asks who can see it
  first; My experiments shows Not on the marketplace, Shared with you and a collapsed On the
  marketplace list; Browse has a Visible to filter; Home's sections show public listings plus
  Shared with you. On Mana, a listing that is not public lives in its publisher's own
  workspace with a read grant per person, because the hub is readable by everyone it is
  shared with.

## 3.6.0 - 2026-10-21

- **Several rig configs per machine, synced with the platform.** A dashboard's machine now
  keeps one or more named rig configs (an EyeLink set-up, a keyboard-only one, a monkey's
  DAQ), one of them the default, instead of one machine rig
  ([Rigs §10](docs/rigs.md#10-in-the-dashboard-this-machines-rig-configs)). The General page's
  **This machine's rig configs** adds one (from a copy, a registered experiment's rig or one of
  alhazen's shared rigs — the only place those are offered now), edits it by section or as
  YAML, renames it (with its gamma and reward files), makes it the default, deletes it (to
  `trash/`) and shows its history. The Run page offers only this machine's configs, the default
  chosen; `?rig=<name>` and `alhazen dashboard --rig-config <name>` open it with another chosen,
  and **Save to <config>** replaces "Save to this machine's rig". A launch names its config
  (`rig_config`); run records carry its id, and event lines are carried per config.
  `alhazen rig init` adds a config (`--default`), `rig list` lists them, `rig show --config`.
- **From 3.5.0.** The machine rig 3.5.0 set up becomes the first config and the default, where
  it is: nothing is moved or rewritten, and a 3.5.0 dashboard on the same state folder keeps
  running exactly that config (and its edits are picked up). The old
  `/api/machine-rig`, `/api/machine-rig/setup|save|check` routes are replaced by
  `/api/machine-rigs*`.
- **Platform: Machines show and edit rig configs.** Over the library connection the dashboard
  syncs its configs with the platform (`GET`/`POST /api/rigs/machine/<id>`, allowed to machine
  tokens); `alhazen platform local` and `serve` keep them in `rigs.sqlite3` and offer owner
  routes (`/api/rigs...`, capability `rigConfigs`), and Mana keeps them in the viewer's own
  space. The machine validates every platform edit as a launch would before taking it and
  refuses one that fails with the reason; every write is compare-and-set on a revision, so a
  change the other side has not seen is never overwritten, and a conflict keeps both versions
  until the person keeps one. A platform without rig configs, an unreachable one or no library
  leaves everything on the machine.

| Decision | Why |
|---|---|
| Configs per machine, chosen per session; shared and experiment rigs only as templates for a new config | Sessions should only offer this machine's set-ups; the old choice at set-up offered rigs of other machines. |
| 3.5.0's machine rig stays in place as the first config | Non-destructive, and an older dashboard on the same folder neither breaks nor silently loses its rig. |
| The machine's files run and work offline; the platform holds a synced copy | No session depends on a server. |
| The machine validates platform edits; refusals carry the reason | Only the machine's alhazen can check a rig as a launch would. |
| Compare-and-set revisions; conflicts keep both versions | Neither side overwrites what it has not seen. |
| A machine is a state folder with a random id | Stable, and no host name ever enters a repository. |

## 3.5.0 - 2026-10-19

- **Dashboard: Shut down.** A Shut down button at the right of the top bar stops the
  server (`POST /api/shutdown`, token required) after an in-place confirmation, for a
  dashboard started in the background where nobody has its terminal. Refused while a
  session runs; a launch arriving during shutdown is refused. The page then shows that
  the dashboard has shut down instead of connection errors.
- **Dashboard: a refused start opens the running one.** `alhazen dashboard` on a
  workspace another server holds now opens that server's page in the browser (unless
  `--no-browser`); the refusal message and exit code 1 are unchanged.
- **`server.json` names the alhazen.** The holder record also carries `alhazen` (the
  version serving) and `shutdown: true`, so a tool can tell which alhazen a running
  dashboard is and stop it.
- **Dashboard: the library shows up by itself.** A connection written while the dashboard
  runs (Mana's kit writing `library.json` after the page loaded, `alhazen library connect`
  in another terminal) is read in the background on the page's next poll; the page polls
  while nothing is connected and follows a background read closely
  (`GET /api/library` → `refreshing`). Any failure of that read is shown, not only the
  platform's own refusals. Before, a page that loaded first stayed on "no library" until
  reloaded.
- **Dashboard: Connect a library.** The Experiments page offers a form for the platform's
  address and a machine token (`POST /api/library/connect`, checked by listing the copies
  before anything is saved); `alhazen library connect` gains `--token` and `--machine`.
- **Dashboard: closing tells the library.** On Shut down or Ctrl+C, after the active run has
  ended, the dashboard sends its library `dashboard-closed` (`POST /api/machines/events`):
  machine, alhazen, start and close times, the run jobs its connection named, and each
  session launched since it started with how it ended and its outcome counts. Bounded to a
  few seconds, never blocks the shutdown, logged in `<state>/library/reports.log`.
- **Platform: machine tokens.** `alhazen platform serve` and `platform local` accept
  `Authorization: Bearer <machine token>` for a rig: made per machine on the new **Machines**
  page (shown once, stored hashed in `<store>/machines.sqlite3`), revocable, refused for a
  disabled account, and good only for the owner's copies (`GET /api/forks`, their own
  revisions' archives) and reports (`POST /api/machines/events`). The page lists each
  machine's reports; a copy's Run tab points to it. design.md Appendix A documents the routes.
- **Shut down is easier to find**: a bordered button with a power mark in the top bar, and
  its confirmation says when the library will be told.
- **One rig per machine in the dashboard.** A dashboard workspace is one
  machine, and every session it launches now runs on that machine's rig: one
  complete file (no `extends`) in the workspace's state folder,
  `<state>/machine-rig/rig-<name>.yaml`, with its gamma and reward calibration
  beside it and every earlier version kept in `history/`. The Run page has no
  Rig menu and experiment pages list no rigs; the General page shows **This
  machine's rig** with an editor. The first time, the dashboard asks to set it
  up from a registered experiment's rig or a shared one (written out merged,
  event names left out); `alhazen rig init --name lab --from lab` and `alhazen
  rig show` do the same from a terminal. Existing workspaces keep everything;
  set-up opens on the rig they last launched with ([Rigs
  §10](docs/rigs.md#10-in-the-dashboard-this-machines-rig)).
- **Change the rig for one session.** The Run page's Rig section lists the
  machine's settings by section, marks each one changed for this session with
  a reset, and offers **Save to this machine's rig** (asked first). The session
  runs its own copy, written into its run folder and launched as `--rig
  <file>`; `run.json` records what changed, and an alhazen with the new
  `rig-origin` capability records it in `session.json`'s `rig.origin`
  (`--rig-origin`). History shows each session's rig, changes and event lines.
  `real_data` stays the machine's, and Measure rig runs the machine's file as
  saved.
- **Event lines per session, without YAML.** The Rig section's Event lines
  table assigns the task's events to sync lines and the photodiode, starting
  from the last session of the same experiment and task on this machine, else
  the experiment's own rig of the machine's name, else none, and says which
  and how many events go out on a line. A rig naming an event the task does
  not declare is refused before anything is written. Task schemas now carry
  `x-alhazen-events` and `x-alhazen-task-events`.
- `run.py`, `alhazen run`, shared rigs and `extends` are unchanged on the
  command line; a workspace launch request that names a rig still runs it.

## 3.4.1 - 2026-10-17

- **The Trial view fits the window.** The live monitor draws the trial (and
  calibration) picture only as tall as the room left once the header, the
  procedure guide, the legend and the buttons are placed, so the buttons are
  on screen without scrolling in a full browser tab. Before, the picture was
  stretched to the column's width, which on a wide window pushed the buttons
  below the fold. The camera box beside it is never taller than the picture.

## 3.4.0 - 2026-10-17

Operator flow from the live monitor, so a session can be run without clicking
into the PsychoPy window (reported on the TRACKPixx3 rig).

- **The instructions screen and the calibration request answer the page.**
  They publish a new status, `waiting`, and offer exactly what they take:
  Resume (start) and Quit at the instructions; Calibrate, Reuse calibration
  and Accept calibration (each only when the request offers it) and Quit at
  the calibration request. Before, the page showed `running` there, Resume was
  off, and a Pause clicked there was queued for the first trial.
- **A procedure's walk takes Resume, Back and Pause.** In `calibrating`,
  Resume is SPACE (start at the guide, accept the target), Back is BACKSPACE
  and Pause stops the walk with the previous calibration kept, back to the menu
  it came from. The TRACKPixx3 and mouse calibration walks read them through a
  new optional tracker capability, `set_command_source`; validation and drift
  correction read them as keys. The EyeLink's calibration (its own setup
  screen) offers none and says so.
- **The Trial view shows the procedure**: its targets with the one on screen
  filled, the camera live, and the gaze during a validation or drift
  correction. A banner says when the pause menu is up or the session waits
  before trial 1.
- **Quitting at the rig asks twice.** ESC/Q on the pause menu, ESC at the
  instructions and ESC/Q at the calibration request show *QUIT THE SESSION?*;
  a second ESC quits, any other key goes back. New reserved event
  `QUIT_CONFIRMATION`. The page's Quit is confirmed in the page and is not
  asked again; Ctrl-C during a trial still quits at once.
- Every page command a blocking screen takes, discards or refuses is
  acknowledged once and recorded as `OPERATOR_COMMAND`, as before.

## 3.3.0 - 2026-10-17

3.3 adds the TRACKPixx3's IR intensity and black (pupil) threshold to the live monitor's
camera panel.

### Added

- **IR intensity and black threshold on the live monitor's camera panel** (TRACKPixx3), under
  Iris size, with the same − / + / typed value, applied while paused or calibrating, read back
  from the device and recorded as TRACKER_SETTING events. IR intensity is 1-8. The black
  threshold (`pupil_threshold`) is LabMaestro's pupil black level threshold: a fixed grey level 1-255 or **auto**
  (0, the device's default); pypixxlib 1.9 has no wrapper for it, so alhazen calls libdpx's
  exports through the library pypixxlib loaded. A new `eyetracker.pupil_threshold` rig field
  sets it at the start of a session.

## 3.2.0 - 2026-10-17

3.2 connects the dashboard to its owner's Experiment Platform library (copies listed in
the sidebar, downloaded only on request after a disk check), adds Remove from library on
the platform, lets the operator switch off the live monitor's gaze traces and eye camera,
and stops the live monitor outliving a killed session.

### Added

- **The dashboard's library.** `alhazen library connect <url>` (a local platform's `#token=`
  URL, or a platform address with `--token-file`) stores, in the dashboard's state folder and
  readable only by its owner, where the dashboard reads its owner's library. The sidebar then
  lists every copy in that library that is not registered here, and the Experiments page shows
  the whole library with each copy's state on this machine. A copy is downloaded only when
  asked: its current revision is fetched (`GET /api/forks`, `GET /api/bundles/<handle>/archive`),
  written to `<copies>/<copy id>`, built with `uv sync --locked` and registered. The disk is
  checked first: a folder already at that revision is used as it is (a marker,
  `.alhazen-hub/source.json`, records which revision a download wrote), a folder holding
  exactly those files is adopted, and a folder holding another revision and saved sessions is
  never overwritten without an explicit answer ("Update the files, keep the data"). Copies
  already on disk with data and an environment are registered on refresh, so their sessions
  show on the Data and History pages. (`alhazen.experiment_platform.library`,
  `alhazen.cli.workspace_library`; `GET /api/library`, `POST /api/library/refresh`,
  `POST /api/library/download`.)
- **Experiment Platform: Remove from library.** My experiments rows and a copy's page offer
  *Remove from library*, confirmed in place with what is removed (the copy, its revisions and
  run records, the methods snapshot when no other copy uses it) and what is not (anything on a
  machine's disk, a published listing). Both standalone hosts now delete the copy's private
  revisions and unshared snapshot (`DELETE /api/forks/<id>` answers what it removed); the Mana
  host does the same in one update of the viewer's workspace.
- **The live monitor's gaze traces and eye camera can be switched off**, for a
  machine where they cost too much. Two switches in the monitor's sidebar
  (Live streams: Gaze traces, Eye camera) stop the session producing the
  stream, not only the page drawing it: off, the gaze feed costs a frame one
  check of a shared byte, no camera frame is read or copied, the server stops
  serving it and the page stops asking. Nothing about the stimulus, its
  timing, the trial logic, fixation, calibration or what is recorded changes.
  A session starts them from the rig (`live_monitor.gaze_traces`,
  `live_monitor.camera`, both `true` by default), `--[no-]gaze-traces` and
  `--[no-]eye-camera` for one run, or the workspace Run page's Live monitor
  switches, remembered per rig in the workspace's state folder. session.log
  records how they started and every switch. New capability `live-streams`;
  `POST /api/stream`, `GET /api/streams`, `streams` in every state.
  docs/live_monitor.md, "Switching streams off".

### Fixed

- **The live monitor no longer outlives a killed session.** Its server child (and the
  multiprocessing resource tracker with it) used to keep running, holding its port and the
  session's inherited pipes, when the session was killed without stopping it (a dashboard's
  kill after a run hung at exit, SIGKILL, Task Manager). It now notices within a fraction of
  a second and exits.

## 3.1.0 - 2026-10-17

3.1 adds the Experiment Platform: a catalogue and methods reader for alhazen
experiments that runs on one machine (`alhazen platform local`), on a lab
server (`alhazen platform serve`, the `platform` extra) or in Mana.

### Added
- **The Experiment Platform** (`alhazen.experiment_platform`, `alhazen platform ...`),
  a catalogue of alhazen experiments with methods bound to an exact source
  version (stimulus schematics, duration-aware timelines, parameter guides read from the
  source as text), private copies changed as revisions, and sharing versions back. Hosts:
  `alhazen platform local` (one person, loopback only, no account, works offline, core
  install) and `alhazen platform serve` (a lab server with accounts; the new `platform`
  extra adds only waitress). The Mana app is built from the same web source
  (`node platform-web/build.mjs --mana`); AI generation and running on paired machines
  remain Mana-only, and on the standalone hosts changing and running a copy are manual.
  `alhazen platform refresh` builds catalogue versions from git at exact commits without
  running experiment code; versions and copies are immutable, and `alhazen platform check`
  fails on stale or missing documentation. Unlike the hub tooling it was ported from, the
  parameter reader refuses YAML anchors/aliases (reported per set, not expanded), and a
  timeline written as text is kept as `timelineText` but not drawn yet. See
  docs/experiment-platform/.

## 3.0.0 - 2026-10-16

3.0 brings the redesigned dashboard: the Split design, parameter sections on the
Run page, the live Trial view, operator commands from the live monitor and
target-only calibration screens. It also removes what 2.x deprecated (see
Removed below).

### Added
- The mouse stand-in (`eyetracker.backend: mouse_sim`) takes
  `eyetracker.calibration_target` and walks its calibration as the
  TRACKPixx3 does: the guide's wait, then the rig's target (standard, chosen
  pictures or random pictures; still or pulsating) at each point of
  `calibration_type` (HV5/HV9/HV13, checked when the rig loads), through the
  same presenter and picture deck, with the same keys, advance modes and live
  monitor stages. Nothing is fitted (the result says so), the CALIBRATION
  event records `target_style` and `targets_shown`, and the validation that
  follows carries on the deck. `--calibration-target/-images/-motion` and the
  workspace's Rig section accept a mouse_sim rig; the stand-in `--mouse` puts
  in place of a real tracker is unchanged.
- The live monitor's procedure guide: during a calibration, validation or
  drift correction a panel at the top of the page says what to do in large
  type — the procedure's heading, the instruction with its keys drawn as
  keys (*Press Space to start, P or Esc to go back to the pause menu*), the
  tracker's eye line, *Target 2 of 5* with one mark per target — and, after
  a failure or a stop, what went wrong and what to check. It appears when the
  procedure starts and goes when it succeeds; a failure stays until the
  session resumes or the next procedure starts. It is drawn from a new
  structured state field, `state["procedure"]` (kind, heading, stage,
  instruction, status_line, status_alert, step, n, outcome, failure, check,
  t; null when there is none), built by `session/procedure_guide.py` from the
  trackers' progress reports and the procedures' results
  (docs/live_monitor.md, *The procedure guide*). The same page is what the
  dashboard's Live monitor tab frames, so it is there too.
- `--params-source` and `alhazen.task.params_source(args)`: the params file
  as the operator chose it. The experiment workspace runs a copy of the Task
  parameters entry's file (its run folder's `params.yaml`) and now passes
  the original beside it (`configs/task-light.yaml (Task parameters "Main
  (less trials)")`, "as edited on the Run page" when the values sent
  differ), so a params hook that refuses a file names the one that was
  picked. From a shell the helper is `args.params` as given. Sent only to a
  project whose alhazen reports the new `params-source` capability. The
  line printed before trial one adds `(chosen as …)` for such a copy.
- The Run page shows why the experiment's last launch failed, above
  **Start run**: a refusal (`INVALID:` / `CANNOT …:`, or a usage error) as **Run refused**,
  an uncaught exception's last line as **Run stopped with an error**,
  otherwise the console's last lines, with **Open the console** for the
  rest. Read from the console by `alhazen.cli.launch_failure` and sent as
  `failure` in the run detail (`/api/runs/<id>`); it used to say only "Run
  failed" in the output card.
- `LiveMonitorPanel.series`, for a `grouped_mean` panel: a second factor drawn
  in the colour rather than along the axis. Each level of `group` is one
  position on the axis and, at each, one mark per level of `series`, dodged
  a few pixels apart, with its own *n*; with dots the marks of a series are
  joined across the axis. That is an interaction plot — two lines that are
  not parallel — which neither the marginal means nor `cross=True` can show.
  The legend is titled with the series factor and the table view gains its
  column. `series` is refused on any other kind, with more than one `group`
  column, or naming the `group` column itself.
- A `grouped_mean` panel whose column is 0/1 on every trial draws proportions:
  a 95% Wilson interval on every group (the standard error of a proportion is
  zero at 0 of 7 and at 7 of 7, which is certainty about nothing; a single
  trial gets a wide interval rather than none) and an axis pinned to 0–1, with
  the legend saying "95% CI (Wilson)". A measured column keeps its
  "Mean ± s.e.m.".
- `rig-source.yaml` in every run folder with a rig file: the file as written,
  byte for byte, comments and all (what `rig.yaml` was). `session.json` names
  it as `files.rig_source`. `rig-merged.yaml` is still written for a rig that
  extends a shared one, unchanged, so no file a script looks for disappears.
  The run layout baseline (`tests/fixtures/contracts.json`) gains the one name.
- The workspace's run viewer lists `rig-merged.yaml` among a run's text
  files; before, a run's merged rig could only be opened from disk.
- The live monitor's Session buttons command a running task, not only a
  paused one: Pause, Skip trial, Reward and Quit act during a trial; Resume,
  Calibrate, Validate, Drift correct, Reward and Quit while paused; the stage
  keys in both when a curriculum runs. The three eye-tracker procedures work
  only while the task is paused, on every rig: during a trial they are off,
  saying "… works only while the task is paused; pause it first", and the
  server refuses them with a 409 and that reason. Each
  button shows its key at the rig, is on only when the session will act on it
  (a dimmed one says why), and reads "sent" until the task acknowledges it.
  Quit asks first, in the page (no browser dialog). A click reaches a running
  trial through the same command source as the keyboard
  (`core.commands.MergedCommands`): no synthetic keystrokes, no window focus.
  The buttons are drawn into every `[data-controls-host]` on the page.
- `OPERATOR_COMMAND`, a reserved event: every command the session takes from
  the live monitor, and every rig key the session refuses, with `name`,
  `request_id`, `source` (`live_monitor` or `keyboard`),
  `result` (`applied`, `refused`, `failed` or `discarded`) and a `note`. The
  newest 20 travel in each live monitor state as `commands`, and at once on
  `GET /api/commands`.
- **Task parameters in sections on the Run page.** The fields editor groups
  rows under Stimulus, Timing, Session and Other, each with its count; the
  search hides emptied headings. A params model declares a field's section
  with `alhazen.section("stimulus" | "timing" | "session" | "other")` in the
  field's or a nested model's `json_schema_extra` (`x-alhazen-section`;
  `alhazen.config.sections`). Undeclared fields are inferred from their
  top-level name (documented rules, docs/workspace.md), so experiments on an
  older alhazen render fully inferred. alhazen's `Duration` declares Timing,
  `SchedulerConfig` and `RewardPolicy` Session, `SubjectParams.subject_kind`
  Session (additive JSON-schema keys; validation unchanged).
- **The estimate says how many conditions run and how many trials of each**,
  beside the total ("72 conditions × 8 trials = 576 trials · 8 blocks";
  "24 conditions, 8–16 trials each" when unequal; "trials decided by the
  staircase" with each estimator's bounds for adaptive plans). The counts
  come from the drained schedule: `PlannedSchedule.cell_counts` (filled by
  `drain`), `AdaptiveSchedule.estimators` / `per_estimator` / `decided_by`
  (filled by `adaptive_bounds`), all optional with defaults. The answer's
  `counts` gain `per_condition`; every uncertainty line is kept.
- The live monitor's Trial view: the running trial's screen in dva (stimuli
  and gaze windows on a degree grid) with the current gaze and a trail that
  restarts each trial, beside a camera box that shows the last real frame from
  a pause or calibration with its age, or the tracker's reason there is none.
  `TrialPlan.schematic` lets a task supply its exact picture in the new shape
  vocabulary (`alhazen.display.schematic`), drawn exactly as given, with the
  plan's regions added unless the picture carries region shapes itself;
  without one only the regions (gaze windows) are drawn, nothing derived from
  the stimuli, and the page says so once. A shape's name shows on hover
  exactly as given (`region_shapes` names each window after its key:
  *Fixation window*); the legend keys stimuli, outlines and paths
  (role `annotation`), gaze windows and approximate outlines. The gaze travels at up to 60 Hz on its own non-blocking channel
  (`/api/gaze`), the picture once per trial (`/api/trial`). Every eye-tracker
  backend states why it gives no camera image during a trial
  (`camera_while_recording`). A label on the picture is sized to the picture
  as shown (12 px on a desktop, down to 10 px on a phone), split evenly over
  two lines when it does not fit, then ellipsized with its whole text on
  hover, and kept inside the border; labels are filled text (the annotation
  outline rule had drawn them as hollow letters). The 5° scale bar moves to
  another corner when a label sits on its bottom-left one. docs/live_monitor.md,
  "Trial view".
- `CalibrationTargets` is offered by the EyeLink and TRACKPixx3 backends as
  the optional capability `calibration_targets` (protocol.py), and
  `procedures.validate` / `procedures.drift_correct` take
  `calibration_targets=` to draw it. `ValidationResult` and `DriftResult`
  gain `target_style` and `shown`; the VALIDATION and DRIFT_CORRECTION events
  gain `target_style` and `targets_shown` (ordinal, position, picture, time)
  in the CALIBRATION event's shape, only when a target was drawn (a simulated
  display's events are unchanged). `procedures.target_maker` makes the
  calibration's target for one procedure; `procedures.target_record` is the
  shared event shape.

### Changed
- The EyeLink's camera image is no longer drawn on the subject's display,
  including when the experimenter opens it on the Host PC's setup screen. The
  calibration graphics hand each image (8-bit grey, the Host PC's overlays
  drawn white) to the live monitor: the Eye tracker Camera panel streams it
  while the setup screen shows it, and the Trial view keeps the last one with
  its age. The EyeLink backend gains `camera_frame()`; before the first image
  it raises `NoCameraImageYet` (a `TrackerError` that is not a fault, noted at
  info), and the panel says to press ENTER on the setup screen. The subject
  window's mouse no longer moves the Host PC's search limits. A camera frame
  that a tracker keeps is sent to the live monitor once, not on every refresh.
- During an eye-tracker procedure the line under the live monitor's Session
  buttons stays empty (the procedure guide says it, large); the status
  message is still published. `EyeTrackerMonitor` publishes the end of every
  procedure itself and each new target at once, and a trial that starts
  after a procedure publishes "running", so a calibration answered at the
  request before trial 1 no longer leaves the page saying "calibrating"
  through the first trial.
- Measure mode writes its report under the rig's data root,
  `<data_root>/measurements/rig-<name>_<stamp>.json`, for every rig, shared
  or the experiment's own. A measurement is data — a reading of the machine
  as it was that day — and is kept with the data, beside the calibration
  ledger and out of the repository with it; before, it went beside the rig
  file, in `configs/measurements/`, and showed in every experiment's
  `git status` as files nobody meant to commit. Measure mode no longer needs
  an experiment `configs/` folder, so a shared rig can be measured from
  anywhere. A gamma fit still goes beside the rig file: the rig reads it back.
  Reports already in `configs/measurements/` are not moved; move them by hand
  to `data/measurements/` if they should stay with the rest.
- **The rig keyboard's C during a trial no longer pauses and calibrates.**
  Calibration, validation and drift correction run only while the task is
  paused, on every rig, from the page and from the keyboard alike, judged by
  one table (`live_monitor/controls.py`; `KEYBOARD_COMMAND_NAMES` maps each
  key's command into it). The engine hands the in-trial C to the runner, which
  logs the refusal, records an `OPERATOR_COMMAND` with `source: keyboard`,
  `result: refused` and `request_id: keyboard-<n>`, and lists it under the
  live monitor's buttons; the trial goes on. Pause with P, then C on the pause
  menu. V and D were never bound during a trial and still are not. Live
  monitor acknowledgement records gain `source`. `TrialEngine` no longer sets
  the record's `pause_action`, and `PauseController` no longer reads it.
- The dashboard takes the Split design: an icon rail that widens on hover, the Run
  page as settings on the left and an instrument pane on the right (the launch
  summary before a run, the live monitor during one, media, console and upload
  after), Manrope type, the Penrose mark with the wordmark "Alhazen", a warm
  oxblood palette, and light by default (System and Dark stay one click away and
  are remembered). The live monitor's chrome, operator buttons and Trial view
  follow the same language; chart colours are unchanged. Nunito is no longer
  shipped. On a phone the live monitor's panel names wrap onto as many rows as
  they need beside or above the theme button, every one whole, instead of one
  row that scrolled sideways and hid the last name under the button; an off
  operator button never takes the hover or pressed look.
- A run folder's `rig.yaml` is the complete rig the session was started with:
  the rig file merged over any shared rig it `extends`, with every setting
  written out, the defaults alhazen filled in included. Before, it was the rig
  file byte for byte, which for a rig that extends a shared one (every
  experiment's) showed only the experiment's half, and for any rig left the
  defaults unsaid. It loads as a rig file that gives the same rig
  (`--rig .../rig.yaml`). A default the rig refuses written out, because it
  does nothing under the settings chosen (`max_dropped_per_trial` under a
  frame-QA policy other than `abort_run`, a `pulse` on a still calibration
  target), is left out, and the file's header says so. A script that loaded a
  run's `rig.yaml` as a rig gets the same rig as before; one that compared its
  bytes with the rig file should read `rig-source.yaml` instead
  (docs/data.md §2).
- The live monitor server passes a command only in a status that allows it
  (`alhazen.live_monitor.controls`) and only if the session lists it as
  available (the state's `controls` block); otherwise 409 with the reason.
  Each queued command carries the status it was accepted in, and the session
  acts on it only in that status. Before, every command was refused unless the
  session was paused, so the buttons stayed greyed out until P was pressed in
  the PsychoPy window.
- Commands discarded at the start of a pause or after a procedure are
  acknowledged as `discarded` instead of being dropped silently.
- The Run page's parameter editor labels a `Duration` row by the duration,
  its unit beside ("fixation hold (ms)"), where it showed "ms" under
  `fixation_hold`. The estimate's counts line reads at body size.
- Validation and drift correction draw the calibration's target (user
  decision, 2026-10-15): `eyetracker.calibration_target` — the standard disc
  with a hole or a picture, still or pulsating, the same size and pulse — on
  every tracker, through the presenter the calibration draws with, instead
  of the 0.5° white disc. On an EyeLink and a TRACKPixx3 it is the tracker's
  own, so the picture deck carries on from the calibration (a chosen set in
  its order, a random one from the session seed's `calibration_target`
  stream, never the same picture twice in a row); a stand-in draws the
  standard target, still. `procedures.TARGET_SIZE_DVA` and `TARGET_COLOR`
  are gone.
- A calibration shows nothing but its targets on the subject's screen (user
  decision, 2026-10-15), on every tracker path. The calibration guide is no
  longer drawn: it goes to the session log once per calibration, and the
  live monitor's procedure line says what the wait is for and the keys that
  answer it (`calibration guide: eyes: both tracked · press SPACE to start,
  P or ESC to go back to the pause menu`). The TRACKPixx3 walk draws no eye
  status line (the live monitor gets it at every refresh, the log per target
  and on change) and no *Calibration FAILED* message (the log, the live
  monitor and the pause menu's heading say it, with what to check; the 2.5 s
  hold is gone). The EyeLink graphics no longer draw the Host PC's caption
  under the camera image (logged when it changes). The screen is cleared to
  the background when C is pressed. A new stage's first progress line is
  published to the live monitor at once, whatever the throttle.
  `make_calibration_graphics` lost its unused `foreground` argument.

### Fixed
- The live monitor no longer drops the newer of two states published back to
  back. The replace of an unread snapshot could not reach one still in the
  queue's feeder thread, so the second publish was the one discarded (with a
  "queue remained full" warning): a procedure's end right after its last
  report, or the pause right after a procedure, could leave the page on the
  older state. The publish now waits for that thread, at most
  `REPLACE_WAIT_S` (0.05 s), and only when two publishes collide.
- `alhazen.analysis.io.viewpixx.fit_clock` refused two good recordings. It
  dropped late alignment marks and refitted once, and the refit moved the
  line by a few hundredths of a millisecond, enough to put a mark that was
  just inside the tolerance just outside it (a run refused at 0.51 ms over
  0.50, with a residual sd of 0.03 ms and no step or drift); it now drops
  and refits until the line settles, each pass only adding to the dropped
  set and the 5% budget still bounding the total. And it refused any two
  late marks in a row as a clock that moved; a scheduler busy for a moment
  delays the two or three stamps written in that moment (`fix_acquired` and
  `stim_on` of one trial, half a second apart, with the next mark back on
  the line), so a run of up to three late marks is dropped when the line
  resumes on both sides, and a longer run, an early mark, or a run at either
  end of the recording is refused as before.

### Removed

Everything 2.x deprecated for removal in 3.0 (docs/versioning.md §4). Each
line is what was removed, how 3.0 refuses it, and what to write instead.

- **A run.py command without `--task`** (deprecated in 2.5). It ran the
  first task declared (or `default_task=`'s, or the one task of
  `task_class=`) with a `FutureWarning`; now it is a usage error, exit status
  2, before anything loads or is written: "run.py (task-a | task-b): error:
  every session names its task; pass --task with one of task-a, task-b
  (alhazen 3.0 no longer runs a default task when --task is left out)" — with
  one task, "pass --task <its name>". Instead: `python run.py --task <name>
  ...`. Measure mode still needs no `--task` (it runs no task), and training
  takes its task from `--stage`. The experiment workspace already sends
  `--task` on every mode launch.
- **`run_experiment(default_task=...)`** (deprecated in 2.5). Passing it is
  a `TypeError` raised before argv is read: "run_experiment() no longer takes
  default_task= (deprecated since alhazen 2.5, removed in 3.0): every command
  names its task with --task, so there is no default to choose. Delete
  default_task= from run.py and add --task <name> to every command that
  started that task without it". Instead: delete the argument. Any other
  unknown keyword is Python's usual "unexpected keyword argument" error, and
  a type checker flags `default_task=` at the call. The workspace still reads
  `default_task=` from the run.py of a project pinned to alhazen 2.x, whose
  own alhazen accepts it, to choose which task its Task menu opens on.
- **A phase writing a record column the trial already holds** (deprecated in
  2.6): `HoldFixation`, `AcquireFixation`, `FrameSequence` and
  `AdjustmentLoop`, every column each writes. It overwrote the earlier value
  with a `FutureWarning`; now the write raises `ValueError`, which stops the
  session at that trial without replacing the earlier value: "HoldFixation cannot write
  its 'hold_duration_s' column: the trial's record already holds
  'hold_duration_s'. An earlier phase of this trial — most likely another
  HoldFixation — or the trial's condition or build_trial wrote it first, and
  writing it again would lose that value from trials.csv. Give each
  HoldFixation in the trial a different duration_record_key". Instead: give
  each such phase its own `duration_record_key`, `latency_record_key`,
  `value_record_key` or `record_prefix`, as the message names.
- **`TrialContext.time_up()` on a context with no `frame_period_s`**
  (deprecated in 2.5). It counted in `ctx.dt`, the length of the last frame,
  with a `DeprecationWarning`; now it raises `ValueError` ("time_up counts in
  frames, and this context has no frame_period_s: ... Set
  ctx.frame_period_s to the frame period in seconds (1 / refresh rate) before
  stepping it"). The engine sets the period on every trial, from the frame
  monitor or the display, so only a phase stepped by hand meets this, or an
  engine built with neither a frame monitor nor a display that reports
  `frame_period_s`. Instead: set `ctx.frame_period_s` where the test builds
  its context.

### Upgrading from 2.x

What an experiment or an operator changes when moving to 3.0; none of it
touches data. The on-disk contracts — `core.rng.STREAMS`, `RESERVED_EVENTS`
and the run-directory layout, pinned by `tests/unit/test_contracts.py` — are
unchanged, so a seed draws what it drew and every run recorded under 2.x
reads as before.

- **Commands:** every `python run.py ...` outside measure and training names
  its task with `--task <name>`: README quick starts, scripts, notebooks, CI
  jobs, Makefiles, shell history. A 2.x session that printed "running run.py
  without --task is deprecated" is one that 3.0 refuses.
- **run.py:** delete `default_task=` from the `run_experiment(...)` call.
- **Tasks:** a trial whose phases share a column name — a 2.x session that
  printed "... writing its '<column>' column over a value the trial's record
  already holds" — must name each phase's column; 3.0 stops the session at
  the first trial where the phases collide.
- **Tests:** a test that steps a phase by hand on a `TrialContext` it built
  itself sets `ctx.frame_period_s` (for example `1 / 60`) before calling the
  phase; a test running whole trials through `TrialEngine` with
  `FakeDisplay` or `SimulatedDisplay`, or through a session, needs nothing.
  Tests that asserted these `FutureWarning`s or `DeprecationWarning`s assert
  the refusals instead.
- **The experiment workspace:** a 3.0 dashboard still launches projects
  pinned to 2.x as before; each project runs on its own alhazen.

## 2.16.0 - 2026-10-13

### Added
- Measure rig shows the eye tracker on the live monitor. A run that includes a
  tracker measurement (`tracker.calibration`, `tracker.accuracy`, or a
  package's own) on a rig with `live_monitor.enabled` opens the page and
  prints its address, as a session does: the Camera panel streams through the
  calibration, while each accuracy target waits for its key and while a prompt
  is up, with the iris size control live; the Calibration panel plots the fit;
  the Validation panel plots the accuracy check with its mean and worst error.
  The experiment workspace shows it in its Live monitor tab. No measured
  number changes, and no validation walk is added after the calibration. Once
  every measurement is done the rig's window asks before the run ends, since
  the page closes with it. `--no-live-monitor` measures without the page; a
  page that cannot be served stops the run before any device opens.
  `JobContext.live` (None without one) and `run_jobs(live=...)`;
  `gaze_collector(..., idle)`, `WindowOperator(idle=...)` and
  `rig_devices(clock=...)`; `alhazen.modes.measure_live`.
- Reward backend `datapixx`: a pump's TTL gate (e.g. a WPI SP220i's Gate
  input) driven from a DATAPixx3 digital output (`channel: dout0`-`dout15`)
  by a finite, hardware-timed DOUT schedule. `polarity` (`active_low` rests
  HIGH and holds LOW to dispense) and `pump` (`model`, `syringe_diameter_mm`,
  `rate_ul_per_min`, as set on the pump) are required; `dout_buffer_address`
  defaults to 8000000. Refused before any write: Pixel Mode, Pixel Mode GB,
  Pixel Mode B, DOUT button schedules, the backlight pulse, a DOUT schedule
  already running, a buffer on the TRACKPixx3's RAM regions. Only the gate's
  bit is ever written; its register is set to rest and read back at open,
  before and after every train and at close. A fault stops the schedule,
  writes rest once and reports the delivery as uncertain; it is never
  retried. Not verified on hardware: see docs/datapixx-reward.md.
  Each train is written to DATAPixx3 RAM in chunks of at most 16,380 words
  (pypixxlib's `DPxWriteRam` silently drops anything past 65,535 bytes per
  call), read back and compared word for word before it starts; a train
  longer than the 524,288-word buffer is refused, never shortened. A
  pypixxlib without one of the calls used, or one that cannot read Pixel
  Mode B on firmware 27+, is refused before the device is opened or written.
- `alhazen.errors.RewardUncertainError` (a `RewardError`): a delivery that
  failed after its train started, or whose resting level could not be read
  back. `REWARD_FAILED` payloads gain `error` and `uncertain` (end of trial,
  mid-trial and manual), and an uncertain delivery leaves the row's
  `rewarded` empty instead of `False`. `RewardCompletion.uncertain`.
- Reward gate on a DATAPixx3 **analog output**: backend `datapixx` with
  `channel: dac0`-`dac3` (Analog I/O DB25), timed by the DAC schedule at two
  levels only, 0 V and `voltage` (the HIGH level, in (2.0, 5.0] V, default
  5.0); `dac_buffer_address` (default 10,000,000) is kept clear of the
  digital-output gate's region and the TRACKPixx3's RAM. Codes are computed
  with pypixxlib's formula from the channel's range, written in chunks and
  read back before the schedule starts; rest is set and read back (one code
  of tolerance) before and after every train and after any stop. Refused
  before any write: DAC-ADC loopback, DAC raw mode, a running DAC schedule,
  another buffered DAC channel, any TRACKPixx3 analog output (its channel
  layout is undocumented) or one that cannot be read, a range or rounding outside the pump's
  bands, a missing call. Uses no digital output, so it and DATAPixx3 sync
  lines share one DATAPixx3 (the rig validator allows that pair; a
  digital-output gate with DATAPixx3 sync stays refused). Not verified on
  hardware: docs/datapixx-reward.md.
- Reward calibrations record and match the backend family (`datapixx`) as
  part of a gated line's identity; a simulated stand-in of a DATAPixx3 gate
  keeps it.
- Measure rig "Juice per pulse" on a pump gate (a line with `pump`): the arm
  prompt says "ARM THE PUMP" and states the expected volume (pump rate ×
  total gate time); after the beaker reading it shows both, flags a reading
  more than 20% off with likely causes, and stores it only after a second
  confirmation. The calibration entry records `expected_ul` and
  `read_vs_expected`; the reading stays the stored value. NI-DAQ valve lines
  are unchanged apart from neutral wording in the open-time limit.
- Sync backend `datapixx`: active-high pulses on DATAPixx3 digital outputs
  (`DATAPIXX3/dout<N>`), refused on bits a Pixel Mode, button schedules or
  the backlight pulse drive. It cannot be combined with a `datapixx` reward
  on a digital output (that schedule writes DOUT 0-15 as a whole and VPixx
  does not document whether DOUT 16-23 stay independent); a reward on an
  analog output (`dac<N>`) shares the device with it.
- `alhazen.devices.vpixx`: one DATAPixx3 link per process. The TRACKPixx3
  tracker, the reward gate and sync lines share its lock and select the
  DATAPixx3 before each operation; the device is closed only by its last
  holder, so a tracker shut down first no longer closes it under the gate.
- Reward calibrations of a gated line record and match its polarity and
  pump settings: an NI-DAQ calibration, or one made at another pump rate or
  syringe, never counts for it. `RewardHwConfig.line` and
  `RewardHwConfig.calibration_identity()`; `ul_per_pulse(identity=...)`.

### Changed
- The shared `vpixx` rig declares the booth's reward line: a WPI SP220i gated
  from the DATAPixx3's Digital Out 0 (`backend: datapixx`, `channel: dout0`,
  `polarity: active_low`, the pump's syringe and rate as set on its panel).
  `alhazen check-rig --rig vpixx` now opens the gate and drives it to its
  rest level, and needs a pypixxlib with the gate's calls. A human session
  still opens no reward line. No reward calibration ships with it.
- A dumped `RewardHwConfig` carries `polarity`, `pump` and
  `dout_buffer_address` (None, None and the default on an NI-DAQ line).
- check-rig closes the reward line after a failed `--pulse` as well.
- `build_session` connects the eye tracker before it builds the reward and
  sync lines (pypixxlib's TRACKPixx3 opens the DATAPixx3 itself; a tracker
  connected after a DATAPixx3 gate is refused). The Measure rig opens a
  TRACKPixx3 before a DATAPixx3 gate.
- A TRACKPixx3 gaze read's libdpx fault is read in the read's own lock hold
  and kept as the tracker's dropout until the next trial's device check, so
  another libdpx user cannot clear it; a device that goes away is now named
  at the gaze read ("did not answer a gaze read").

## 2.15.0 - 2026-10-09

### Added

- **Simulation is a choice at launch: `--simulate` and `--gaze`.** Any mode
  that runs trials (run, test, training) stands in for the devices named —
  `--simulate tracker,reward` or `--simulate all`, from tracker, reward, sync,
  recording and spikes — whether or not they are connected. With the tracker
  simulated, `--gaze autopilot` (the task plays itself) or `--gaze mouse`
  (you play it, the cursor as your eye) is required; there is no default. So
  a training stage can be watched working itself in a window:
  `--mode training --stage fixate --simulate all --gaze autopilot`, with
  `--headless` to take the window away. Nothing is simulated that is not
  named: a device that fails to connect still stops the launch. Any stand-in
  makes the session a rehearsal — its data goes to the rehearsal root, run
  mode's refusal of a development rig does not apply — and the mode keeps its
  meaning: run and training stay full-length, test stays reduced. `simulate`
  mode and test mode's `--mouse` still work and are now two spellings of this
  choice. The first step of
  [docs/design/simulate-as-a-choice.md](docs/design/simulate-as-a-choice.md);
  [docs/modes.md](docs/modes.md) has the commands.
- **`session.json` records what was simulated.** A new key, `simulated`:
  `{devices: [...], gaze: "autopilot" | "mouse" | null}`, or null when every
  device was the rig's own. Simulate mode and `--mouse` record it too. A new
  key without a schema bump, like `training`.

### Changed

- **Workspace: a training rehearsal can be watched.** Training's "Rehearse this
  stage" was always headless, so there was no way to see what a stage looks
  like without a monkey. The Options' "Headless simulation" box now applies
  to a rehearsal as it does to simulate mode: unticked, the stage opens in a
  window, worked by the task's autopilot. A real training session is never
  headless, whatever the box says.
- **The refusal of `--headless` is reworded**, since a session with no window
  is no longer simulate mode's alone: it names `--simulate all --gaze
  autopilot` beside simulate mode.

## 2.14.1 - 2026-10-09

### Fixed

- **Measure rig: the luminance patch stays on the screen.** Each grey level
  was drawn and at once replaced by the prompt for its reading, so there was
  never a patch to point the photometer at. Each level now fills the screen
  with nothing written on it until SPACE, and the reading is typed after. The
  job first says what is about to happen and asks whether the photometer is
  ready.
- **Measure rig: the mouse measurement says its ruler is a real one.** The
  prompts spoke of sliding the mouse "along the ruler" without saying that it
  is a ruler on the desk, and nothing is drawn on the screen.

## 2.14.0 - 2026-10-09

### Changed

- **Run-directory layout, in a minor version: a run's data files no longer
  repeat the task in their names.** `sub-01_ses-001_run-01_task-saccade-bias_20260928_trials.csv`
  is now `sub-01_ses-001_run-01_20260928_trials.csv`; the run folder
  (`run-01_task-saccade-bias/`) is unchanged and still names the task. The
  repeated name made paths too long for a Windows machine without long paths
  switched on (260 characters), where the tables could not be written at the
  end of a session. Runs recorded before this keep their names and are still
  read; nothing in alhazen needed changing to read both, because every reader
  finds a table by its ending. `alhazen.data.naming.base_name` lost its
  `task_name` argument. The policy above keeps file names for a major
  version. This is the one exception so far, taken because it fixes lost data
  and no reader had to change; the migration is
  [docs/data.md](docs/data.md) §7.

### Added

- **A run folder too deep for Windows is refused before the session starts.**
  On a Windows machine without long paths, `SessionPaths.create` raises a
  `DataError` when the longest file the run can write would have a path of
  260 characters or more. It names the path, its length and how much shorter
  the data root must be, and creates nothing. Before, the session ran to the
  end and then failed to write its trials.

## 2.13.0 - 2026-10-08

### Added

- **The juice a monkey session delivered, trial by trial and in total.** Every
  session that pays through the reward line (a training stage or an
  experiment session) gets a live monitor panel, "Juice delivered": a bar per
  paid trial, stacked by what it was paid for (the trial's outcome, a trial a
  device cut short via `on_fault`, a manual `r`, a mid-trial drop, each its
  own colour), and the cumulative total as a step line on a right-hand axis.
  Amounts are in µL when the rig's reward calibration (`rig-<name>.reward.yaml`)
  covers every pulse width delivered on that line at that voltage, in pulses
  (with the valve-open time) otherwise; both axis titles say which. At
  teardown session.json's `reward` gains `delivered` (unit, deliveries,
  pulses, open_ms, volume_ul, trials_paid, failed, by_kind, ul_per_pulse),
  counted from the same REWARD / REWARD_DELIVERED events. The workspace's
  History session details draw the same plot. `alhazen.live_monitor.juice`.
- **Training mode: a monkey's training ladder, one stage per session.** An
  experiment registers its ladders in run.py beside `PARAMETERS`
  (`LADDERS = {"Pursuit (monkey)": HERE / "configs" / "training-pursuit.yaml"}`,
  handed to `run_experiment(..., ladders=LADDERS)`). A ladder file lists the
  stages in order; each names its task (one of `TASKS`, or a training task
  class by import path, `package.module:Class`, kept off `TASKS` and the
  menus), the params file it
  starts from, dotted-path overrides (re-validated through the task's model,
  as a curriculum's are), the one outcome that is its success, what that pays
  and, optionally, a criterion. `--mode training --stage <id>` (`--ladder`
  when there are several) runs the stage on the rig as run mode drives it,
  pays juice on the stage's success alone (plus the device-fault reward),
  refuses a human's params, a development rig and a session without a stage,
  and files the session under `<data_root>-training/<ladder>/<stage>/`, never
  the experiment's data root; session.json records `mode: training` and the
  stage (`training`), and every row `training_ladder`/`training_stage`. Test
  and simulate take `--stage` to rehearse a stage, under
  `<data_root>-training-rehearsal/`. Which stage runs is always the
  operator's choice: a criterion is only shown as a recommendation. The
  workspace offers Training in the Mode menu for a project whose run.py
  registers a ladder: the Run page shows the ladder (stages in order, what
  each pays, the chosen subject's sessions, finished trials and success rate
  per stage, the criterion's recommendation, a rehearse switch, the duration
  estimate), History adds a Training summary per stage with each session's
  success rate, and the Data page lists each stage's folder. The live monitor
  heads a training session with its stage and the stage's success count.
  `alhazen.training` exports `Ladder`, `LadderStage`, `StageReward`,
  `load_ladder`, `resolve_stage` and `ladder_history`; capability
  `training-mode`. Design: docs/design/training-mode.md.


## 2.12.0 - 2026-10-08

### Added

- **A subject's age and sex.** The workspace's people registry records both
  for every subject: age in years (0 to 120, whole or one decimal, with the
  date it was entered) and sex from a fixed list (female, male, other, prefer
  not to say), each optional. The General page's form, subject list,
  `participants.tsv` import preview and CSV copies carry them; the Run page
  shows them under the Subject menu (and takes them for a typed subject), and
  History shows what each launch and session recorded. A launch sends them as
  the new `--age` and `--sex` flags to an alhazen that records them
  (capability `subject-demographics`), and keeps them in its `launch.json`
  snapshot either way. A session records them in `session.json`
  (`subject.age`, `subject.sex`, null when not given), in `session.log`, and
  in `participants.tsv` for a subject it registers; an existing row is not
  rewritten. No `session.json` schema bump: new keys.
- Workspace: **upload an experiment's data to an archive.** A finished
  session's Run page shows an upload card; History and Data upload ticked
  sessions or whole data folders. Everything in the data folder goes, with
  the people registry: SQLite files as consistent snapshots, rehearsal data
  to its own `<experiment>-rehearsal` folder. The default transport is
  SSH/SFTP in pure Python (works on Windows, macOS and Linux; the login,
  host key and any second factor are answered on the page once per
  dashboard); rsync over an SSH master connection and a local folder are
  options. Dry-run preview, resume, SHA-256 verification at the destination;
  nothing there is ever deleted or replaced: a changed file outside the
  sessions is kept as a new version, a different file inside a session is a
  reported conflict. Each attempt leaves receipts (`uploads/` in the data
  folder) and History shows each session's state. The destination is a
  setting of the computer (`upload.json`); nothing is preset. See
  docs/workspace.md §Upload to an archive.
- New dependency: `paramiko>=3.4` (the SFTP transport).
- **Human and monkey sessions: `subject_kind` decides whether the reward
  line opens.** A task's params model mixes in `alhazen.SubjectParams`, and
  each params file declares `subject_kind: human` or `subject_kind: monkey`
  (`alhazen.task.subject_kind`). A human session never opens the rig's
  reward line, whatever the rig has or the task class pays: no dispenser is
  built, no trial pays, the manual `r` key has nothing behind it, and
  `build_session` refuses a dispenser handed in. A monkey session pays its
  file's `reward` block (a `RewardPolicy`), which is required, may only name
  outcomes the task declares, and must come to at least one pulse; run mode
  refuses a monkey session on a rig with no `devices.reward`, and test and
  simulate stand a simulated line in, with a setup note. A monkey session
  shows no instruction screen. The kind is recorded on every trial row (new
  column `subject_kind`, in `TRIAL_RECORD_COLUMNS`), in session.log
  (`subject kind:`, and the devices line says `reward nidaq (closed: human
  subject)`), and in session.json (`subject_kind`, and `reward`: whether the
  line was open, its backend, the `Dev1/ao0`-style line, voltage and the
  policy), so data from the two can never be confused. Params that declare
  no kind keep the old rule (the class `reward` pays on any rig with a line)
  and write no new column. The NI-DAQ backend itself is unchanged: it
  already matched the lab's last working reward code (realtime-rdk's
  `give_reward`: Dev1/ao0, 5 V, a 1 kHz finite analog-output train, 2 ×
  200 ms pulses 200 ms apart), which a new fake-driver test now pins sample
  by sample.
- **Reward calibration in µL.** The Measure rig's "Juice per pulse"
  (`reward.volume`) now asks how many trains to run, the pulses in each, the
  width and the gap (line and voltage from the rig), delivers them once
  after arming at the rig (a failed train stops the run, records nothing and
  is never retried), and asks for the volume read off the beaker. The µL per
  pulse is in the report and stored, per pulse width, as the rig's reward
  calibration beside the rig file (`alhazen.config.reward_calibration`;
  `rig-lab.yaml` → `rig-lab.reward.yaml`, earlier measurements kept). A
  reward entry can then ask for `volume_ul` instead of `n_pulses`
  (`RewardPulses.volume_ul`): the session converts it to pulses of that
  width from the measurement, and refuses to start when the width was never
  measured on the rig's line at its voltage. The Run page's Rig summary has
  a Reward line ("118.5 µL per 200 ms pulse", or "volume not measured"), and
  session.json's `reward.volumes` gives each entry's pulses and µL (null
  where nothing was measured). The balance-and-density reading the job asked
  for before is replaced by the beaker reading.

### Changed

- **People registry schema 2.** A registry from 2.11 is upgraded when the
  workspace opens it: a backup first, then one transaction that adds the
  fields and moves each subject's extra columns named age or sex into them
  (BIDS letters and `n/a` read as an import reads them; a value the rule
  refuses stays a column, renamed `… (kept as text)` when its name is now a
  field's). IDs, codes, initials, notes, statuses, order and sources are not
  touched. An older alhazen refuses the upgraded file untouched, so run the
  workspace from this alhazen or newer. `age`, `sex` and `age_recorded` are
  no longer allowed as extra column names, and `participants.tsv` columns of
  those names fill the fields on import instead of being renamed.
- Workspace Run page: the results column (upload, output, recent runs) sticks
  beside the configuration and fills the window, so the run history has real
  height instead of a fixed box; the form's first stage is now *Subject &
  session*, apart from *Run options*; Recent runs links to History. On one
  column, the upload card comes first.

### Fixed

- **Workspace: the Task parameters menu no longer cuts off the end of an
  entry's name.** On a narrow run column (a phone, or the 1440 px layout's
  form column) the menu beside the heading shrank to about 110 px, hiding
  the part of a name such as "Pilot (monkey)" that tells two entries apart.
  Below 15rem beside the heading it now takes its own full-width line.

## 2.11.0 - 2026-10-07

### Added

- **Workspace: a session-length estimate before launch.** The Run page's
  launch footer says how long the selected launch should take, worked out
  from the effective mode, rig and Task parameters (the test/simulate
  reduction included): trial, block and break counts from the task's own
  scheduler, per-trial time from the new optional `Task.trial_timing` hook
  (`alhazen.task.duration`: `Span`, `TrialTiming`, `Schedule`), a range where
  timing jitters, and what it leaves out (calibration, breaks the participant
  extends, retried and aborted trials) said in words. Open-ended or adaptive
  runs say so instead of a number; a project whose alhazen predates the
  `duration-estimate` capability says the estimate is unavailable.
  `run.py --estimate-duration` prints the estimate as JSON without opening a
  display or device or writing a run folder; the workspace asks it through
  `POST /api/estimate`. The params hook is not run for an estimate.

- **Demo: the furniture keeps off a large stimulus.** A task can say where
  its demo stimulus draws (`Task.demo_stimulus_extent(setup)`: a
  `StimulusExtent` or four numbers, degrees from the window's centre). The
  viewer then puts the caption under the stimulus when its usual place would
  overlap it, and when the key table would cover the stimulus it starts
  hidden behind a one-line `H   show the keys`; `H` shows and hides it. The
  stimulus is never moved or scaled, nothing is drawn smaller, and whatever
  still cannot fit is printed as a warning. `alhazen.modes.demo.demo_layout`
  is the layout, for experiments' tests. A task that declares nothing keeps
  exactly the old layout and keys (`H` stays free for it).
- The experiment workspace opens on an **Experiments** page (register,
  search, archive) and gives each experiment four pages — **General**, **Run**,
  **Data**, **History** — each an address that Back, Forward and reload keep.
  General manages the experiment's notes, its **subjects and experimenters**
  (a SQLite registry in the workspace, `people/people.sqlite3`, with CSV
  copies, an import of the data folders' `participants.tsv` and a checked
  read-back of edited copies) and its rig YAML files. The Run page chooses a
  registered subject and experimenter; the server resolves them, checks them
  and the data folder's `participants.tsv`, and writes an immutable
  `launch.json`. History lists launches and every session folder, with logs,
  files and saved live monitor pages.
- `--experimenter NAME` and `--experimenter-id ID` record who ran a session in
  `session.json` (`experimenter`, null when not given) and `session.log`.
  `alhazen.cli.capabilities` names what a command line records, for the
  workspace to ask an experiment's own alhazen.
- **Measure rig: selectable measurements** (`--mode measure --measure KEY`,
  `--list-measurements`, `--measure-input`, `--measure-status`). Chosen
  measurements run back to back, in a fixed order, into one report that keeps
  the schema-1 fields and adds per-measurement states, provenance and raw
  evidence: refresh and frame timing, viewing distance and size (tape),
  luminance and gamma (photometer readings, fitted, never applied), colour
  (unavailable), key timing, mouse pointer gain, reward connection (read only)
  and juice per pulse (armed at the rig, from a balance reading), a read-only
  look at the neural acquisition, tracker calibration and accuracy, precision
  and gain. Packages add measurements through the `alhazen.measurements`
  entry-point group. Without `--measure`, measure mode is unchanged.
  docs/measure-rig.md, docs/design/rig-measurements.md.
- **Workspace: Measure rig shows a checklist** of the measurements the
  project's alhazen offers instead of Task parameters, refuses an empty or
  inconsistent selection on the server, and shows the run's queue
  (workspace_measure.js).
- **A calibration request before trial 1** on the rig's own EyeLink or
  TRACKPixx3: calibrate now is the default; reusing the previous calibration is
  an explicit choice offered only for a recorded, compatible, same-subject one;
  the choice is a new reserved `CALIBRATION_CHOICE` event, and calibrations are
  recorded in `<data_root>/calibrations/<rig>.jsonl`.


- **Calibration targets can be pictures, and can pulsate.** The eye
  tracker's `calibration_target` chooses the target's appearance — the
  `standard` disc (the default, drawn exactly as before), the named
  `images`, or `random_images` — and its `motion`, `still` or `pulse` (a
  smooth swell and shrink about a fixed centre, timed by the session clock;
  1 Hz, 1.0–1.4× by default). The 38 pictures from Realtime RDK ship as
  package data with a manifest of their SHA-256s. Both backends draw through
  one presenter; the layout, acceptance, sampling and fit are unchanged. A
  random order comes from the new, appended `calibration_target` seed stream
  and every target shown is recorded on the CALIBRATION event
  (`target_style`, `targets_shown`). `run.py` takes
  `--calibration-target/--calibration-images/--calibration-motion` for run
  and test; the workspace's Rig section offers the choice with a preview;
  `check-rig` verifies the pictures and the fit. docs/eye-tracker.md, "The
  calibration target"; design: docs/design/calibration-targets.md.

- **The live monitor's camera view marks each eye the TRACKPixx3 has
  found.** A green circle of the expected iris size, centred on the pupil
  the device fitted, with a cross on the centre and L or R beside it. An eye
  with no circle is not being tracked, and stepping the iris size changes
  the circle as it changes the setting. The markers are read with the image
  and travel with it (`CameraFrame.eyes`, a tuple of the new `CameraEye`;
  the `X-Frame-Eyes` header of `/api/camera`), so a circle is never drawn on
  an older picture. `LiveMonitorController.publish_camera` takes them as an
  optional third argument, `eyes`, which the runner now passes: a stand-in
  that overrides `publish_camera(pixels, t)` has to accept it.
  **Not yet checked on a rig:** that the device reports each pupil's centre
  in camera px from the image's top-left corner. docs/eye-tracker.md has
  the check, which is to look at whether the circles sit on the pupils.

### Changed

- **Every experiment stays in the workspace sidebar.** The sidebar lists every
  registered experiment that is not archived, on every page including the
  Experiments page, each a group that expands to its **General**, **Run**,
  **Data** and **History** pages. Expanding a group only shows or hides its
  pages; going to a page is a link, so expanding another experiment never
  changes the page shown or stops a run. The open experiment is expanded when
  it is opened, the groups the reader expanded or collapsed are kept across
  pages and reloads (localStorage `alhazen-workspace-nav-open`), and keyboard
  focus stays on a sidebar control when a poll redraws it. Before, only the
  open experiment appeared.

- **No "Attempting to measure frame rate of screen" banner.** The window no
  longer runs PsychoPy's own frame-rate check (its result was unused); the one
  measurement a session uses runs quietly and still refuses an unstable or
  wrong rate.

### Removed

- **The workspace no longer lists an experiment's `movie.py` as a "Movie
  script".** Movies have one entry in the Mode menu, **Record movies**
  (`--mode movie`), which records the task's `movie_clips` with the form's
  own scale, sheet and clip controls. The script button sat beside it and
  wrote the same clips by another route, so the menu offered two ways to one
  set of files. An experiment whose `src/<package>/movie.py` has a command
  line (a literal `--out` and a `__main__` guard) loses that button; the
  module still runs from a terminal, and whatever it wrote that the mode does
  not belongs in the task's `movie_clips`. `script_actions` looks for
  `preview.py` only.

### Fixed

- **The test suite collects under a plain `pytest` again.** Five test modules
  added with the experiment-management work import shared helpers as
  `tests.unit.<module>`, which only `python -m pytest` could find, so CI
  stopped at collection on every OS. The pytest `pythonpath` now includes the
  repository root as well as `tests`. The Measure rig report also reads the
  PsychoPy version through `alhazen.version` (the version-lookup rule).
  Saving an edited rig on the General page writes the text byte for byte, as
  creating one already did, so a CRLF rig file no longer gains a stray `\r`
  per line on Windows. Concurrent writes to the people registry take turns
  inside the server before asking SQLite for its write lock, so a burst of
  adds no longer fails with `database is locked` (seen on Windows CI).

- **History's Open shows the details where you are looking.** Opening a
  session or a launch drew its details above the two lists, out of sight of
  a row far down a list. The page now jumps so the details are at the top of
  the window, once per Open (mouse or keyboard), and moves keyboard focus to
  them; a poll or the filter never moves the page. A session whose details
  arrive after a later Open no longer replaces the newer details.

- **The camera panel's iris size control stays where it is when the eye
  is lost.** With no eye in the image, the *eyes* value above the picture
  was a whole sentence in red. It wrapped onto more lines and pushed the
  picture and the control under it down, and back up when the eye was found,
  so the − and + moved out from under the pointer. The value is now one word
  (`none`), and the sentence is a red bar under the control (the panel's
  `alert`), where it moves neither the picture nor the control and covers
  nothing. The control sits straight under the picture, above the alert and
  the line that says whether the image is live.

- **The camera panel's − and + take every press.** The page rebuilds its
  panels on every state the session publishes, and a press whose release
  came after a rebuild landed on a button that was gone, so the browser
  reported no click and the step was lost. The buttons now act on the press,
  and each press steps on from the value just sent, not from the one the
  session last published.

- **The missing-pypixxlib error gives commands that install it into the
  environment that failed.** It said to "pip install" VPixx's archive "into
  this environment". A uv-made `.venv` has no pip, so a bare `pip` was
  another environment's, the SDK went there, and the session failed again
  with the same words. The error now names the interpreter, names the
  archive it finds under VPixx's Software Tools (the newest, or the pattern
  when there is none), and gives two commands through that interpreter:
  `"<python>" -m pip install "<archive>"` and `uv pip install --python
  "<python>" "<archive>"`. It also says that a plain `uv sync` removes the
  SDK, which is in no lockfile, and that `uv sync --inexact` keeps it.
  `devices.eyetracker.viewpixx` gains `pypixxlib_missing` and
  `vpixx_archive`; docs/getting-started.md has the uv install.

- **The scaffold acceptance test passes in CI on every OS and Python.** It
  installs with `pip install --no-build-isolation`, so it needs setuptools in
  the test environment, but only uv's `dev` group carried it and CI installs
  the `dev` extra with pip. Python 3.12+ environments have no setuptools, and
  the 65.x some 3.10 installs bundle cannot build a wheel without `wheel`. The
  `dev` extra now requires `setuptools>=70.1` (bdist_wheel built in); the
  group keeps only pip on top of the extra.

## 2.10.0 - 2026-10-06

### Changed

- **The workspace has no Task menu; the Task parameters menu chooses the
  task.** Each entry is a parameter file and the task it runs, so the two
  cannot be paired wrongly. An experiment names the entries in run.py as a
  module-level `PARAMETERS = {"Label": ("task", HERE / "configs" /
  "task-x.yaml"), ...}` literal (the path alone for a one-task run.py; `None`
  for the task's defaults); without one the entries are derived from TASKS
  and configs/, every non-default file offered once per task. Labels are
  display names: a run keeps its task's name and records the label as
  `parameter_set` in run.json, which the history shows. A launch naming an
  entry for another task than the one it sends is refused before anything is
  written. `Workspace.describe` gains `parameter_sets`,
  `default_parameter_set` and `parameter_sets_error`; `Launch` gains
  `parameter_set`.
- **Every workspace menu is sorted by name**: the Mode menu (modes and the
  experiment's scripts), each group of the Rig menu and the Task parameters
  menu. Mode still opens on Preview images, else Simulate; Rig on the laptop.
- **A new look for the workspace ("Instrument")**: a graphite sidebar rail in
  the light theme, heavier type, mono readouts, status lamps, and the
  configuration form as a numbered signal path whose active stage lights up,
  ending in a one-line summary of the launch. The dark palette (the owner's
  VS Code theme) is unchanged; the live monitor's chrome follows (mono
  labels and readouts, a status lamp) without any change to its charts.
- **Live monitor panels are no longer lettered a, b, c**, on screen or in an
  exported figure, whose file name is now `<title>-<width>mm`.

## 2.9.0 - 2026-10-06

### Added

- **An experiment declares its stimuli once, and `alhazen preview` draws
  them all.** `[tool.alhazen] stimuli = "package.module:function"` in the
  experiment's pyproject.toml names a function that takes the rig's
  `Screen` and returns one `alhazen.stimuli.StimulusImage` per stimulus: a
  name (the file's), the picture at the rig's pixel scale (luminance or RGB,
  floats in [0, 1] or uint8) and a one-line caption. `alhazen preview --rig
  <rig> --out <folder>` imports it from the experiment's checkout, installed
  or not, and writes one 8-bit PNG per stimulus and an index, `README.md`,
  listing each with its size and caption and the command that drew it. It
  takes no task and no parameter file: the stimuli are the experiment's,
  and a shorter configuration runs fewer of them, not different ones.
  Before this, each experiment wrote its own preview script, and the
  workspace ran it with one task's parameter file, so an experiment with
  two tasks had its images split across scripts and folders. Everything is
  drawn and checked before a file is written, and the command refuses, with
  `ConfigError` naming the declaration and its file: a declaration that is
  not `module:function`, a module that cannot be imported, a function that
  is not there, anything but `StimulusImage`s, an empty set, two names one
  filesystem would take for the same file, the same picture under two
  names, an image a PNG cannot hold as it stands (out of [0, 1], NaN, the
  wrong shape), an output folder holding a PNG the declaration no longer has,
  and a `README.md` there that it did not write. The PNGs are written with
  the standard library's zlib, so alhazen gains no dependency. Also public:
  `declared_stimuli` (the images, for an experiment's own tests),
  `write_preview`, and `alhazen.config.experiment.experiment_stimuli`, which
  reads the declaration without importing the experiment.
- **The workspace's Preview images draws the declared stimuli.** For an
  experiment that declares them it runs `alhazen preview` in the project's
  interpreter, into the run's media folder, at the chosen rig's scale, and
  hides the Task menu and the parameter file, which do not change what it
  draws. It replaces the button the experiment's own `preview.py` would have
  had. A declaration that cannot be used keeps the button, and launching it
  says why. The project's own alhazen must have the command; an older one
  stops the run with `invalid choice: 'preview'`.

### Changed

- **alhazen is developed with uv.** `uv.lock` pins the whole development
  environment, `.python-version` says 3.11, and `uv sync` builds it in
  `.venv` in one command; every gate runs as `uv run ...`
  (CONTRIBUTING.md). The `dev` dependency group is the `dev` extra plus pip
  and setuptools, which the scaffold acceptance test installs with. Nothing
  changes for anyone installing alhazen: the package metadata, its extras
  and `pip install alhazen-vision` are as before, and CI's test matrix still
  installs with pip. A release now commits `uv.lock` with the version bump,
  and CI fails when `uv.lock` no longer matches `pyproject.toml`.
  The Python is 3.11 rather than newer because PsychoPy on Windows requires
  pyWinhook, whose wheels stop at 3.11; on 3.12 it needs a C compiler.
- **The "PsychoPy is not installed" error says how to install it with uv**
  (`uv sync --extra psychopy`, in the project) as well as with pip.

## 2.8.0 - 2026-10-04

### Added

- **A heatmap payload is checked before it is sent:
  `alhazen.live_monitor.heatmap.check_heatmap`.** It refuses, with
  `SessionError` naming the field, maps of different shapes or with ragged
  rows, a cell that is neither a finite number nor `null`, edges that are
  missing, not strictly increasing or the wrong length for the matrix, an
  unknown scale or only one of the two, a log axis with an edge at or below
  0, a unit that is not text, and a colour range that is empty, the wrong
  way round, or a `vmin` with no `vmax`. It is public and strict so that an
  experiment calls it in its own tests. `live_monitor_state()` runs it on
  every extra panel whose form is `heatmap`; called directly it raises, and
  with the new `on_invalid_panel` reporter — which the session runner
  passes — it draws the panel as a red card saying *Malformed map:* and the
  problem instead. So during a session a malformed heatmap, however it got
  that way (a flat surface's colour range, a NaN), logs one ERROR in
  session.log per panel and problem, shows the card on the live page and in
  the saved `figures/live_monitor.html`, and never stops the recording. Such
  a map used to reach the page as a card saying only "Malformed map", and a
  NaN in one broke the live page's reading of every update. rf-mapping's and
  mbri's heatmaps pass unchanged.

- **The live monitor's heatmap draws real axes, takes a colour range, and
  says what its units are** (docs/live_monitor.md, "The heatmap form"). A
  heatmap payload can give `x_scale` and `y_scale` (`"linear"` or `"log"`)
  beside its edges in real units, and the page then draws ticks, tick labels
  and axis titles: both ends of each axis labelled with their values, round
  values between (1, 2 and 5 of each decade on a log axis, where they fit),
  no two labels touching. A log axis places everything at log10 of its
  value. The map is drawn square unless both axes are linear and give the
  same unit, where a unit up stays as long as a unit across. The hover
  readout and the table give each cell's centre on its axis's own scale —
  the geometric mean of its edges on a log axis — so they read what the
  ticks read there. `x_unit`/`y_unit` follow the coordinates in the hover
  (`11.3 dva/s, 0.775 dots/dva²`) and name the table's columns. `vmin` sets
  the bottom of the colour scale (0 when left out, as before). Exported SVG
  and PNG figures keep the axes. mbri's posterior slice can now be sent in
  its real units instead of on a 0–1 grid with its ranges written out in
  words.

### Changed

- **A heatmap value outside its colour range is no longer clipped in
  silence.** It is still drawn in the colour of the end it passed; now the
  colourbar grows an arrow-head at that end, the legend says how many cells
  went past and how far (*3 cells below the colour range (lowest −0.12)*),
  and the cell's hover readout says so. A heatmap in the 2.7 form whose
  values all lie inside 0 to `vmax` — every rf-mapping map — draws exactly
  as before, cell for cell, label for label, hover and table included, and
  keeps the "dva" its hover readout writes; `tests/js/heatmap.test.mjs`
  pins that against drawings recorded from the 2.7.0 renderer. One with
  values outside its range (a slice dipping below 0) gains these marks and
  nothing else.

### Fixed

- **An exported heatmap figure has its cells.** Each cell of a heatmap is
  both the painted mark and its own hover target, and the figure export
  dropped every hover target — so in 2.7.0 a heatmap's SVG and PNG exports
  were an empty frame over a colourbar. A hover target that
  carries its own fill is now kept as the mark it is; the invisible hover
  targets of every other chart are still left out.

## 2.7.0 - 2026-10-04

### Added

- **A rig says whether real data may be collected on it: `real_data:`**
  (`RigConfig.real_data`, docs/rigs.md §5). `false` makes it a *development
  rig* — a machine for writing, trying and rehearsing an experiment. alhazen's
  shared `laptop`, `mac` and `lab-rehearsal` say `false`; `lab` and `vpixx`
  say `true`. The default is `true`, so a rig file that does not say collects
  exactly as before, and a rig that `extends` a shared one inherits its
  answer like any other setting it does not mention. `alhazen new` writes
  `real_data: false` into the Mac rig it scaffolds and `real_data: true` into
  its lab rig. The value is part of the merged rig, so the snapshot's
  `config.rig` records it.

### Changed

- **Run mode refuses a development rig, before anything is written.** Every
  experiment's run.py starts on the shared laptop when a command names no
  `--rig`, and run mode drove it as written: a forgotten `--rig` opened a
  fullscreen window, filed a run under the real `data/v<version>/`,
  registered the subject, got no gaze (a gaze-contingent task looped on
  `NO_FIXATION`), and an experiment whose params hook carries state across
  sessions loaded and re-saved that subject's real state. Now a run-mode
  session on a rig whose settings say `real_data: false` — alhazen's
  `laptop`, `mac` or `lab-rehearsal`, or an experiment rig extending one —
  is refused as soon as the rig is read: before the params are loaded, before
  the subject prompts, before the params hook, before any folder, registry
  row, database row, window or device. It exits 2 with `CANNOT RUN:`, names
  the rig, says no `--rig` was given when that is what happened, lists the
  rigs here that collect real data (`--rig lab or --rig vpixx`), and names the
  deliberate exception: the experiment's own rig file saying `real_data:
  true` (for the laptop, `configs/rig-laptop.yaml` with `extends: laptop`),
  which is version-controlled and copied into every run it records. There is
  no flag for it. `build_mode_session` refuses the same session with a
  `ConfigError`, for code that starts one itself (`build_session`, which
  takes no mode, is unchanged). Measure, demo, movie, simulate and test run
  on a development rig exactly as before. Not deprecated first: the
  refused command only ever recorded a session with no tracker into the real
  data root, and every deliberate use stays possible through the rig file.
- **A session refused at its start leaves no run folder behind.** The checks
  that can only run once the run folder exists — the window refused because
  its drawing surface is not the rig's size (another machine's screen,
  Windows display scaling), a refresh rate that disagrees, a rig naming an
  event the task does not declare, a tracker or spike source that will not
  connect, a scheduler that refuses, `validate_after_break` with no tracker —
  left the folder there, empty, and its run number spent; so did the runner's
  own refusals before the snapshot (the registry changed since the build, a
  snapshot that cannot be written). Now the build, and the runner's teardown
  for a session whose snapshot was never written, remove the folders
  `SessionPaths.create` made for the run — the run folder, its `figures`,
  and each level above that did not exist, the data root included — deepest
  first, only while they hold nothing it did not make, after the window and
  the devices are released. A folder that holds anything else is left whole,
  with a WARNING saying what is in it: alhazen never deletes a file. The data
  root is left as the session found it.
- **`recording_pointer.yaml` is written right after the snapshot**, by
  `SessionRunner.run()`, instead of by `build_session` — still before trial 1,
  still hashed by the manifest. Written by the builder, it was left behind
  in the folder of a build refused after it (a tracker that would not
  connect), and that folder, holding a file, then refused its run number.
  `SessionRunner` takes `recording=` (a `RecordingSystem`, default None) for
  it; `build_session` passes the rig's.
- **The workspace refuses a Run launch on a development rig, and says so
  first.** Its Rig menu opens on the laptop. A **Run experiment** launch on a
  rig that says `real_data: false` is refused by the launcher before a run
  record or anything else is written, with the words the session would use
  and the Rig menu's collecting rigs by name; the page shows it in its error
  banner. Before the click, the rig summary adds **Real data: refused** and
  the note under the launch button warns that the launch will be refused and
  what to choose instead (it warns; it does not disable the button).

## 2.6.0 - 2026-10-04

### Changed

- **`alhazen new`'s run.py starts on the laptop rig.** A command with no
  `--rig` ran on the scaffolded `configs/rig-mac.yaml`, by path, although
  run.py's own docstring said the default was the laptop. It now passes
  `default_rig="laptop"`, the rig name the lab's experiments pass: the
  experiment's own `configs/rig-laptop.yaml` if it adds one, else alhazen's
  shared laptop (the scaffold writes none, so a new experiment starts on the
  shared one). `--rig mac` still reaches the scaffolded Mac file. run.py's
  docstring, the scaffold's README, docs/getting-started.md, and the
  `default_rig` examples in docs/modes.md and docs/rigs.md say so. A run.py
  already scaffolded keeps the default it was written with.

- **`HoldFixation(duration_record_key=...)`: each hold records its drawn
  duration under a name of its own.** Every `HoldFixation` wrote
  `hold_duration_s`, so a trial with two holds — kde-vergence's jittered
  foreperiod, then a fixed baseline with the stimulus up — kept only the
  second: the trials file never held the foreperiod the subject actually
  waited, and nothing said so. The default is still `hold_duration_s`, so a
  trial with one hold writes what it wrote; give the second hold another
  name (`duration_record_key="baseline_hold_s"`). The name must be a plain
  identifier (letters, digits, underscores, not starting with a digit) and
  not one of the columns alhazen writes itself
  (`core.trial.TRIAL_RECORD_COLUMNS` — most are written after the phases
  run, where the hold's value would be replaced unseen); anything else is
  refused when the phase is built. Keyword-only.
- **The same for the three other phases whose columns had fixed names**,
  each keyword-only and checked the same way, each default the name it
  wrote: `AcquireFixation(latency_record_key=...)` (`acquire_latency_s`), for
  a trial that acquires fixation twice; `FrameSequence(record_prefix=...)`
  (`sequence`: `sequence_frames`, `sequence_break_frame`), for a trial with
  two sequences; `AdjustmentLoop(record_prefix=...)` (`adjustment`:
  `adjustment_turns`, `adjustment_s`), which with `value_record_key` lets two
  adjustments in one trial keep all their columns. No experiment runs two of
  these in a trial today. The phases whose columns were already renamable
  (`StimulusResponse`, `LandingCheck`, `LandingSample`, `ResponseWindow`,
  `TrialFeedback`) are unchanged.

### Deprecated

- **A `HoldFixation` writing a column the trial's record already holds**,
  and the same for `AcquireFixation`, `FrameSequence` and `AdjustmentLoop`
  (every column each writes, `AdjustmentLoop`'s `value_record_key` one
  included). It still writes, replacing the value as it always did, and emits a
  `FutureWarning` naming the column and the argument to change: "HoldFixation
  writing its 'hold_duration_s' column over a value the trial's record
  already holds is deprecated since alhazen 2.6 and will be removed in 3.0;
  use a different duration_record_key for each HoldFixation in the trial
  instead. An earlier phase of this trial — most likely another HoldFixation
  — or the trial's condition or build_trial wrote 'hold_duration_s' first,
  and that value is lost from trials.csv; alhazen 3.0 will refuse it". The
  record is built fresh for every attempt and the hold writes once, when it
  starts, so a name already on it was written earlier in the same attempt:
  a trial with one hold never warns. A `FutureWarning` for the reason the
  missing `--task` one is: the code to change is the experiment's
  `build_trial`, outside `__main__`, where a `DeprecationWarning` is hidden.
  Its text is the same on every trial, so it prints once per session. 3.0
  refuses the trial.

## 2.5.0 - 2026-10-03

### Changed

- **A phase of d seconds is on screen for d — every timed phase is one
  frame shorter than before.** The engine flips every frame a phase draws,
  and the library's phases compared their clock with their duration *after*
  drawing, so the frame on which the answer became yes was still shown: a
  phase lasted `ceil(d·hz) + 1` frames. A 600 ms hold was 73 frames
  (608.3 ms) at 120 Hz and 100 (606.1 ms) at 165 Hz, and at an exact
  multiple one frame more again whenever the clock's floating-point sum
  landed a hair short of it. `StimulusResponse` and `ResponseWindow`, which
  timed their timeout from their own first flip, were one frame longer
  still. Now a phase of duration d shows d·hz frames, rounded to the
  nearest frame (half a frame up): the next phase's first frame — or, at the
  end of a trial, the empty frame that takes the stimulus off — appears d
  after the phase's first frame. 600 ms is 72 frames at 120 Hz and 99 at
  165 Hz. Each timed phase is one frame shorter: 16.7 ms at 60 Hz, 8.3 ms
  at 120 Hz, 6.9 ms at 144 Hz, 6.1 ms at 165 Hz; a `StimulusResponse` or
  `ResponseWindow` timeout two frames shorter; and a duration that is not a
  whole number of frames can lose one frame more, because it now rounds to
  the nearest frame rather than up (100 ms at 144 Hz is 14 frames, was 16).
  Every trial is shorter by the sum. Events were stamped with the real flips
  before and still are, so recorded times were right; what was wrong was
  what stayed on screen.
  - The phases: `HoldFixation` (its duration, jitter included),
    `StimulusResponse` (timeout), `AcquireFixation` (timeout, and each half
    of the blink cycle), `LandingCheck` (timeout), `LandingSample` (dwell,
    and `max_wait_s`), `ResponseWindow` (timeout), `AdjustmentLoop`
    (timeout), `Blank`, `Feedback`, `TrialFeedback`. `AcquireFixation`'s
    timeout already ended before drawing, and changes only where the nearest
    frame and the next one differ. `FrameSequence` counts frames and is
    unchanged. Phases that end on a condition — gaze arriving or leaving, a
    key, a commit, a settled eye — still show the frame they saw it on.
  - A response is counted when it is read by the frame its timeout runs out
    on, which is not drawn: up to one frame before the timeout. Before, a
    departure or a key read *at* the timeout still counted, with the
    stimulus up two frames past it. `rt_ms` is measured as before.
    `ResponseWindow`'s deadline is now counted from `on_enter`, with or
    without an onset event (it ran from the cue's flip). `LandingSample`
    judges the landing on the same sample as before, the one read `dwell_s`
    after saccade onset.
  - When a body phase's time runs out with an Outcome — a response timeout —
    the closing phase draws that frame, so `TrialFeedback` follows the
    stimulus with no blank frame between. With no closing phase the engine
    shows the frame empty: the flip on which the stimulus goes off, stamped,
    in frames.csv, and carrying that frame's events (a `LANDED`).
  - `TrialFeedback(duration_s=0)` shows no colour; the record, the
    `FEEDBACK` event and the beep still happen.
- **`Duration.n_frames` rounds a duration exactly half-way between two frame
  counts up.** It rounded to the even count, so at 165 Hz, where every odd
  multiple of 100 ms is an exact half, 500 ms was 82 frames and 700 ms 116.
  500 ms is now 83. It shares the one rounding function with phase timing
  (`config.models.whole_frames`), so a phase given `Duration.seconds(hz)`
  lasts exactly `Duration.n_frames(hz)` frames.
- **`HoldFixation` refuses a `jitter_s` larger than its `duration_s`.** Some
  draws would have been negative: trials with no foreperiod at all.
- **Nothing promises a default task any more.** run.py's `--task` help and
  its generated description say `--task` is required (in every mode but
  measure, which runs no task) and what happens without it until 3.0, where
  they used to say `(default: X)` and "without it, X". The workspace's Task
  menu says every launch names the chosen task, not "X runs when no task is
  named". `alhazen new` prints, and its run.py, README and rig files show,
  every command with `--task`.
- **The workspace names a one-task project's task.** A mode launch of a
  project whose run.py declares one task sends `--task <name>`, the name the
  task's parameter schema reports (`x-alhazen-task`, new in
  `alhazen.cli.workspace_schema`), when the project's alhazen is 2.5 or later;
  an older one's run.py would refuse the flag, and is sent none, as before. A
  `--task` in the extra arguments names it instead. A name that cannot be read
  refuses the launch, saying to type `--task <name>` there. A project with a
  Task menu was already sent the chosen task on every launch.
- **The workspace's Rig menu opens on the laptop.** It used to open on the
  experiment's own mac, else alhazen's shared mac, else the first rig listed.
  It now opens on the experiment's own laptop (`configs/rig-laptop.yaml`,
  which hides the shared one of that name), else `alhazen/laptop`, else the
  first rig listed; a mac is chosen from the menu. docs/workspace.md says so
  under "Configure and run".

### Added

- **The same rule for an experiment's own phases:**
  `TrialContext.time_up(since, duration_s)` — has a duration that started
  at `since` run out, in whole frames counted by the clock? — and
  `TrialContext.end_undrawn(then)`, which ends the phase with `then`
  (`PhaseAction.ADVANCE` or an Outcome) without showing the current frame.
  The engine does not flip a frame a phase ended undrawn: the next phase is
  entered and draws it, with the frame's commands, health checks and inputs
  taken once. `TrialContext.frame_period_s` is the frame they count in, set
  by the engine on every trial from its frame monitor (the measured refresh
  rate) or, without one, from the display; `SimulatedDisplay.frame_period_s`
  reports one, as `FakeDisplay` already did. docs/architecture.md §2.3 has
  the rule, the rounding, dropped frames and the simulated display.

  **What an experiment must do for its own phases.** A phase that times
  itself — `if ctx.clock.now() - self._t0 >= d: return ...` after drawing —
  keeps the old, one-frame-longer timing until it changes. Move the check to
  the top of `on_frame`, before anything is drawn, as
  `if ctx.time_up(self._t0, d): return ctx.end_undrawn(then)`, with
  `self._t0 = ctx.clock.now()` in `on_enter`. A phase that subclasses a
  library phase inherits the fix. A frame-by-frame model of a trial (a
  movie, a preview) that counts `ceil(d·hz) + 1` frames per phase must count
  `round(d·hz)`, and a test that pins the old counts must change with it.
- **`--task` for a run.py with one task.** `run_experiment(task_class=...)`
  puts `--task` on run.py's parser, with the task's `name` as its only
  choice, as `tasks=` always did with the table's keys: every session names
  its task (the owner's rule, 2026-10-02), so
  `python run.py --task amodal-averaging --mode demo` now works where it was
  refused as an unknown argument.

### Deprecated

- **`TrialContext.time_up` on a context with no `frame_period_s`.** Only a
  phase stepped by hand in a test, with no engine, meets it; it falls back
  to `ctx.dt` and warns, and from 3.0 the period is required. Set
  `ctx.frame_period_s` where the test builds its context.
- **A run.py command without `--task`** (every mode but measure). It still
  runs what it ran — `default_task=`, else the first task declared; the one
  task of `task_class=` — and emits a `FutureWarning` naming that task:
  "running run.py without --task is deprecated since alhazen 2.5 and will be
  removed in 3.0; use --task mib-search instead. This session runs
  mib-search, run.py's default_task; alhazen 3.0 will refuse a command that
  names no task". A `FutureWarning` because the person who must change is
  whoever typed the command, and Python always shows one; a
  `DeprecationWarning` raised outside `__main__` is hidden. 3.0 refuses the
  command.
- **`run_experiment(default_task=...)`**: warns whenever it is passed ("the
  'default_task' argument is deprecated since alhazen 2.5 and will be removed
  in 3.0; use --task on every command line instead") and still chooses until
  3.0. The workspace still reads it to choose which task its Task menu opens
  on.

## 2.4.0 - 2026-09-29

### Added

- **`alhazen.modes.gaze_noise.GazeNoise`: a simulated eye that is never
  still.** Every experiment's simulated subject wrote the point it meant to
  look at straight into its gaze samples, so the eye held the same pixel for
  a whole fixation and the live monitor's gaze trace was a flat line.
  `GazeNoise(rng).offset_dva(t)` is what a real gaze signal adds, in
  degrees: a slow drift pulled back to the fixated point (0.15° per axis by
  default, time constant 0.5 s), about one microsaccade a second (0.3°
  typical, aimed roughly back at the point) and the tracker's own noise on
  every sample (0.02°). The subject adds it to its aim on every sample. Exact
  at any frame rate; a long gap is crossed at once; a clock that runs
  backwards and a negative, infinite or NaN size are refused by name; every
  size 0 is a still eye; `describe()` gives the settings for the snapshot.
  docs/modes.md, "A subject whose eye is never still".

### Fixed

- **A simulated subject draws from the session's seed.** With no `--seed`
  (every run the workspace starts), simulate mode handed
  `Task.simulation()` the seed 0 while the session drew its own. So every
  unseeded rehearsal had the same subject making the same latencies,
  landings and lapses, and re-running with the printed
  `--seed N repeats it` repeated the session but changed the subject. The
  seed is now resolved once in `build_mode_session`, before the simulation is
  built, and the same number reaches the subject, the session and the
  snapshot.

## 2.3.0 - 2026-09-29

### Added

- **`python -m alhazen …`** runs the same command line as the `alhazen`
  script (`alhazen/__main__.py`). On Windows it is the way to start the
  dashboard: a running `alhazen.exe` is a locked file, and reinstalling
  alhazen while one runs failed part-way and could leave alhazen uninstalled
  from the environment. docs/workspace.md says so where it shows the command.
- **The eye tracker can be validated again at every block break.**
  `BlockConfig.validate_after_break: true` (off by default, beside `breaks`)
  ends each break between blocks with the pause menu's own validation. SPACE
  on the rest screen, or the live monitor's Resume, runs it before the next
  block's first trial, and the SPACE row and the notice say so. One that
  passes starts the block. One that does not leaves the failed-validation
  heading up (amber, C recalibrates, V validates again) until the
  experimenter resumes on it, which is recorded as `on_failed_validation` in
  RESUMED and a WARNING in the log. ESC in the walk brings the rest back, and
  a validation already run during the break counts. The result goes where
  every validation's does: the VALIDATION event, the live monitor, and
  `session.log`, whose break line says the validation follows. A simulation
  cannot hang on it: with no keyboard, or a rest that ends by itself, the walk
  advances by itself and a failed result is resumed on at once. Refused
  loudly: without `breaks` (when the params load), on a session with no eye
  tracker (`CANNOT RUN`; the test-mode mouse and the simulate-mode autopilot
  stand in as for the rest of the calibration flow), and for a task whose own
  `make_source` builds a `BlockPlan` without passing the setting on.
  `BlockPlan(validate_after_break=)` and its read-only property,
  `paradigms.config.validate_after_break_paths`, `build_pause_menu(resume_validates=)`
  and `EyeTrackerMonitor.validate(advance=)` are new. docs/eye-tracker.md,
  "Validation at block breaks".
- **A session prints its seed before trial one**, and how to repeat it:
  `seed: 2718281828 (drawn for this run; --seed 2718281828 repeats it)`, or
  `seed: 5 (as given with --seed)`. The snapshot and `session.log` recorded it
  already, but both are read after the session. `SessionRunner.seed` returns
  it.

### Changed

- **The workspace draws a fresh seed for every session.** Its Random seed
  field started at 0 and every launch sent `--seed 0`, so every session
  started from the dashboard had the same trial order, jitters and, in
  amodal-averaging, block order. The field now starts empty (*new each run*).
  An empty field sends no `--seed`, and the session draws a seed and records
  it, as the command line does; a typed seed is sent, to repeat a session.
  `Launch.seed` is `int | None`, default None. Demo and movie say they use 0
  when the field is empty (their command-line default); measure and the
  experiment's scripts hide the field and send no seed. The history and the
  run summary show each session's seed: the one typed, or the one it drew,
  read from its console (`seed N`, or `seed new` until it has said), and
  `run.json` keeps it as `seed`. Runs recorded before show the seed their
  command passed.

## 2.2.1 - 2026-09-29

### Fixed

- **The TRACKPixx3 backend named VPixx's eyes backwards.** It read the
  device's gaze report left eye first, following pypixxlib's docstring for
  `TRACKPixx3.getEyePosition`. Everything else puts the right eye first:
  VPixx's calibration calls (the backend's own calibration plot always read
  them right first), VPixx's recording, which files that first pair under
  `Right Screen X/Y`, and the device's own calibration fits. On the
  amodal-averaging pilot (`eye: left`, 128 completed trials) the session's
  online gaze matches the file's `Right Screen X/Y` to a median 0.049° and
  its `Left Screen X/Y` only to 1.46°. Every per-eye array the backend reads
  is now split in one place, `NATIVE_EYE_ORDER = ("right", "left")`: the gaze
  read, the raw-vector check, the pupil sizes behind the `eyes:` line and the
  calibration plot.
- **`eyetracker.eye: left` now tracks the eye VPixx calls left: a different
  camera channel from the one the same config tracked before 2.2.1.** A rig
  that wants to keep tracking the channel its sessions have tracked so far
  (the pilot's) sets `eyetracker.eye: right`. The shared `vpixx` rig still
  says `left`.
- **Every trial's mark names its columns**, `EYE_USED left file:Left`, so a
  run says which channel it tracked in the file's own words. The eye is still
  the mark's second word.
- **The ViewPixx reader reads runs recorded before 2.2.1 correctly through
  their mark.** An `EYE_USED` without `file:` was written by the old naming,
  so `EYE_USED left` is read from the file's `Right` columns, the channel that
  session tracked, and an INFO line says so; a mark with `file:` is read as
  it says. An explicit `read_run(eye=...)` always names the file's own side,
  and `read_run_binocular` is unchanged, so a vergence computed from it is
  unchanged too. The new public `file_columns(side)` names every per-eye
  column the device writes (screen position, pupil, blink, fixation,
  saccade, eye vectors) for code that reads the device's own flags directly.
  An `EYE_USED` mark the backend could not have written is now a `DataError`
  naming the file, where a bare `EYE_USED` used to raise `IndexError`.

  Still open: whether VPixx's `left` is the subject's left eye.
  [eye-tracker.md](docs/eye-tracker.md#which-eye-is-which-on-a-trackpixx3)
  has the cover-one-eye rig test, which now checks VPixx's own naming.

## 2.2.0 - 2026-09-29

### Added

- **The workspace warns before a launch that needs PsychoPy the project's
  interpreter does not have.** Registration now records the interpreter's
  PsychoPy version (`psychopy_version`; looked up, never imported), and the
  launch footer names the interpreter and the fix for demo and measure, and
  for test, run and windowed simulate on a PsychoPy rig. An older
  registration says "re-register to check". It warns; it does not block.

### Changed

- **Dark mode is black**, in the colours of the owner's VS Code theme
  (*Deepdark Material Theme | Full Black Version*): a #080808 page, #0c0c0c
  sidebar and cards edged in #3d3d3c, #00a4f3 buttons and links, and the
  selected experiment in yellow on grey (#f3c900 on #212121). Where the theme
  falls under WCAG AA the page departs from it as little as it can: near-black
  text on the blue button (white is 2.8:1), an error red lightened to
  #f64262, and #6d6d6d field borders. Auto (with a dark system) and Dark are
  the same palette; light mode is unchanged. `workspace.css` names the theme
  key behind every colour, and a test checks every text and border pair in
  both palettes.
- **The logo's A is the Ouchi figure.** The upright bricks are now painted
  inside the letter A itself (Nunito's A at weight 800, as an SVG path), on
  the horizontal-brick ground; the disc and the solid letter over it are
  gone. The sidebar logo is 56 px (was 44). The favicon (`/favicon.svg`) is
  the same drawing with bricks 7/4 as wide, so the A survives a browser
  tab's 16-32 px.
- **A missing PsychoPy is one clear error, not a traceback.** Demo imported
  `psychopy.core` before opening its window, so an interpreter without
  PsychoPy died in a raw `ModuleNotFoundError`. Every mode that opens a
  window now reports `CANNOT DEMO/RUN/MEASURE/CALIBRATE:` with the
  interpreter's path and `"<python>" -m pip install "alhazen-vision[psychopy]"`
  (the old message said `alhazen[psychopy]`, which is another project's name
  on PyPI). A PsychoPy that is installed but fails to import is told apart.

### Removed

- **The Data view's quick plots are gone for now.** The Plot card under the
  table (mean ± SEM per x, scatter, histograms, grouping, Save figure (SVG))
  and its script, `assets/workspace_plot.js` (and its route,
  `/workspace_plot.js`), are removed; tables, run records, `figures/` images,
  the saved live monitor link and pooling stay. The plotting code is in the
  history at 2.1.1 (commit `fec038c`), should it come back. Numeric columns
  still sort by value: the two rules the table used from the plot (what a
  cell's number is, and when a column is numeric) now live in
  `assets/workspace_data.js`.

### Fixed

- **A `null` in a rig that extends a shared one now removes that setting**, as
  docs/rigs.md always said. It used to be stored as None, which still counted
  as "given": a rig switching the shared lab's frame QA to `policy: warn`
  could not take away the lab's `max_dropped_fraction`, and frame QA refuses a
  threshold its policy never reads. `devices: {reward: null}` loads as before.

- **Windows display scaling no longer shrinks the window.** The PsychoPy
  backend declares the process DPI-aware before the window opens; at 150 %
  scaling a 2560x1440 panel used to give a 1707x960 window, which the
  framebuffer check refused.
- **Text works on Windows with PsychoPy's pyglet 1.4.11.** pyglet declares a
  GDI+ call's buffer as unsigned bytes and passes signed ones, so the first
  TextStim failed with `ctypes.ArgumentError`; the backend repairs that one
  declaration, only when it is the broken one.
- **The dashboard no longer prints a traceback when a browser tab goes away
  mid-response on Windows.** `ConnectionAbortedError` (WinError 10053) was
  not caught and led to a second write to the dead socket; the whole
  `ConnectionError` family is now caught, and a refusal whose write fails is
  dropped.


## 2.1.1 - 2026-09-29

### Fixed

- **The Data view's plot was black in the light theme.** It filled its
  background with `--white`, a colour 2.1.0's theme work renamed to
  `--surface`; an undefined colour leaves an SVG fill black. A test now
  checks that every colour the Data view uses is one `workspace.css`
  defines.
- **The Data view repeated the page's heading** (the experiment's name and
  "Data" twice); it now has one line saying what it shows.
- **The data-folder picker names rigs the way the Rig menu does**
  (`<experiment>/<rig>`, `alhazen/<rig>`), leaves out a shared rig the
  experiment's own rig hides, and moves the list of rigs from the option,
  where it was cut off, to the line under the picker.

## 2.1.0 - 2026-09-29

### Added

- **Experiment titles.** An experiment may declare its display name in its
  `pyproject.toml` as `[tool.alhazen] title = "Amodal averaging"`;
  `alhazen.config.experiment.experiment_title(root)` reads it (and the slug,
  the `[project] name`) from the file without importing the experiment. The
  workspace shows the title in the sidebar, the heading, the breadcrumb and
  the browser tab, with the slug in small print; a title that is not a
  non-empty string is reported under the heading instead of stopping the
  page. `Workspace.describe` gains `title`, `slug` and `title_error`.
- **Qualified rig names.** `--rig <experiment>/<name>` (e.g.
  `amodal-averaging/lab`) names the experiment's own rig and never a shared
  one; another experiment's name, or one that cannot be checked because no
  experiment folder is found, is refused with the right name. Bare names and
  paths keep their meaning. `RigRef.qualified(experiment)` spells a rig this
  way, and `alhazen rigs` lists every rig by it.
- **Run experiment / Data views** in the workspace sidebar, per experiment,
  remembered per experiment; the Data view's content is `workspace_data.js`'s.
- **Dark mode** for the workspace: Auto (follows the system), Light or Dark,
  remembered in the browser.
- **A new logo**: an A over the Ouchi illusion (bold 4:1 bricks, and a
  disc of the same bricks turned 90° and shifted by half a brick), inline in
  the sidebar and served as the tab's icon, `/favicon.svg`.
- **The workspace's own font**, Nunito (SIL Open Font License; a Latin
  subset of the variable font, 40 KB, with its OFL.txt), shipped as package
  data and served at `/fonts/Nunito-latin.woff2`; the CSP names
  `font-src 'self'`.
- **The experiment workspace has a Data view** for saved sessions
  (`alhazen/cli/workspace_data.py`, `assets/workspace_data.{js,css}`,
  `assets/workspace_plot.js`; docs/workspace.md §Data). For one experiment it
  lists the data folders its rigs write to — each rig's merged `data_root`
  and its `-rehearsal` sibling, labelled with the rigs and real or rehearsal —
  and the runs in the chosen one, in the 2.0 layout and the one before it,
  with filters by version, subject and task. A run opens as a readable
  summary of its `session.json`, its files, viewers for its text records
  (`session.json`, `config_snapshot.yaml`, `rig.yaml`, `params.yaml`,
  `report.yaml`, the tail of `session.log`), its `figures/` images and a link
  to its saved live monitor page. Its trials (or events, frames, paradigm)
  table loads sortable and filterable, pooled across checked runs with
  `run`, `subject` and `session` columns added, at most 50 000 rows (said
  when cut). Quick plots — mean ± SEM per x (a proportion for a True/False
  y), scatter, histograms — are drawn as SVG, grouped by any column, and
  saved as `.svg`. Everything is read-only, confined to the folders the
  server computed, and every failure is said in the view. The view is shown
  by the page's navigation through `window.WorkspaceData.show/hide`.
- New GET routes, token-checked like the others: `/api/data/{roots,runs,run,
  text,table,page}` and `/data/file` (figures, served under a sandboxing
  CSP). `/data-page/<ticket>` opens a saved monitor page through a
  two-minute ticket rather than the API token, under its own CSP (inline
  script and style only; no requests, frames or forms).
- **A run folder records the command its session was started with.**
  `session.json` gains `command`: the program, then the arguments exactly as
  the command line parser received them, as a list — `run.py` written
  relative to the experiment's folder, `alhazen run` as `alhazen`, `run`, …;
  null for a session built in code. The snapshot carries the same list as a
  top-level `command` key beside `config` and `provenance`. `build_session`
  takes it as `command=`, and run.py (`run_experiment`) and `alhazen run`
  pass it. `session.json` stays schema 1: the field is added, and readers of
  schema 1 ignore keys they do not know.
- **A rig that `extends` a shared rig is also recorded whole.** Beside
  `rig.yaml`, still the named file byte for byte, a run folder now holds
  `rig-merged.yaml`: that file merged over the shared rig as the session
  loaded it, with the monitor's registration name written in, so the folder
  says what the machine was without the alhazen that shipped the shared
  half. Written with the rest of the record (all or none), listed in the
  manifest, and named in `session.json` as `files.rig_merged` (null for a
  rig that extends nothing, whose `rig.yaml` is already whole). The
  run-directory layout gains the name; `tests/fixtures/contracts.json`
  records it. `docs/data.md` §2 and §3 describe both.

### Changed

- **The workspace's Rig menu** names every rig with its owner
  (`amodal-averaging/lab`, `alhazen/mac`), in the menu, its summary and the
  run history, and leaves out a shared rig the experiment's own rig of the
  same name hides. The rig's facts under the menu are a short list of labels
  and values (Screen, Size, Display, Live monitor, Rig — with the shared rig
  it extends). Rig has its own section above the task parameters.
- **The parameter file menu** is now the **Task parameters** heading's menu,
  shows short names (`pilot` for `configs/task-pilot.yaml`), and has no
  "Task defaults" entry: it opens on the task's own file, else `task.yaml`,
  else the first file (with a task table: only the task's own file, and
  "No file" for a task whose entry names none), and every launch with a
  file sends its parameters. An
  experiment with no parameter file says its task runs on the defaults in its
  code.
- **Larger, friendlier type** in the workspace (16 px body in Nunito, no text under 13 px but badges), colours on theme
  tokens with WCAG AA contrast, the "01 — SETUP" label gone, and a sidebar
  whose background runs the page's full height.
- `dashboard.py`'s static assets are one table (`PAGE_ASSETS`), and a
  response's Content-Security-Policy can be chosen per route (`PAGE_CSP`
  stays the default for everything else).
- **The shared `laptop` rig is now the development laptop's own panel on
  Windows.** `rig-laptop.yaml` describes the Windows 11 laptop the
  experiments are written on: its built-in 2560×1440 panel at 165 Hz,
  38.0 cm wide (the EDID figure, rounded to the cm — measure it), still
  `screen_index: 0`, with the ultrawide beside it (Windows' screen 2) off
  limits. Its comments now explain why the file carries native pixels under
  Windows' 150 % display scaling, what 165 Hz does to durations (a
  millisecond duration is a different number of frames than on the 120 Hz
  lab rig), and why `warmup_flips: 240` and `mark_trial` still hold. The
  previous numbers (4096×2304 at 120 Hz) described the Linux machine it
  replaced; an experiment extending `laptop` inherits the new panel.

## 2.0.1 - 2026-09-28

### Fixed

- **A data folder used by alhazen 1.x no longer stops the first 2.0
  session.** Its `experiment.sqlite3` (schema 2) was refused before the
  session with "move or delete the file", so every rig with existing data
  needed a hand step first. `ExperimentDatabase.check_schema` now does that
  step: it renames the old database beside itself to
  `experiment.schema2.sqlite3` (never overwriting an earlier one; kept, not
  deleted), logs it on the console, and the session starts a new database.
  Nothing is lost: the database is a mirror of the run folders beside it, and
  each subject's `training_state.yaml` is its own file. A database from a
  newer alhazen is still refused, untouched. `check_schema` returns where an
  old database went.

## 2.0.0 - 2026-09-28

### Changed

- **Breaking: every run is filed under its experiment's version.** A run
  folder is now `<data_root>/v<version>/sub-<ID>/ses-<NNN>/run-<NN>_task-<name>/`
  (and the same under the rehearsal root for `test` and `simulate`), so data
  recorded by two versions of a protocol never share a folder. The version is
  the `[project] version` of the `pyproject.toml` above the task's class
  (`alhazen.config.experiment.find_experiment`); `build_session` and
  `build_mode_session` take `experiment_version=` (and `experiment_name=`) to
  give one explicitly, and a session wired from parts with no task and no
  version is refused with a `ConfigError` before anything is opened or
  written. Run numbers count within a version (`next_run` takes
  `experiment_version=`). `participants.tsv`, the experiment database and
  training state stay at the unversioned root: a subject spans versions. Runs
  recorded before 2.0 are not moved and are still read. `docs/data.md` is the
  new page on the layout, what each file is for, when to bump the version, and
  the migration: a script that globs `data/sub-*` finds none of the new runs.
- **Breaking: the version is recorded wherever the data goes.** The snapshot's
  provenance gains `experiment_name`, `experiment_version` and
  `experiment_version_source`; every trial row gains an `experiment_version`
  column (in `TRIAL_RECORD_COLUMNS`); the run manifest records it (schema 2 —
  a schema 1 manifest still verifies and keeps its number when a report is
  saved beside it); `session.log` names it; a trained subject's transition
  history names runs as `v<version>/ses-..._run-..`.
- **Breaking: experiment database schema 3.** A run's version is part of its
  identity — a `runs.experiment_version` column, the front of every `run_id`
  (`v0.5.0/sub-01/...`), and the unique key — because the same subject,
  session, run, task and day can be recorded under two versions, and schema 2
  mirrored only the first. `ExperimentDatabase.write_run` takes
  `experiment_version=`; `find_run` and `frame_snapshot` take it too, and
  refuse to guess between versions when numbers match runs of more than one.
  A schema 2 database is refused **before** the session starts
  (`ExperimentDatabase.check_schema`, asked by `build_session`) rather than at
  teardown after it: move it aside, and a new one is built from the next
  session.
- **Breaking: the live monitor's saved files are renamed** to the monitor's
  1.9 name: `figures/dashboard.html` is now `figures/live_monitor.html`, and
  `figures/dashboard_state.json` is `figures/live_monitor_state.json`. They
  kept the old names through 1.x because run-directory file names change only
  in a major version. Runs recorded before 2.0 keep theirs; a script reading
  the saved state looks for the new name and falls back to the old one
  (`docs/data.md` §6). The workspace's Live monitor note names both. The two
  names join the run-layout baseline in `tests/fixtures/contracts.json`.
- **Breaking, for code that builds these by hand:** `SessionPaths.create`
  takes `experiment_version=`, and `SessionRunner` requires
  `identity=RunIdentity(...)` (build_session supplies both).
- `alhazen run` reports a refusal from what is already on disk — a used run
  folder, an old database — as `CANNOT RUN:` with the file named, not a
  traceback.
- **The workspace lists `rig-<name>.yaml` files as rigs**, where it used to
  list any file under `configs/` whose name began with `rig` — measured gamma
  fits (`rig-lab_gamma.yaml`) included. A project's `rigs` in `/api/state`
  are now objects, `{name, source, path, shadowed, extends}`, not paths. A
  project registered before this has no shared rigs in its menu, and the
  page says so: save its Project settings to register it again.
- **A gamma fit or measure-mode report for a shared rig is kept in the
  experiment's `configs/`** (`configs/rig-lab_gamma.yaml`,
  `configs/measurements/`), where the experiment's own file of that name
  would be — never inside alhazen's installation, which a reinstall replaces.
  Both refuse, before measuring, where there is no `configs/` folder.
- **`alhazen run --task` loads the task before the rig**, because a rig name
  is looked up in the task's experiment: a misspelt task is now reported
  before a broken rig.

### Added

- **Shared rigs.** alhazen ships the machines several experiments share —
  `lab`, `lab-rehearsal`, `vpixx`, `laptop` and `mac`, taken from
  amodal-averaging's rig files with their comments — so an experiment no
  longer needs its own copy of each. They name no events: a session refuses
  a rig naming an event its task does not declare, so each experiment adds
  its own sync lines and photodiode events (below). See
  [docs/rigs.md](docs/rigs.md).
- **Rigs by name.** Every `--rig` — `alhazen run`, an experiment's `run.py`
  (and `run_experiment(default_rig=...)`), `validate`, `check-rig`,
  `calibrate`, `monitor` — takes a name: `lab`, `rig-lab` and `rig-lab.yaml`
  all mean the experiment's own `configs/**/rig-lab.yaml`, else alhazen's
  shared lab, and `alhazen/lab` is always the shared one. A path to a file
  still means that file. The experiment is the task's (the folder holding its
  `pyproject.toml`), wherever the command is typed; with no task, the current
  folder. An unknown name lists every rig and whose it is; two of the
  experiment's files with one name are refused, naming both.
- **`extends: <shared rig>`.** An experiment rig may build on a shared one and
  say only what differs: its settings are merged over the shared file's
  (sections key by key; values and lists replace; `null` removes) and the
  result is validated as one rig. Only shared rigs can be extended, and they
  extend nothing. An empty section (`devices: {}`) in such a file is refused,
  because merged it would keep everything the shared rig has.
- **`alhazen rigs [--project PATH]`** lists every rig `--rig` can name: its
  source (the experiment's or alhazen's), its file, what it extends and which
  shared rigs the experiment's own shadow.
- **A session records which rig ran**: the config snapshot's `sources` gains
  `rig_name` and `rig_source` beside `rig`, which is still the file.
- **`alhazen.config.rigs`** (public): `RigRef`, `resolve_rig`, `list_rigs`,
  `shared_rig_files`. `load_rig` merges `extends`, and takes
  `shared_rigs=` for a caller that must merge over another installation's
  shared rigs.
- **The workspace's Rig menu names rigs** — `lab`, not `rig-lab.yaml` — in two
  groups, *This experiment* and *Shared (alhazen)*, with a rig that extends
  one saying so and a shadowed shared rig spelled `alhazen/lab`. The shared
  rigs are the ones the project's own alhazen ships, recorded when the
  project is registered. The summary under the menu describes the merged rig.
  A shared rig launches as `--rig alhazen/<name>`; `run.json` records `rig`,
  `rig_name` and `rig_source`, and the history shows the name. A run folder's
  `rig.yaml` is the merged rig for one that extends, with the experiment's
  file kept as `rig-source.yaml`.
- **`session.json` in every run folder**: a compact identity card — the
  experiment, its version and where the version came from, the experiment's
  git tree, task, mode, subject, session, run, seed, date, creation time, the
  rig (name and source for a rig chosen by name, and its file) and params
  file, alhazen's version and tree, and the relative paths of the snapshot,
  manifest, copies and data files. `schema_version: 1`, pinned with the other
  on-disk schema versions.
- **Byte copies of the files a session started from**: `rig.yaml` and, when a
  params file was given, `params.yaml`, read when the session is built. They
  are written with `session.json` and the snapshot, before trial 1, all or
  none; the snapshot stays the authority on what ran (reduced trial counts, a
  params hook, a curriculum stage, a rig that extends another).
- **`alhazen.data.find_runs(data_root)`**: every run folder under a data
  root, in both layouts, each saying its version (None before 2.0), subject,
  session, run and task — what replaces a `data/sub-*` glob.
- **The subject's initials.** `--initials` on `alhazen run` and every
  `run.py` (`add_mode_arguments`): 1 to 5 letters, recorded uppercase.
  Required by `run` and `test`, the modes that name a real subject — prompted
  for like `--sub` and `--ses` when omitted at a terminal, refused with the
  same "not a terminal" message without one — and optional in `simulate`,
  `demo`, `movie` and `measure`; initials that break the rule are refused in
  every mode. `SessionInfo.initials` records them in the snapshot, and
  `session.json` too; `build_session` and `build_mode_session` take
  `initials=`. `participants.tsv` gains an `initials` column: the first
  session of a subject records them, a later one giving the same subject id
  with other initials is refused before any run folder, database row or file
  is written ("sub-01 is recorded as HD; this session says XY — check the
  subject number"), and a subject registered before 2.0 has them filled in.
  Initials never appear in a file or folder name.
- **The experiment workspace takes the initials too.** An **Initials** field
  beside Subject ID, required when the subject is (run and test), checked on
  the page and again by the launcher in the command line's words, and sent as
  `--initials` (which joins the flags the extra arguments may not repeat). A
  session's `run.json` records its subject, session and initials, and the
  history and run summary show who it was for, `sub-01 · HD`. A project on an
  alhazen older than 2.0 does not know the flag; its run and test launches
  stop with that usage error.
- The mode summary printed before trial 1 names the experiment, its version
  folder and where the version came from.
- Public in the API reference: `alhazen.config.experiment` (`Experiment`,
  `find_experiment`, `session_experiment`), `alhazen.session.identity`
  (`RunIdentity`, `SourceFile`, `SESSION_JSON_SCHEMA_VERSION`),
  `alhazen.modes.session.next_run`, `alhazen.data.paths` (`RunFolder`,
  `find_runs`).

### Removed

Everything deprecated through 1.x for removal in 2.0 (docs/versioning.md §4).
Each line is the removed name, then what to write instead.

- **The live monitor's pre-1.9 spellings**
  ([live monitor](docs/live_monitor.md) has the whole table):
  - `alhazen.dashboard` and `alhazen.dashboard.spec` → `alhazen.live_monitor`
    (and `alhazen.live_monitor.spec`).
  - `alhazen.DashboardConfig`, `alhazen.DashboardPanel`, `alhazen.DashboardSpec`
    → `alhazen.LiveMonitorConfig`, `alhazen.LiveMonitorPanel`,
    `alhazen.LiveMonitorSpec`.
  - A rig file's `dashboard:` section → `live_monitor:`, same settings. The
    old section is refused, naming the new one ("the rig's `dashboard:`
    section was renamed to `live_monitor:` in alhazen 1.9, and alhazen 2.0
    no longer reads the old name; rename it to `live_monitor:`").
  - `Task.dashboard = ...` → `Task.live_monitor = LiveMonitorSpec(...)`. A
    task class that still declares `dashboard` is refused when it is defined
    ("task X declares `dashboard`, which was renamed to `live_monitor` in
    alhazen 1.9 ..."), since nothing would read it any more.
  - `--dashboard`, `--no-dashboard`, `--no-dashboard-browser` →
    `--live-monitor`, `--no-live-monitor`, `--no-live-monitor-browser`.
  - `dashboard=` and `open_dashboard=` on `build_session` and
    `build_mode_session` → `live_monitor=` and `open_live_monitor=`.

  The experiment workspace still speaks the old spellings to a project whose
  own alhazen is older than 2.0: it passes `--no-dashboard-browser` to one
  before 1.9, reads a rig's `dashboard:` section as the monitor setting in
  the Rig summary, and, before launching, checks such a rig the way that
  project's alhazen reads it. A project on 2.0 with a `dashboard:` section is
  refused at launch with 2.0's message.
- **`pause_menu(show_message, raw_keys, wait)`** (`alhazen.session`, and
  `alhazen.session.runner` / `alhazen.session.pause`), deprecated since 1.1 →
  `alhazen.session.build_pause_menu` with `alhazen.session.run_pause_menu`,
  drawn by the display's `show_menu`.
- **A health check returning a bare reason string**, deprecated since 1.6 →
  return `HealthFault(reason)` (or `HealthFault(reason, detail)`,
  `alhazen.core`). `TrialEngine` no longer reads a string as a fault: any
  answer but None or a `HealthFault` is a `TypeError` naming the check, what
  it returned and the `HealthFault` to return instead. `health_checks` is
  typed `Callable[[], HealthFault | None]`.

## 1.10.1 - 2026-09-26

### Fixed

- **The workspace reads a task table's params files written as run.py's own
  folder**, `HERE / "configs" / "task.yaml"` with `HERE = Path(__file__).parent`,
  the form amodal-averaging uses for `default_rig`, which keeps `python run.py`
  working from any directory. 1.10.0 read only bare strings, which are
  resolved against the directory the command is typed in, and showed no preset
  for this form. `docs/modes.md` and `docs/workspace.md` now recommend it.

## 1.10.0 - 2026-09-26

### Added

- **One `run.py`, several tasks.** `run_experiment(tasks={"name": (TaskClass,
  "configs/params.yaml"), ...}, default_task=...)` declares an experiment's
  tasks once; alhazen owns `--task` (its choices are the table's keys, the
  chosen task's params file stands in for `--params`, the default runs when no
  task is named), and a `run.py` saying both `task_class=` and `tasks=`, or
  neither, is refused. The experiment workspace reads the same table out of
  `run.py` — a module-level dict literal — and gets a **Task** menu: the
  chosen task's parameter choices and preset, `--task <name>` right after the
  mode, the task recorded on the run and shown in the history, and `--task`
  refused in the extra arguments for such a project. A table the workspace
  cannot read is reported under the menu with the shape expected, and that
  project's launches are refused with the same words. `alhazen.cli.workspace_schema`
  takes the task's name as its second argument.

## 1.9.0 - 2026-09-25

### Changed

- **The live session monitor is now called the live monitor; "dashboard" means
  the experiment workspace (`alhazen dashboard`).** The package is
  `alhazen.live_monitor`; its classes are `LiveMonitorSpec`, `LiveMonitorPanel`
  and `LiveMonitorConfig`; a task declares its panels as `live_monitor = …`;
  the rig file's section is `live_monitor:`; the flags are `--live-monitor`,
  `--no-live-monitor` and `--no-live-monitor-browser`; `build_session` and
  `build_mode_session` take `live_monitor=` and `open_live_monitor=`; the console
  line before trial one reads `live monitor: <url>`; the page is
  `docs/live_monitor.md`. The saved page and its state keep their file names
  (`figures/dashboard.html`, `figures/dashboard_state.json`) until 2.0, because
  run-directory file names are an on-disk contract (docs/versioning.md §3).
  The experiment workspace launches a project on an older alhazen with the flag
  that alhazen understands (`--no-dashboard-browser`), and its page reads a rig
  file's `dashboard:` section as the monitor's setting.

### Deprecated

- **Every pre-1.9 spelling of the live monitor's names**, each still working
  and warning with a `DeprecationWarning` that names its replacement; all go in
  2.0: importing `alhazen.dashboard` or `alhazen.dashboard.spec`;
  `alhazen.DashboardConfig`, `alhazen.DashboardPanel`, `alhazen.DashboardSpec`;
  a rig file's `dashboard:` section (a file naming both sections is refused);
  `--dashboard`, `--no-dashboard`, `--no-dashboard-browser`; `Task.dashboard`
  (a task setting both is refused); `dashboard=` and `open_dashboard=` on
  `build_session` and `build_mode_session` (a call passing both spellings is
  refused).

## 1.8.0 - 2026-09-25

### Added

- **Experiment workspace (`alhazen dashboard`).** Register downstream project
  folders and Python environments, select rigs and parameter presets, edit
  parameters, and launch the six modes or discovered preview/movie scripts.
  The local browser UI shows generated images, playable videos, console output
  and persistent run history. Each job gets configuration snapshots and its
  own media directory; source configs and session data paths are preserved.
  The launcher serializes runs, supports stopping jobs, and links to the
  existing pause-aware live session monitor. Text task parameters are
  dropdowns and text lists are multi-selection dropdowns, populated from the
  task model's enums and defaults. Rig measurement and scripts without
  parameter-file support hide the task parameter controls and omit those
  parameters from launches. Registering a folder checks that its interpreter
  can import alhazen — refusing with the interpreter's name and what to
  install when it cannot — and records the alhazen and Python versions it
  found; the launcher's own installation is never put on a child's path,
  so it cannot shadow the project's. **Stop run** ends the child the way
  Ctrl+C does, on Windows too (see Changed, below). The run has thirty
  seconds to tear down; one still alive after that is killed and its
  history says so (status `killed`, `"stopped": "forced"` in `run.json`, a
  final console line) rather than reading as a clean cancellation. An
  **Extra run.py arguments** field, offered for the six modes as well as for
  scripts, passes whatever else the entry point takes — `--task mib-detect`
  for an experiment that ships several tasks, `--curriculum
  configs/shaping.yaml` — after the launcher's own flags, and refuses by name
  an argument that would contradict a form setting (`--seed`, `--sub`,
  `--out`, …).
  A second `alhazen dashboard` on a workspace another server holds is refused
  naming that server's process and the address of its page.

- **A session prints where its live dashboard is.** `alhazen run` and every
  `run.py` now print `dashboard: http://127.0.0.1:PORT/?token=…` after the
  `params:` line when the rig enables the dashboard. The runner logged that
  address at INFO, which reaches only the run's `session.log`, so a terminal
  with `--no-dashboard-browser` never learned it — and neither could the
  experiment workspace, which reads a launched run's console for exactly this
  line. `SessionRunner.dashboard_url` (read-only) is the address it prints.
- **The workspace embeds the live session monitor.** The Run output card
  gains a **Live monitor** tab beside Media and Console. While a run is
  active and its session has opened its monitor, the monitor page is framed
  there (an open-in-new-tab link stays beside the tabs), and the tab comes
  up on its own the first time a run started from the page shows its
  monitor URL. When the run ends the frame is emptied and a note points at
  the saved `figures/dashboard.html`; while an active run has no monitor
  yet, the tab says it is waiting, or that the rig has
  `dashboard.enabled: false` and how to turn it on, and the rig summary
  shows **live monitor: on/off**. To allow the embedding, the monitor
  server's Content-Security-Policy now carries `frame-ancestors 'self'
  http://127.0.0.1:* http://localhost:*` (local pages may frame it, nothing
  else may; it previously said nothing about framing). `python run.py` from
  a terminal is unchanged. The parameter editor's second tab is now labelled
  **Text (YAML or JSON)**: switching to it from Fields shows the values as
  JSON, which the old "YAML" label did not promise; the mechanics are
  unchanged.

### Changed

- **A Windows console break now ends a session the way Ctrl+C does.**
  `alhazen run` and every experiment's `run.py` turn `CTRL_BREAK_EVENT` — the
  one signal a parent process can aim at a single Windows child, and what the
  workspace's **Stop run** sends — into `KeyboardInterrupt`, so the session
  runs its teardown (trials file, manifest, tracker recording) and then exits.
  Before, Python had no handler for it and the process died on the spot with
  nothing written, while the launcher recorded a clean cancellation. Ctrl+Break
  in a terminal now does the same as Ctrl+C. POSIX is unchanged.

## 1.7.0 - 2026-09-25

### Changed

- **`response_phases(SubjectMode.SACCADE_AND_REWARD)` records where the eye
  came to rest, not where it crossed into the target.** Its landing phase
  was `LandingCheck`, which stops on the first gaze sample inside the target
  — mid-flight, biased toward the edge the eye came from — so the endpoint
  columns were the crossing, and a saccade that overshot through the target
  scored a hit. It is now `LandingSample` in its fixed-dwell mode:
  `landing_timeout_s` is the dwell (the landing is judged once, that long
  after the `RESPONSE_ONSET` flip), and `depart_region` is passed on, so a
  blink at the cue is not recorded as a landing at fixation. In each row:
  `endpoint_x/y_dva`, `endpoint_error_dva` and `endpoint_in_target` describe
  the last valid sample outside the fixation window at the end of the dwell;
  `endpoint_measured`, `endpoint_latency_ms` and
  `endpoint_reference_x/y_dva` are new; with no valid sample outside the
  fixation window `endpoint_measured` is False, no coordinates are written
  and the trial is `on_miss`. A trial now ends `landing_timeout_s` after
  onset on a hit too (it ended on the first frame inside the target), and
  `LANDED` goes out then for any measured endpoint, a miss included. No
  argument changed, and a trial with no saccade is still `on_timeout`.
  Nothing in `examples/`, the `alhazen new` template or the experiment
  repositories calls `response_phases`, so no recorded data changes meaning.

- **A training state that cannot be read now stops the session instead of
  starting the subject over.** When `training_state.yaml` existed but could
  not be read (a YAML error, a missing `stage`, a wrong type, bytes that are
  not UTF-8), the session started the subject at the curriculum's first
  stage, logged an ERROR, and renamed the file to
  `training_state.unreadable-<UTC time>.yaml` when it saved — so a typo in a
  hand edit gave a trained animal a first-stage session. `build_session` now
  raises a `ConfigError` naming the file and the parse error, before a run
  folder is created or a window opens, and leaves the file untouched. To
  carry on, fix the file; to start the subject over on purpose, rename it in
  the same folder (for example to `training_state.unreadable.yaml`) and start
  again. A missing file is still a first session.

## 1.6.0 - 2026-09-24

### Added

- **`PauseMenu.action_for_key(key)`: the menu choice a key press selects.**
  The key-to-action mapping existed twice: `run_pause_menu` (the blocking
  keyboard loop) had its own copy, and the runner's polling loops (a rest
  that can time out, a pause with the dashboard on) had another, under a
  comment that called it shared by both. Every pause loop now asks the menu.
  What each key selects is unchanged for every menu `build_pause_menu`
  makes. A hand-built `PauseMenu` without a `Q or ESC` or a `SPACE` row no
  longer returns `"quit"` or `"resume"` for those keys from
  `run_pause_menu`: a key selects only a row the menu has.

- **`build_session(clock=...)` takes the session clock.** The builder made
  its own `MonotonicClock` with no way to pass one in, so a test (or an
  example's stand-in subject) that built its own tracker had to give it a
  second, unrelated clock, and every phase of a built session was timed by
  the host's real clock: on a loaded machine a 3-frame stimulus could end
  after one frame (#62). Now a caller creates the clock and hands the same
  one to its tracker and to `build_session`; unset, it is a `MonotonicClock`
  as before. A clock that moves only when told to (`alhazen.testing.FakeClock`)
  runs the session in simulated time: the simulated display advances it one
  frame per flip (`SimulatedDisplay(advance=...)`) and the runner's waits
  advance it instead of sleeping, so every recorded time is exact and
  repeatable. Such a clock on a real display is refused with a `ConfigError`,
  since nothing there would advance it. The scene-example and
  shaping-curriculum tests now run on one fake clock.

- **A task says what its subject reads: `Task.instructions()`.** It returns
  the text shown before trial one, or `None` to declare that the task has
  none (an animal subject); declared on a shared base class, it covers every
  task under it. Every way of starting a session shows it — `alhazen run
  --task`, an experiment's `run.py` through `run_experiment`,
  `build_mode_session` and `build_session(task=...)` — because the task is
  the one thing all of them are handed. `run` and `test` wait on it for
  SPACE; `simulate` shows it and starts by itself two seconds later (at once
  with `--headless`), as it did for a `run.py` that passed its wording. It is
  asked once, after a curriculum has set the stage's params and before the
  run directory exists; text that is not a string, or is empty, is refused
  there. `instructions=` given to `run_experiment`, `build_mode_session` or
  `build_session` still works and **takes precedence** over the task's;
  `instructions=""` turns the screen off. A task that does not override the
  method behaves exactly as before — except that `--mode run` now logs a
  WARNING naming it, and prints and records `instructions: none — …` before
  trial one, so a task that forgot is not mistaken for one that decided. See
  "What the subject reads first" in [docs/architecture.md](docs/architecture.md)
  §5.1 and [docs/modes.md](docs/modes.md).
- **A task names its own params file: `Task.default_params()`**, a
  classmethod returning a path — absolute, or relative to the file the method
  is written in. Every entry point loads it when `--params` is not given, in
  every mode. A declared file that is not there stops the session with
  `INVALID`, naming the path; the params model's defaults are never run in
  its place. `--params` takes precedence, and so does
  `run_experiment(default_params=...)` for the sessions a `run.py` starts. A
  task that declares no file runs its model's defaults, as before. The
  snapshot's `sources.task` names the file that was loaded, including the
  task's own.
- **A task derives params from the invocation: `Task.params_hook(params,
  args)`**, a classmethod with the same contract as `run_experiment`'s
  `params_hook=`: it runs between loading the params and constructing the
  task, its result is re-validated through `params_model`, and it is not
  called for a task that does not override it. `alhazen run --task` applies
  it, so a task whose scheduler needs the subject and session (an adaptive
  search carrying state across sessions) now starts from `alhazen run`.
  `run_experiment(params_hook=...)`, when given, **replaces** the task's hook
  for that `run.py`; the two are not chained. `default_params` or
  `params_hook` written as an ordinary method or as a value is refused when
  the class is defined.
- **Sessions say where their params came from before trial one**: `params:
  <file>`, or `params: the defaults of <Model> — no --params given, and <Task>
  declares no default_params()`.
- **`alhazen new` scaffolds a task that names its params file and its
  instructions.** The template task's `default_params()` returns
  `configs/task.yaml`, found from the task's own file (so the package is
  installed editable, as its README says), and its `instructions()` returns
  the subject's wording; its `run.py` passes only the task and a default
  rig. Its tests gain two: the named params file is there and loads, and the
  task tells its subject what to do.

- **Every trial row names the system fault that hit it, in a new `fault`
  column.** Two failures are the rig's, never the subject's: the display
  dropping frames (frame QA's `recycle_trial` turned the trial into
  `DROPPED_FRAMES`: `fault` is `dropped_frames`), and the eye tracker
  stopping recording (the tracker health check fired: `fault` is
  `tracker_stopped`). Every other row says `none` — a value, never an empty
  cell, so a clean trial can be selected on (`trials.fault != "none"`). The
  experimenter's skip is not a fault. The trials table lists `fault` among
  its leading columns, right after `abort_reason`, and the trial-column
  baseline in `tests/fixtures/contracts.json` gains it; nothing was removed
  or renamed. See [docs/architecture.md](docs/architecture.md) §2.2.
- **`lost_to_fault(outcome_name, record)`** in `alhazen.core`, and
  `TrialResult.lost_to_fault`: the system fault a trial's measurement was
  lost to, or None. A row names the fault that hit its trial; this says
  whether the fault cost the trial its outcome (`DROPPED_FRAMES`, or
  `ABORTED` by the health check — not the skip). It reads the row alone, so
  the same rule applies to trials.csv offline. `NO_FAULT`,
  `FAULT_DROPPED_FRAMES` and `FAULT_TRACKER_STOPPED` name the column's
  values.
- **A trial lost to a system fault is paid, and logged.** Both kinds are
  served again, as before. A dropped-frames trial is paid for the subject's
  response, as in 1.5.0. A tracker-stopped trial, usually cut off before
  any response, is paid the task's new **`RewardPolicy.on_fault`**
  (`RewardPulses`, scaled by `scale` like every delivery), and its REWARD or
  REWARD_FAILED payload carries `fault` beside `outcome`. `on_fault`
  defaults to `None`, which pays nothing, so a task that does not set it is
  paid as before. Each lost trial gets one WARNING in `session.log` naming
  the trial, the cause, what the subject was paid (or that the task sets no
  `on_fault`), and that it will be served again. A mid-trial drop delivered
  before the fault stays delivered and counted, and the line says how many.
  The experimenter's skip and a pause are never paid `on_fault`. See "System
  faults" in [docs/architecture.md](docs/architecture.md) §5.3.
- **A failed health check says what the device said, and the row keeps it
  in a new `fault_detail` column.** A device health check may now return
  **`HealthFault(reason, detail)`** (`alhazen.core`) rather than a bare
  reason: `TrialEngine` writes the reason as `fault` (and `abort_reason`) as
  before, and the detail — the device's own account, in words — as
  `fault_detail`, right after `fault` in the trials table. The fault's
  WARNING line in `session.log`, and the engine's line for a stop during the
  closing phase, carry the same words. It is only on a row whose fault a
  health check reported with a detail: a dropped-frames row keeps its account
  in `frame_qa_reason`, and when frame QA recycles a trial whose closing
  phase flagged a tracker stop, the detail leaves with the flag. Free text
  for a person; select on `fault`. A check that returns a bare reason string
  still works. The trial-column baseline in `tests/fixtures/contracts.json`
  gains `fault_detail`; nothing was removed or renamed.
- **Two rig fields for dropout detection** (`devices.eyetracker`):
  `max_sample_gap_ms` — how long the tracker may go without a new sample
  mid-trial before its recording is called dead, 50 ms on an EyeLink and
  100 ms on a TRACKPixx3 by default, written into the config as it loads so
  the snapshot records it, and refused below 20 ms (EyeLink: five samples at
  its slowest rate, 250 Hz) or 50 ms (TRACKPixx3: one slow USB read) and above
  1000 ms; and `max_consecutive_dropouts` (3). Both are refused on
  `mouse_sim`, which streams nothing that could stop.
- **A run of dropouts pauses the session.** Every tracker-stopped trial is
  served again, so a tracker that dies on every recording would loop the
  session on the same trial, paying the fault reward each time. After
  `max_consecutive_dropouts` in a row the pause screen, in red, leads with
  `THE EYE TRACKER DROPPED OUT ON 3 TRIALS IN A ROW — last: <what it said>`,
  and a WARNING says the same. A trial the tracker records through ends the
  streak; a pause neither counts nor ends it; the count starts over after its
  pause. `SessionRunner(max_consecutive_dropouts=...)`, default 3, None never
  pauses.
- **`alhazen check-rig` exercises dropout detection on the tracker itself.**
  After connecting a real EyeLink or TRACKPixx3 it records for a second
  while polling the session's own health check (nothing may be reported),
  stops the recording through the SDK behind the session's back (the
  EyeLink's `stopRecording()`, the TRACKPixx3's `TPxDisableFreeRun()`), and
  times the report: OK within the limit plus 50 ms, FAIL if it is late,
  never comes, or the check fired on normal recording. `--record` keeps the
  limit, the longest gap between samples seen while recording normally, the
  check's measured per-frame cost, the latency and the tracker's words under
  the eye tracker's `dropout` key, and the summary prints them. The
  TRACKPixx3's `shutdown(None)` now removes the test's scratch recording
  rather than leaving it in the temp folder. A manual cable-pull test and a
  rig verification checklist are in [docs/eye-tracker.md](docs/eye-tracker.md),
  "When the tracker drops out mid-trial".

- **`REWARD_CANCELLED`, a reserved event, and `n_mid_trial_rewards_cancelled`,
  a trial column**, for a task that declares `mid_trial_reward`. A drop that
  was commanded (its `REWARD` is in the record) but never delivered, because
  the experimenter's manual reward overrode the queue before it reached the
  valve, ends with `REWARD_CANCELLED` carrying its `{pulses, reason, frame}`
  and `cancelled_by: "manual"` — its own event, never a `REWARD_FAILED`, so
  it takes no pump-failure pause. Rows gain the count, 0 on a trial with
  none, so delivered (`n_mid_trial_rewards`), failed and cancelled add up to
  every drop commanded. The manual path is the new
  `QueuedReward.deliver_manual(pulses)`. `RESERVED_EVENTS` and the
  trial-column baseline in `tests/fixtures/contracts.json` gain the two
  names; nothing was removed or renamed.

### Changed

- **Each subpackage's `__all__` now matches the API reference.** The page
  says a subpackage's `__all__` does not make a name public, yet sixteen
  `__all__` lists still exported names it calls internal — the device
  backends and their `make_*` factories, `resolve_seed`, `SessionPaths`,
  `write_snapshot`, `TrainingSupervisor`, `SubjectMode`, `mulberry32` and
  more — so `import *`, editors and linters presented them as API. Every
  `__all__` now holds only names the page lists for that subpackage or its
  modules, and a test fails when one exports anything else. **Nothing was
  removed from importability**: every name that left an `__all__` is still
  importable from the same subpackage (a test pins that), and no name was
  added to the reference page — none of them is imported through a
  subpackage by the experiments built on alhazen, `examples/`, the
  `alhazen new` template or the docs.

- **Blocks that cannot hold a paradigm's planned trials are refused, for
  adaptive kinds and for a hand-built `BlockPlan`.** An adaptive kind
  (`staircase`, `questplus`) shares one estimator across its blocks, and the
  blocks end after `n_blocks × trials_per_block` completed trials. When that
  was fewer than the estimator's `n_trials` (per interleaved staircase or
  QUEST+ level), the last block ended the session with the estimate
  unfinished and nothing in the log said so. `make_scheduler` now raises a
  `ConfigError` naming `n_blocks`, `trials_per_block`, the total and the
  trials needed. A staircase stopped by `n_reversals` alone is not checked.
  Separately, a `BlockPlan` built by hand over queue-based sources could still
  end a block with planned trials queued (only config-built ones were
  refused). `SimpleSequence`, `ConstantStimuli` and `AdjustmentTrials` now
  report the planned trials they still have queued through a new
  `remaining()` method, and `BlockPlan` refuses at construction, with a
  `ValueError` giving the numbers, a `trials_per_block` that would cut one
  (a source shared by several blocks is checked against all their bounds
  together). `remaining()` is optional: a source without it, adaptive or
  downstream, is not checked and builds as before. Code that built either
  kind of cutting plan will now fail to start; lower `n_trials`, raise the
  bound, or omit it.

- **`SimpleSequence`, `AdjustmentTrials` and `ConstantStimuli` share one
  queue.** They carried three copies of "shuffle once, serve from the front,
  re-queue a non-completed trial at the back". `AdjustmentTrials` is now a
  `SimpleSequence` subclass and `ConstantStimuli` delegates its queue to one.
  Every seed produces the same session as before — serve order, retries,
  summaries and Generator draws are pinned by tests recorded on the old code.

- **A health check returning a bare reason string is deprecated.** The
  1.5.0 shape still works — `TrialEngine` reads it as a `HealthFault` with no
  detail — but now emits a `DeprecationWarning`: it goes in 2.0. Return
  `HealthFault(reason)` (`alhazen.core`) instead. The session's own tracker
  check already does, and no experiment repository returns a string.

- **The `movie` extra now requires `imageio-ffmpeg>=0.4.4`** (was `>=0.4`).
  imageio 2.31, the extra's own floor, calls `write_frames(audio_path=...)`,
  which imageio-ffmpeg before 0.4.4 does not accept, so an install at the old
  floors failed on the first movie written. Found by the new CI job that tests
  every dependency at its declared minimum.

- **Python 3.11 and 3.13 are tested, and the supported versions are
  declared.** `requires-python` said `>=3.10`, but CI ran only 3.10 and 3.12,
  and the package carried no Python classifiers at all, so nothing said which
  versions were actually checked. CI now also runs the suite on 3.11 and 3.13
  (on Linux), plus one job on 3.10 with every direct dependency at the lowest
  version pyproject allows, so the stated floors (`numpy>=1.24`,
  `pandas>=2.0`, `pydantic>=2.5`, ...) are tested rather than assumed; and
  pyproject lists the classifiers for 3.10 through 3.13, the versions CI runs.

- **The public API is now exactly the names `docs/reference.md` lists.**
  Most of its entries used to document a whole module, and the policy called
  "everything in the modules on this page" public — so dashboard formatting
  helpers (`format_number`, `present`), the dashboard server's `page_html`,
  every constant of the TRACKPixx3 backend and the session's eye-tracker
  monitor were all contract, and refactoring any of them was technically a
  major bump. Every entry now carries an explicit `members:` list, drawn from
  what the experiments built on alhazen import, what `examples/`, the
  `alhazen new` template and the docs' snippets use, and what the guides tell
  a task author to call; any other name is internal. **Nothing was removed
  from the code**: every name stays importable. Some modules left the page
  entirely (among them `session.eyetracker`, `dashboard.runtime`,
  `display.monitors`, `devices.eyetracker.viewpixx`, `scenes.expr`,
  `data.naming`). Names experiments already import but the page never
  listed are now listed, and so public: `session.builder.validate_event_names`,
  the mode hooks (`alhazen.modes.*`, `cli.modes.run_experiment`), the
  analysis readers (`analysis.io.spikeglx`, `.kilosort`, `.eyelink`,
  `.viewpixx`), `display.psychopy_backend.PsychoPyDisplay`,
  `devices.spikes.SimulatedSpikeSource`, `neural.rfmap` and the feedback
  colours in `task.phases.simple`. A test fails when a listed name no longer
  exists or an entry has no explicit list.

- **A deprecated name is removed only in the next major version.**
  [docs/versioning.md](docs/versioning.md) said so in §1 (MAJOR means
  something that used to work no longer does) and the opposite in §4 and the
  API reference (one minor version of warning, then removal); §4, the
  reference and the architecture notes now agree with §1. `pause_menu` is
  therefore removed in 2.0, not 1.2, and keeps working until then. Its warning
  said "will be removed in 1.2" on every call from 1.2 through 1.5; it now
  names 2.0 and the replacements by import path,
  `alhazen.session.build_pause_menu` with `alhazen.session.run_pause_menu`,
  which the API reference now documents along with `PauseMenu`.
  `tests/unit/test_versioning.py` fails if any deprecation's `removed_in` is
  not a major version or has already been reached by `pyproject.toml`'s.

- **A queue-based paradigm's `trials_per_block` may no longer be smaller
  than one block's plan; such a config is now refused.** For `sequence`,
  `constant` and `adjustment`, every block gets its own full plan (cells ×
  `n_per_condition`), and `trials_per_block` ended the block by count. Set
  below the plan, it abandoned whatever was still queued, without a word —
  and a failed trial re-queues at the end, so the retries were cut first:
  with two cells, three presentations each and a bound of 4, one cell could
  finish a block with 1 completed trial and the other with 3. The session
  builder now raises a `ConfigError` before trial one, naming the task,
  `trials_per_block`, `n_per_condition` and how many planned trials each
  block would have dropped. A config that ran before this change can be
  refused by it; to serve the same trials, omit `trials_per_block` (a block
  ends when its plan is done) or lower `n_per_condition` so that one block's
  plan is the block length wanted. A bound equal to or above the plan is
  accepted — it never cut anything, since a block's completed count reaches
  its plan exactly as its queue empties — and the adaptive kinds
  (`staircase`, `questplus`), whose block length `trials_per_block` is, are
  unchanged.

- **Training criteria leave out a trial lost to a system fault.** A
  dropped-frames trial and a tracker-stopped trial no longer enter the
  criteria window: no metric, no `min_trials` count and no ramp sees them,
  as a paused trial was already left out. Counted, a display dropping frames
  pulled `completed_rate` down and could demote a subject for the rig's
  failure.
- **A trial the eye tracker cut short neither counts toward a failure streak
  nor ends one** (`max_consecutive_failures`), as a pause does not. It used
  to count, so a tracker dropping out between fixation breaks could send the
  operator to recalibrate the subject. A dropped-frames trial still ends the
  streak, as in 1.5.0, and the experimenter's skip still counts.
- **`by_outcome` is not consulted for a tracker-stopped trial.** Its
  `ABORTED` is the rig's, so it pays `on_fault` or nothing; an `ABORTED`
  entry in `by_outcome` now pays the experimenter's skip only.
- **`session.builder.make_tracker_health_check` returns a `HealthFault`**
  (reason `tracker_stopped`, and a detail) rather than the bare string
  `"tracker_stopped"`. Code comparing its result with that string should
  read `.reason`.
- **After a dropout, the rest of the trial no longer raises over it.** On the
  EyeLink and TRACKPixx3 backends, a device that refuses the stop at the
  trial's end, or the messages that follow the dropout (the trial's
  `TRIAL_END`, the fault reward's `REWARD`), is logged — WARNING, or ERROR for
  TRACKPixx3 samples that could not be drained — instead of raising in the
  runner's `finally` and losing the trial's row. Without a dropout, the same
  failures raise as before. A TRACKPixx3 message the device could not stamp
  is left out of `<base>_gaze-messages.csv` rather than written without a
  device time.
- **A tracker that is gone fails the next trial's start in the rig's
  words.** The EyeLink's `start_trial` raises a `TrackerError` naming the
  Host PC's address — never pylink's bare `RuntimeError` — and, after a
  dropout, what the previous trial's recording died of. The TRACKPixx3's
  `start_trial` now checks the device before a trial relies on it: it
  restarts a gaze reader that stopped once one read proves the device answers
  again, re-arms a recording it finds switched off (with a warning), and
  raises `the TRACKPixx3 is not answering at trial N` when the device does
  not answer.
- **A stuck TRACKPixx3 device call fails loudly instead of hanging the
  session.** Messages and drains wait at most 2 s for the device lock that a
  USB call to a vanished device can hold forever, then raise a `TrackerError`
  saying a device call is stuck. `get_gaze()` stops treating a report as a
  position at 100 ms, or at `max_sample_gap_ms` plus 5 ms when that is
  later, so a stalled reader is always called a dropout before it can read as
  a broken fixation.

- **The manual reward overrides the mid-trial reward queue.** In a session
  whose task declares `mid_trial_reward`, the experimenter's reward — `r`
  during a trial, R in the pause menu, the dashboard's Give reward — waited
  behind every drop still queued, holding the frame loop for all of their
  pulse trains and arriving late. It now cancels every drop still waiting
  (each ends with its own `REWARD_CANCELLED`, and one WARNING in the log
  names them), lets the train already on the valve finish, and is delivered
  once, next. Drops asked for after it queue as usual. A train on the valve
  is never cut short: a partial train is a dose nobody measured, and an
  NI-DAQ output task stopped mid-pulse leaves the valve line high. The key is
  still synchronous and its `REWARD {manual: true}` still follows the pump,
  but it now blocks for at most the train on the valve plus its own, and the
  cancellations are reported ahead of it, in the same frame. The
  end-of-trial pay is never cancelled, and a cancelled drop still counts as
  earned, so its trial gets no `NO_REWARD`. Nothing changes for a task that
  does not declare `mid_trial_reward`. See "Mid-trial reward" in
  [docs/architecture.md](docs/architecture.md) §5.3.

### Fixed

- **The pause menu's promote and demote keys did nothing on a real rig.**
  The rows print `]` and `[`, but PsychoPy reports those keys as
  `bracketright` and `bracketleft`, and `PauseMenu.action_for_key` compared
  the reported name with the printed text, so neither ever matched: an
  experimenter could not move a subject up or down a training stage from the
  pause menu. (During a trial the same keys always worked.) A key now matches
  its row under its reported name or its printed label.

- **A Ctrl-C during teardown no longer abandons the rest of it.** Each
  teardown step caught `Exception` only, so a Ctrl-C while a slow step ran
  (an EDF transfer, the dashboard child's 2 s join) skipped every step after
  it: `session.log` stayed attached and unclosed, and no manifest, no
  database row and no closed window followed. Now the first interrupt
  abandons only the step it landed in, logged at ERROR; the remaining steps
  run, the run is recorded as `failed`, and the `KeyboardInterrupt` is
  raised at the end. A second Ctrl-C during teardown abandons the rest at
  once, so a teardown hung on a device can still be escaped from the
  keyboard. As before, nothing raised in teardown replaces the exception
  that ended the session. See [docs/architecture.md](docs/architecture.md)
  §10.

- **session.log and the saved dashboard now say `failed` when a teardown
  step fails.** The "session end:" line and the final dashboard state were
  both written before the devices were released, so a tracker that failed
  only at teardown (an EyeLink whose link died after the last trial, taking
  its EDF with it) left session.log ending "session end: complete" and the
  saved dashboard saying `complete`, while the database recorded the run as
  `failed`. The first "session end:" line is still written first, before
  anything can fail, and says how the session ended. If a step fails after
  it, a second line at ERROR, `session end: FAILED in teardown`, names every
  step that did not finish, just before the log closes. The dashboard's
  final state is still built while the devices are held, but it is saved
  after they are released, corrected to `failed` and published again first
  when a step has failed since. See [docs/architecture.md](docs/architecture.md)
  §10.

- **A scorer that does not return a boolean no longer fails silently.** A
  task whose `score_trial` works out its verdict and forgets to `return` it
  hands the adaptive schedulers None, which they read as a failure on every
  trial: the staircase walked to its easiest level and QUEST+ fitted an
  observer who never succeeds. `UpDownStaircase` (so every interleaved one)
  and `QuestPlus` now raise `TypeError` at the first scored trial, naming the
  scorer (e.g. `MyTask.score_trial`) and what it returned. `bool` and numpy's
  bool are accepted; ints are refused, 0 and 1 included, because a count or a
  magnitude read as truthy is the same silent mistake the other way round —
  wrap the comparison in `bool(...)`. The default scorer is now one shared
  function, and `QuestPlus` replaces a scorer only when none was given (`is
  not None`), as the staircase already did, not whenever it is falsy.

- **A curriculum's RT criterion could never be met when the task renamed its
  RT field, and finishing a curriculum happened too early and was announced
  on every trial.** The training supervisor read the RT from `rt_ms`
  whatever the task's phases wrote it under (`rt_record_key`), so
  `mean_rt_ms` was NaN on every window and the criterion never promoted,
  silently; and an experiment's own metric saw only four fixed keys, not
  "the whole trial record" its documentation promised. A curriculum now has
  `rt_key` (the record field holding the RT, default `rt_ms`, still kept as
  `rt_ms` in the window so existing state files and curricula read as
  before) and `record_fields` (further record fields copied into the window
  for custom metrics). A stage gating on `mean_rt_ms` whose session runs
  `min_trials` completed trials with no RT under `rt_key` logs a WARNING
  once. Separately, the promote key at the last stage marked the
  curriculum complete the moment it was pressed, mid-trial, instead of
  queueing it; and a promotion criterion that kept holding at the last
  stage logged "curriculum complete" on every later trial. Completion is
  now carried out between trials like any move, logged once, and the last
  stage's promotion is not re-decided afterwards (demotion still is). The
  shaping example's scripted subject is now a proper eye tracker
  (`configure(screen, clock)`, counting trials from the session's tracker
  messages), so the example and its test pass it to
  `build_session(tracker=..., clock=...)` instead of rewiring a built
  runner's private attributes.

- **`response_phases(SubjectMode.SACCADE_AND_REWARD)` no longer scores "no
  saccade" as a landing miss.** Without `on_timeout` it fell back to
  `on_miss`, so a trial the subject never answered ended as a miss — usually
  a completed outcome — and was neither served again nor kept out of an
  adaptive scheduler, which recorded it as a wrong answer. The saccade mode
  now needs `on_timeout` and raises `ValueError` without it, as the keyboard
  mode always has. Nothing in `examples/`, the `alhazen new` template or the
  experiment repositories relied on the fallback. The mode still ends with
  `LandingCheck`, so its endpoint is still where gaze first crossed into the
  target, not where the saccade came to rest.
- **`LandingCheck` refuses a verdict that cannot end it.** It checked
  `on_hit` and `on_miss` only for `None`, so `on_hit=PhaseAction.CONTINUE`
  was accepted, looped until the timeout and then recorded the hit as a
  miss, and a typo for `ADVANCE` failed only mid-trial. It now uses
  `LandingSample`'s check: an `Outcome` or `PhaseAction.ADVANCE`, anything
  else a `ValueError` at construction naming the phase and the argument.
- **`ResponseWindow`'s deadline runs from the cue's flip.** The reaction time
  was timed from the flip that showed the cue, but `timeout_s` from the
  phase's entry a frame earlier, so the subject had one frame less than
  `timeout_s` with the cue on screen, and a key pressed with the cue up for
  exactly `timeout_s` was scored a timeout. The deadline now counts from the
  `t_<onset_event>` stamp, as `StimulusResponse`'s does, so a timed-out trial
  ends one frame later than before. With `onset_event=None` it still runs
  from phase entry.
- **A misplaced closing phase no longer leaves frame QA mid-trial.**
  `TrialEngine.run_trial` told the frame monitor a trial had started before
  refusing a `must_be_last` phase that was not last; the check now comes
  first.

- **The dashboard server checks what it reads, and the page hides its
  token.** A request id sent as a JSON list or object raised `TypeError`
  outside any handler and killed the request's thread; a negative
  `Content-Length` made the server read until the client hung up, and a huge
  one made it wait for that many bytes. Now a request id must be a string of
  1 to 64 characters, a command name a string, and a body at most 4 KiB with
  a length that is not negative (400, or 413 when too large). Commands and
  tracker settings no longer share one memory of seen ids, so the same id on
  each no longer drops the second; each queue remembers its most recent 1024
  ids (the settings one used to grow for the whole session). Query strings
  are parsed once, and a malformed or repeated integer parameter is a 400
  everywhere: a bad `revision` used to be silently read as 0. The token is
  compared in constant time. The page removes `?token=` from the address bar
  after reading it (the saved copy in `figures/` has none and is untouched).
  The saved page escapes every `<` in its embedded state, not only `</`, so a
  `<!--` in a message cannot change how the page parses. In the page's
  renderer, a trial axis no longer rounds a 2.5 step to 3 (a 0–10 axis read
  0, 3, 6, 9 and ran to 12; it now steps by 5), and numbers are written
  exactly as the Python side's `format_number` writes them (`0.5`, not
  `0.500`; `1,234` whatever the locale; exact halves to the even digit).

- **`experiment_git_sha` recorded the folder a session was started from, not
  the experiment.** The runner wrote the snapshot without saying where the
  experiment's code was, so the revision was read from the working
  directory: a session started from a home folder, a data drive or another
  checkout recorded that folder's commit, or `not a source checkout`, for an
  experiment whose own repository had the answer. `build_session` now passes
  the folder holding the task class's source file (with no task, the trial
  builder's), and the snapshot describes that repository. Only code with no
  source file at all (defined at a prompt) still falls back to the working
  directory. An experiment installed as a wheel outside any repository now
  reads `not a source checkout`, which is true, where the working directory
  gave a guess.

- **A typo at the session-number prompt, or a bad `--curriculum`, ended in a
  traceback.** `alhazen run` and an experiment's `run.py` read the prompted
  session number with a bare `int(...)`, so `1a` raised a raw `ValueError`
  with the rig already loaded; a non-number, or a number below 1, is now
  named (`INVALID: ...`) and asked for again. The curriculum file was loaded
  outside the config-error handling, so a misspelled path or a curriculum
  that did not validate printed a traceback; it now prints `INVALID:` naming
  the file and exits 1, like the rig and params files.

- **A config file that could not be read escaped as a raw OS or codec
  error.** `load_model` (and so `load_rig`, `load_params` and every command
  reading a config) turned only a missing file and bad YAML into a
  `ConfigError`. A rig file saved as ANSI/Windows-1252 with a `°` or `µ` in
  it raised a bare `UnicodeDecodeError`; a directory, or a file this user may
  not read, raised `IsADirectoryError`/`PermissionError`. Each is now a
  `ConfigError` naming the file and what is wrong with it (not UTF-8, with
  the offending byte; a directory; the OS's reason), so the CLI prints
  `INVALID:` rather than a traceback.

- **Six small data and device faults: a registry that a crash could empty,
  database handles left open, and trackers not released after a failure.**
  `participants.tsv` was rewritten in place, so a crash or a full disk while
  adding a subject left a truncated file; it is now written to a temporary
  file and swapped in whole (the helper training state already used, moved to
  `alhazen.data.atomic`). A registry row with more cells than its header used
  to fail with csv's `ValueError` naming no file; it is now a `DataError`
  naming the file, the line and the extra cells, and the file is left as it
  was. `ExperimentDatabase` committed its transactions but never closed its
  connections, leaving the database and its WAL file locked on Windows until
  garbage collection; every connection is now closed, including one refused
  for its schema. The TRACKPixx3 gaze reader abandoned a thread stuck in a
  USB read without a word, and the next `start()` cleared the stop flag that
  thread shared, so it read on beside the new one; `stop()` now logs the
  abandonment at ERROR and each thread has its own stop flag. An EyeLink
  `connect()` that failed after the link opened (at `openDataFile`) left the
  link open; it is now closed before the `TrackerError`. A link that failed
  while the EyeLink closed its EDF with no destination (check-rig) raised
  pylink's bare `RuntimeError`, past check-rig's error handling as a
  traceback; it is now a `TrackerError`, and check-rig reports a failed
  check. An unused, unlocked `_gap_samples` counter in the SpikeGLX source was
  removed.

- **The offline readers name the file when its contents are wrong, and a
  results directory says what it already held.** In the ViewPixx reader, a
  run snapshot whose `config.rig.monitor` the monitor model refused raised a
  pydantic `ValidationError`, and a `TRIAL` mark with no integer index a raw
  `ValueError`/`IndexError`; both are now a `DataError` naming the file (and
  the mark), and malformed trial marks are refused when the messages file is
  read. `max_residual_s=0.0` was treated as unset and replaced by the sample
  period; it is now the tolerance used. In the SpikeGLX reader, a `.meta`
  that is not UTF-8 (a Windows path in the local code page) raised
  `UnicodeDecodeError`; it is now read with undecodable bytes replaced and a
  warning naming the affected keys — safe because every field read as a
  number is ASCII. A non-numeric or non-positive `nSavedChans` is a
  `DataError` naming the file and field (it was a `ValueError` or
  `ZeroDivisionError`), and a binary whose size differs from the meta's
  `fileSizeBytes` is refused as truncated, which catches a copy cut exactly
  at a frame boundary. `ResultsBundle` hashes inputs with the run manifest's
  own function, and reusing an `out_dir` that already holds files logs a
  warning listing them and records every one the bundle did not rewrite
  under a new `preexisting` key in `manifest.json`, so an earlier run's
  leftovers cannot pass for this run's outputs; reuse itself is still
  allowed, since reports are routinely re-run into the same directory.

- **A scene expression that failed on a frame raised a bare Python error
  naming nothing.** Only function calls turned their failures into
  `ConfigError`. An operator meeting the wrong value (`params.x - 1` with a
  string param, `10 ** 400`) raised a raw `TypeError` or `OverflowError`
  mid-frame, with no word of which scene field or expression did it, and a
  malformed number literal (`1.2.3`) escaped the tokenizer as a `ValueError`
  that the loader's check did not catch. The `background` expression was
  never checked at load at all. Now a malformed number, like a syntax error
  or an unknown name, fails at `load_scene` naming the field (the background
  included); an operator error on a frame is a `ConfigError` naming the
  layer path, the scene time, the expression, the operator and the values;
  and a non-numeric result in a numeric field says so. Dividing by zero is
  unchanged (infinity, as in the studio). See "What alhazen renders" in
  [docs/scenes.md](docs/scenes.md).

- **A session that failed while starting up left every device open.**
  `SessionRunner.run` wrote the snapshot, registered the subject, attached
  `session.log` and made the first dashboard publish before the `try` whose
  `finally` tears the session down. By then the window, the eye tracker, the
  reward and sync devices and the dashboard's process were all open, so a
  failure in any of those steps (a `session.log` that could not be opened, a
  `participants.tsv` another program held, a dashboard that could not
  publish) left them all held and wrote no "session end" line. Every setup
  step now runs inside that `try`. `session.log` is attached before the
  subject is registered, so a registry failure is in the run's own log. A
  session whose config snapshot cannot be written never started: its devices
  are released, the tracker without a destination for its recording, and
  nothing is written into its run directory, which a run without a snapshot
  could not be analysed from. The original error is raised either way. See
  [docs/architecture.md](docs/architecture.md) §10.

- **A session build that failed part-way left the window, the tracker link
  and the sync lines open.** `build_session`'s failure path released only the
  dashboard, the mid-trial reward worker and the spike source. A failure once
  the devices were up (a scheduler that raised, a refresh rate that disagreed
  with the config) left the window open, the eye tracker connected and
  `NidaqSync`'s NI-DAQ tasks reserved, which blocks the next session, and a
  dispenser not wrapped for mid-trial reward was never closed. The display was
  also constructed before the guard began, so a failure there left the
  dashboard's child process running. And the dashboard's `stop()` was the one
  unguarded release: if it raised, the reward worker and spike source were
  skipped and its error replaced the build's. Now every resource the build
  acquires registers its release as soon as it is held. A failure, or a
  Ctrl-C, releases them all in reverse order, each attempted even when
  another fails. A release that fails is logged with its traceback, and the
  build's own error is the one raised. The tracker is released with
  `shutdown(None)` once it has connected. Devices handed in (`tracker=`,
  `reward=`, `sync=`, `spikes=`) are released like the rig's own, as the
  runner's teardown already did. See
  [docs/architecture.md](docs/architecture.md) §9.

- **`experiment_git_sha` says `-dirty` when the experiment ran from
  uncommitted code.** It was `git rev-parse --short HEAD`, which names the
  commit and nothing else, so a session run from edited experiment code
  recorded a clean-looking SHA whose checkout does not reproduce it. The
  experiment's tree is now read exactly as `alhazen_git_describe` reads
  alhazen's own — `git describe --always --dirty`, through one shared
  function — so the value is `abc1234-dirty` for uncommitted changes to
  tracked files. The key keeps its name. In a repository with no annotated
  tag (every downstream experiment repo today) a clean tree records the
  same short SHA as before; a tagged one records a describe string such as
  `v2.0-3-gabc1234`, which git accepts as a revision. Every failure used to
  read `unknown`; a directory outside any git repository now reads `not a
  source checkout`, and `unknown` is kept for git being absent or not
  answering, as in `alhazen_git_describe`. Git's output is now decoded as
  UTF-8, which it is: in the Windows code page, a folder name such as `Ída`
  made reading alhazen's own tree crash, and would have done the same to
  the experiment's.

- **An EyeLink whose link was down at teardown left its run marked
  complete.** `EyeLinkTracker.shutdown()` logged a WARNING and returned, so
  nothing machine-readable said the EDF never left the Host PC: the database
  mirrored the run as `complete`, and the link was never closed. A failure
  partway through (stopping the trial, closing the EDF, the transfer) also
  skipped `close()`. With a run behind it, a link that is down, or dies
  before the transfer, now raises a `TrackerError` naming the EDF on the
  Host PC, where to copy it, and why before the next session (which opens
  its EDF under the same name); the run is recorded as `failed`. With no
  destination (`check-rig`, the accuracy measurement) a dead link loses
  nothing and is still only logged. `close()` now runs in a `finally`
  whatever failed; if it fails too, the first error is raised and close()'s
  is logged. See [docs/eye-tracker.md](docs/eye-tracker.md).

- **Events shown by one flip were stamped later than the flip, and with
  different times.** The engine read the flip's time right after `flip()`,
  then stamped each event a phase had queued with `emit_on_flip` — and each
  mid-trial `REWARD` — with the clock read again as it was emitted: after
  the frame's own bookkeeping and, for every event but the frame's first,
  after the bus's subscribers (the tracker's message, the sync pulse) had
  handled the one before it. So `events.csv` and the row's `t_<event>`
  columns ran late by that time, two events on one flip got two times, and a
  reaction time a phase measured from `t_<onset_event>` came out short by
  the same amount. Every event queued on a flip, and every mid-trial
  `REWARD`, now carries that flip's own time — the time `frames.csv` and the
  database's `frames` table record for it — and the engine reads its flips
  on its own clock, never the trial context's. Events with no flip
  (`TRIAL_START`, `TRIAL_END`, `PAUSED`, a manual `REWARD`, a drop's end) are
  stamped as they are emitted, as before. **In data recorded before this
  fix** a flip-locked event's `t` is later than its flip by the subscribers'
  run time. Its flip is the last one of its trial at or before that `t`: the
  database's `frames` table has every flip (`t_session`, by `trial_index` and
  `frame_index`), while `frames.csv` leaves out each trial's first. A
  mid-trial `REWARD` names its flip outright, as `frame`. See
  [docs/architecture.md](docs/architecture.md) §2.

- **A key pressed before the response cue was on screen was scored as the
  answer.** `ResponseWindow` accepted bound keys from its first frame, whose
  keys are read before the flip that shows its cue (`RESPONSE_CUE` by
  default), and timed such a key from the phase's entry because the cue had no
  flip time yet. So a key pressed in the frame before — the end of the
  stimulus phase, in `examples/staircase_detection` — decided the trial (and,
  in a staircase, moved it) with a reaction time of about zero. The second
  frame did the same one frame later: its keys were pressed while the cue
  waited for its flip. Keys now count only once the frame before has already
  seen the cue's `t_<onset_event>` stamp, so every key in the batch followed
  the cue on screen; earlier presses are ignored, the way `StimulusResponse`
  waits for its own onset stamp. A window built with `onset_event=None` is
  unchanged: keys count from its first frame, timed from phase entry. Runs
  recorded before this fix may hold such trials, `SubjectMode.KEYBOARD` ones
  included, with the pre-cue key as their response. `trials.csv` shows them:
  their `rt_ms` (or the window's `rt_record_key`) is under one frame period
  (16.7 ms at 60 Hz) — only the engine's own work between two clock reads —
  where a key read once the cue had been up a full frame scores at least about
  one frame period. See [docs/architecture.md](docs/architecture.md) §5.2.

- **A task's `score_trial` did not reach an up-down staircase.**
  `Task.score_trial` is how a task titrating something other than accuracy (a
  bias magnitude, a settling error) says what a success is, but
  `make_scheduler` handed it to `kind: questplus` only. `kind: staircase`,
  single or interleaved, stepped on `outcome.success` whatever the task said,
  so a task that overrode the hook titrated accuracy instead, with nothing to
  say so. `UpDownStaircase` now takes a `score` callable, as `QuestPlus` does,
  and `make_scheduler` builds every staircase with the task's, blocks or
  not. The scorer is asked about completed trials only; an attempt with no
  measurement is still served again at the same level and never scored. A
  task that does not override `score_trial` runs exactly the session it ran
  before, seed for seed. See [docs/architecture.md](docs/architecture.md)
  §5.4.

- **The same run number on a later day wrote into the earlier run's
  folder.** `SessionPaths.create` refused only this run's own trials file,
  whose name carries the date; the folder's name does not. So `--run 1` on
  Tuesday, after `--run 1` on Monday, passed the check and wrote into
  Monday's folder: over its `config_snapshot.yaml`, `manifest.yaml` and
  dashboard, appending to its `session.log`, and `load_run` then paired one
  day's trials with the other day's snapshot. A run folder that holds any
  file — a finished run, or one that crashed before writing its trials file —
  is now refused on any day, naming a few of the files; the fix is the next
  run number. An empty folder left by a build that failed before the session
  began can still be used. The CLI's automatic run numbering never reused a
  folder, so only an explicit run number was affected.

- **Saving a report or an alignment hid damage to the run.**
  `SessionReport.save` and `AlignmentFit.save` re-hashed the whole run
  directory into `manifest.yaml`. On a run with a file changed since the
  session, the report said "hash mismatch" once, then recorded the changed
  file's hash as the session's — and every report and `load_run` after it
  said "verified". Both now call the new `alhazen.data.add_to_manifest`,
  which adds or replaces the entries of the files it is given and leaves
  every other entry as the session recorded it. A run with no manifest (its
  session never finished teardown) is not given one after the fact: the file
  is still written, and a warning says it went unrecorded. `write_manifest`
  is unchanged, and stays the session's teardown step. See
  [docs/architecture.md](docs/architecture.md) §7.4.

- **A failure building the final dashboard skipped the rest of teardown.**
  The end-of-session dashboard publish was the one bare call in the runner's
  teardown. Building that state asks the eye tracker and the live analysis for
  their panels, so a device that died mid-session could raise there — and
  every later step was skipped: no tracker recording retrieved, no manifest,
  the reward device and the window left open. It is now a teardown step like
  the others (`dashboard.publish`), and so is the end-of-session log line
  (`log.session_end`). The error is still raised once teardown is done; no
  dashboard is saved when its final state could not be built.

- **A TRACKPixx3 that stopped answering at the end of a session stranded its
  recording.** `shutdown()` ran its last drain before the delivery's `try`,
  so when the device did not answer — exactly when a session ends early —
  the samples of every earlier trial stayed in the temp folder and the
  message record (held only in memory) was never written. The last drain's
  failure is now held while the recording and messages are delivered, and
  raised after as a `TrackerError` saying which samples are missing. If the
  delivery fails too, its error is the one raised and the drain's is logged.

- **A training state that could not be read was written over.** When
  `training_state.yaml` was unreadable (a typo made while editing it by hand,
  a disk problem), the session started the subject at the first stage — as
  documented, and loudly — and then its teardown saved that first stage over
  the file, destroying the only record of where the subject really was. The
  file the load failed on is now renamed to
  `training_state.unreadable-<UTC time>.yaml` before the session's own state
  is written, and the warning names it; a name already taken is never
  replaced. The save itself is now atomic (a temporary file, flushed to disk,
  then renamed over the old one), so a crash or a full disk mid-write leaves
  the previous state whole instead of a truncated file. Bytes that are not
  UTF-8 are treated as unreadable too, instead of escaping as a crash.

- **The real eye trackers never noticed a recording that died mid-trial.**
  The EyeLink's and the TRACKPixx3's `is_recording()` returned a flag they
  set at `start_trial` and cleared at `stop_trial`, so a pulled cable, a Host
  PC that stopped recording or a DATAPixx3 that lost power went unnoticed:
  the tracker-stopped handling above could only ever fire on the scripted
  tracker, and a session ran on with no eye data behind its trials. The
  session's tracker health check now also calls the backends' new
  `recording_fault()`. The EyeLink's calls a newest link sample that has not
  been replaced for `max_sample_gap_ms` a dropout. A blink is a sample saying
  "no eye", so it never counts. Only then does it ask `isRecording()` why.
  The TRACKPixx3's calls it a dropout when its gaze reader has stopped or
  stalled past the limit, or when the device, asked by the reader every half
  limit, says free-run sampling no longer feeds the session's buffer or does
  not answer. A healthy frame makes no round trip to either device. What each
  says lands in `fault_detail`, so the lab can tell a pulled cable from a
  Host PC abort: "no new sample from the EyeLink for 58 ms (limit 50 ms); the
  Host PC at 100.1.1.1 reports recording ended (isRecording 3, ABORT_EXPT):
  its operator aborted the experiment", or "… still reports recording
  (isRecording 0), so the samples stopped on their way here", or "the
  TRACKPixx3 stopped recording samples into the session's buffer: free-run
  sampling is off". See [docs/eye-tracker.md](docs/eye-tracker.md), "When the
  tracker drops out mid-trial", and [docs/architecture.md](docs/architecture.md)
  §4.3.

- **`alhazen run --task` showed the subject no instructions.** Only an
  experiment's `run.py` was ever handed the subject's wording, so a real
  session started with `alhazen run` put trial one in front of the subject
  with no instruction screen, no SPACE to wait for, and nothing saying so.
  With `Task.instructions()` implemented, both entry points show the same
  screen.
- **`alhazen run --task` ignored the experiment's params file.** With no
  `--params` it ran the params model's defaults — for one experiment 432
  trials of a 576-trial design — without a word, while the same experiment's
  `run.py` loaded its file. With `Task.default_params()` implemented, both
  load the same file.
- **`alhazen run --task` could not start a task that needs its params
  hook**, and started one that feeds results back into shared state without
  it: only `run.py` was ever handed the hook. With `Task.params_hook()`
  implemented, both apply it.
- **A params hook saw a prompted subject as `None`.** The hook ran before the
  subject and session were asked for, so with `--sub` or `--ses` left to the
  prompt a hook filing state by subject filed it under `sub-None`, silently.
  Both are now settled — from the flags, the prompt, or simulate mode's `sim`
  and `1` — before any params hook runs; the params file is still loaded and
  checked before anyone is prompted.
- **The scaffold's `run.py` claimed `alhazen run` "does the same job".** It
  did not: `run.py` was handed the params file, and `alhazen run` ran the
  params model's defaults. Every experiment scaffolded since inherited the
  claim and the gap. The template now says what is the same — the params
  file and the instructions, both declared on the task — and what is not:
  `alhazen run` needs `--rig`. An experiment scaffolded earlier fixes both by
  declaring `default_params()` and `instructions()` on its task.

- **A tracker that stops during feedback no longer throws away the trial.**
  The health check aborted even the closing phase (`TrialFeedback`), which
  measures nothing. When the closing phase was the one deciding the outcome
  (a `LandingCheck` that ADVANCEs into `TrialFeedback(then=...)`), a
  finished measurement came back `ABORTED` and was served again; when an
  earlier phase had decided it, the feedback was cut off before it was drawn
  and the row carried an `abort_reason` for a trial that was not aborted.
  Now the row is flagged `fault: tracker_stopped`, a WARNING is logged, the
  feedback runs to its end, and the trial keeps its outcome — paid,
  scheduled and counted by it.

- **The scene documentation no longer promises the same frames on every
  run.** `SceneStimulus`, `docs/scenes.md` and `docs/architecture.md` said
  that scene time never comes from a wall clock, so two runs of the same
  trial show the same frames. It never reads a wall clock, but scene time is
  the sum of the measured frame durations a phase passes to `update(dt)`, so
  it follows the flips as they actually happened. A dropped frame moves the
  scene on by the time it took, and the picture due in between is never
  drawn. Flip jitter moves it by fractions of a millisecond. Two runs show
  the same frames only if every flip took the same time. What does
  reproduce is the picture for a given scene time and `dt`. The docs now say
  so, with a worked example. Nothing about how a scene is drawn has changed,
  and a test now pins the behaviour described.

- **Frame QA's percentages no longer contradict their own verdict.** The
  recycle reason printed the dropped fraction to one decimal and the budget
  to whole percents. At the shipped 10% budget, a trial that dropped 21 of
  209 frames was recycled as "(10.0%), over the 10% budget", and a 7.5%
  budget was written as "8%": "3 of 39 frames dropped (7.7%), over the 8%
  budget". That text is the trial row's `frame_qa_reason`, the session log's
  line and `FrameQAError`'s message. The per-trial dropped-frames line and
  the failure-streak pause ("dropped over 8% of their frames") rounded the
  same way. A budget is now written as it was set ("7.5%"). A fraction gets
  as many decimals as it takes to read on the side of the budget it is
  really on: "(10.05%), over the 10% budget". A fraction clear of the budget
  keeps its one decimal ("(15.0%)"). The alignment's matched-fraction
  refusal already worked this way ("79.8% < 80%"); all of these messages now
  share one rule, and the refusal prints exactly what it did.

## 1.5.0 - 2026-09-23

### Changed

- **`show_message` reflows prose, so hard-wrapped instructions are no longer
  wrapped twice.** It drew its text with every newline kept, and the message
  box then wrapped it again at its own measure (the smaller of 80% of the
  screen's width and 34 letter heights): an `instructions.md` wrapped at 80
  columns came out ragged, with orphaned words, and taller than it needed —
  tall enough, since 1.4.4, to shrink the letters to fit. Now a single newline
  inside a paragraph becomes a space and a blank line separates paragraphs; a
  line that starts with whitespace or a list marker (`-`, `*`, `+`, `•`, `1.`,
  `1)`, then a space) keeps its break and its indentation, so an indented key
  list or a Markdown list is left as laid out. `show_message(text,
  reflow=False)` keeps every break exactly. The TRACKPixx3's
  `Calibration FAILED` notice is now two paragraphs, so reflow keeps its two
  sentences apart; the pause menu proper (`show_menu`) never reflows. **A
  display backend of your own** keeps working unchanged: it should accept
  `reflow` as a keyword-only argument defaulting to `True` to support it, and
  alhazen never passes `reflow` to a backend that does not take it (the
  deprecated `pause_menu` seam checks the signature first). Instructions
  that relied on unindented line breaks (a list of keys) should indent those
  lines.

- **A sorted-spike sorter must re-announce `units` at least every second,
  and a late subscriber no longer fails.** The sample rate rides on the
  `units` message, and announcing it once at startup made it unrecoverable
  for anyone who joined later — which every subscriber to a `PUB` socket
  does, `alhazen check-rig` always. A `spikes` or `heartbeat` arriving
  before the first `units` is now *held* and placed once the rate arrives,
  instead of being refused on the spot; only a stream that publishes for
  2000 ms without ever announcing units is a fault, and it says the sorter
  never re-announced units rather than that it sent a heartbeat first.
  `check-rig` reports that case separately from an endpoint where nothing is
  publishing at all. A sorter that announces only at startup is now
  non-conformant: see the wire contract in
  [docs/live-spikes.md](docs/live-spikes.md).
- **Dashboard figures follow a journal's conventions.** Labels are in sentence
  case. Column and outcome names are written as words (`FIX_BREAK` is "Fix
  break", `saccade_latency_ms` is "Saccade latency (ms)"), with abbreviations
  in their own case ("RT", "IQR", "s.e.m."). Degrees of visual angle are "°",
  negative numbers carry a true minus sign, the sample size is an italic *n*,
  and panels are lettered a, b, c. Axes are dark, with outward ticks, and end
  on labelled ticks. Bars have square ends and read as bars rather than stems.
  The polar grid is recessive, with its amplitudes labelled up the vertical.
  Error bars are defined in the legend ("Mean ± s.e.m.", "95% CI").
- **Panel payload text changed; raw values did not.** Prose (`x_label`,
  `y_label`, `value_label`, `error_label`, `note`, `message`, `stats[].label`
  and `stats[].value`) is rewritten in place, so a test asserting those strings
  needs the new wording. Data values keep their record form and gain a display
  twin: `items[].display_label`, `series[].display_name`,
  `groups[].display_label`, `groups[].display_series`, `band.display_name`,
  `maps[].display_name` and `display_color_label`. The eye tracker's
  validation panel titles its axes "Horizontal gaze position (°)" and
  "Vertical gaze position (°)".

- **The dashboard's camera image streams.** It used to move about once a
  second, because each frame rode inside a full dashboard update that rebuilt
  every panel. Frames now travel on their own channel, about fifteen a second
  while paused and ten a second through a TRACKPixx3 calibration, and the page
  redraws only the image, with its frame rate printed under it.

- **A validation that does not pass is a warning you can accept.** The pause
  menu used to lead with *VALIDATION FAILED … recalibrate (C) before resuming*,
  in the fault colour. It now leads, in amber, with how the validation fell
  short and both ways on: SPACE resumes on it, C recalibrates. Resuming on it
  logs a WARNING and records the validation's numbers in the RESUMED event
  (`on_failed_validation`); the VALIDATION event and the per-target errors in
  the log are written whether it passed or not, as before.

### Added

- **Mid-trial reward: a phase can ask for a juice drop while the trial
  runs.** A task that declares `mid_trial_reward = True` (next to `reward`)
  may call `ctx.request_reward(pulses, reason)` from a phase. The request only
  queues; after the next flip the engine hands it to the rig's dispenser,
  which delivers on a worker thread (`QueuedReward`), so a pulse train never
  stalls the frame loop, and emits `REWARD` stamped with that flip, carrying
  `{pulses, reason, frame}` and `queued_behind` when earlier drops were still
  delivering. The delivery's end follows as a new reserved event,
  `REWARD_DELIVERED`, or as `REWARD_FAILED` with the same `reason`; a failure
  lets the trial finish and then takes the same pause flow an end-of-trial
  failure does. Every delivery in such a session — drops, the manual key,
  the end-of-trial pay — goes through the one worker, in order, and the
  runner waits for the drops before it pays the outcome, so no two pulse
  trains overlap. Rows gain `n_mid_trial_rewards` and
  `n_mid_trial_reward_failures`, and `rewarded` is True when any juice
  reached the subject during the trial; a trial that earned drops gets no
  `NO_REWARD`. Such a task is refused at build on a rig with no dispenser;
  `--mode test` and `--mode simulate` stand a simulated one in. A request
  from a task that did not declare it raises the new `RewardRequestError`.
  `alhazen.testing.ScriptedReward` holds and fails deliveries on a test's
  say-so, for deterministic threading tests. Nothing changes for a task that
  does not declare it. See "Mid-trial reward" in
  [docs/architecture.md](docs/architecture.md).

- **`LandingSample`: a landing phase that records where the saccade ended.**
  `LandingCheck` ends on the first frame gaze is inside the target region,
  which for any usable window is mid-flight: with a 3° window a 5° saccade is
  recorded 2–3° short of where it lands, biasing every analysis that filters
  on landing error. `LandingSample` (in `alhazen.task.phases`) ignores the
  region until the movement is over and judges the last valid sample once.
  It ends after a fixed dwell from saccade onset (`dwell_s`), or at saccade
  offset (`settle_speed_dva_per_s` with a `max_wait_s` cap): the first new
  sample slower than the threshold, where repeated samples are not counted
  and a blink is never settled. Onset is the flip-stamped `RESPONSE_ONSET`
  by default (`onset_event=`), the reference position may be a callable for a
  figure that moves, and either verdict may be `PhaseAction.ADVANCE`. It
  writes the familiar `endpoint_*` columns plus `endpoint_measured` (False,
  with no position, when no valid sample arrived), `endpoint_latency_ms`,
  `endpoint_reference_x/y_dva` and, in the saccade-offset mode,
  `endpoint_settled`. `depart_region="fixation"` makes it wait for the eye to
  leave that window: a blink counts as departure under the blink rule, so a
  blink at the cue stamps the onset with the eye still at fixation, and the
  first slow sample there would otherwise end the trial as a miss at
  fixation. With it, a sample still inside the window is never the endpoint
  and never settles, and an eye that has not left by the dwell or the cap is
  recorded as not measured. **`LandingCheck` is unchanged**, and its
  docstring now warns that its endpoint is where gaze entered the window. See
  [docs/architecture.md](docs/architecture.md) §5.2.
- **`InputFrame.gaze_t`: when the gaze sample was taken.** Seconds on the
  session clock, `None` whenever `gaze` is `None`. A display frame that brings
  no new tracker sample repeats the previous position, and until now a phase
  had no way to know: a speed computed across the repeat reads as zero, so a
  rule that waits for the eye to slow down could stop mid-saccade. A repeat
  now carries the same `gaze_t`, and the gap between two new samples is their
  real spacing rather than the nominal frame period. The EyeLink backend
  keeps a sample's first-read time for as long as the link hands back the
  same sample, where it used to restamp every read with "now"; the other
  backends already did the equivalent. A fake tracker that returns its own
  sample objects needs a `t` on them, as `GazeSample` always required. See
  [docs/architecture.md](docs/architecture.md) §2.1.

- **`alhazen.display.reflow(text)`**, the rule `show_message` applies, as a
  pure function with no display behind it — for an experiment that wants to
  see its instructions as the subject will, and in place of the
  line-joining each experiment's `run.py` carried its own copy of. Edge
  cases (`\r\n` endings, runs of blank lines, whitespace at either end,
  indented lines and list items) are in its docstring and in
  [docs/architecture.md](docs/architecture.md) §10.1.
- **`message_calls` on `SimulatedDisplay` and `testing.FakeDisplay`**: every
  `show_message` call as `(text, reflow)`, exactly as given, so a test can
  pin whether a caller kept its line breaks. `messages` is unchanged.

- **`TrialFeedback(keep_drawing=...)` keeps other stimuli on screen during
  feedback.** Feedback drew only the fixation point, so whatever the last
  measuring phase showed vanished on the frame feedback started — a figure the
  subject had just saccaded to blinked off at the moment they were told
  whether they reached it. `keep_drawing=("figure",)` names stimuli that are
  updated and drawn every frame, before the fixation point so the recoloured
  point stays on top; only the fixation point changes colour. A name the
  trial has no stimulus for fails when the phase starts, naming it, and
  naming the feedback stimulus itself is refused at construction. A trial
  that ended early with a non-completed outcome (a fixation break) keeps
  nothing, since the figure may never have been shown. The default is empty,
  which is the old behaviour.
- **`alhazen check-rig --record <path>`: the checkout leaves a written
  record.** Until now a pre-session checkout existed only as scrollback in
  whichever terminal was open at the rig, so nothing about it could be
  compared with the next one — and a rig that has been degrading for a
  fortnight passes every check on the morning it finally breaks. `--record`
  writes what each device *did*, per device: the reward pulse commanded and
  measured, every sync line by name with what was sent on it and which events
  it carries, what the recorder returned, how long the tracker took to
  answer, and the sorter's measured lag, units and dropped messages — plus
  the rig file, the alhazen version and git revision, and a timestamp. JSON
  at the path you name (sorted keys, so two runs diff line by line) and a
  readable rendering at `.txt` beside it; both written on a FAIL as well as a
  PASS, because the failing record is the one that says how far each device
  got. `CheckResult` gained an `evidence` mapping, and
  `alhazen.session.checkout` has `read_record` and `differences` for holding
  one checkout against another. **Nothing about the verdict changed**: `OK`,
  `FAIL` and the exit code are still decided by the checks alone. The exact
  command to type at the rig is in
  [docs/pre-session-checkout.md](docs/pre-session-checkout.md).
- **`alhazen sim-sorter`, and a rig config that rehearses the whole
  checkout.** The sorted-spike sorter is the one device `check-rig` depends
  on that no repository here contains — it is somebody else's program, on
  somebody else's machine — which made `FAIL spikes` the one line an
  experimenter met for the first time on the morning it mattered. The new
  command publishes the `docs/live-spikes.md` wire contract over ZeroMQ, so
  `alhazen check-rig --pulse` runs end to end with no probe in anything, and
  `--fault silent|announce_once|never_units|no_seq` publishes the specific
  non-conformances the contract names, so the failures can be rehearsed too
  rather than trusted. `examples/rig-rehearsal.yaml` wires every device in
  simulation and lists exactly which lines become the lab rig. The spikes are
  Poisson noise with no receptive fields: it simulates the transport, not the
  brain, and says so on every startup. See
  [docs/pre-session-checkout.md](docs/pre-session-checkout.md).
- **Figure export.** Every chart panel saves as an SVG at 89 mm or 183 mm, or
  as a PNG at 600 dpi, redrawn in the light theme with its styles, panel
  letter and legend inside the file. See "Figures for publication" in
  [docs/dashboard.md](docs/dashboard.md).
- **`shapes` on scatter panels.** A record column of circles and rects in the
  panel's units, outlined under the points: drawn once per distinct shape, in
  the colour of the one `color_by` level that showed it, or grey when several
  did. A malformed shape raises, naming the trial and the column.
- **`cross=True` on `grouped_mean`.** One bar per combination of several
  factors' levels, each with its own *n*.
- **Iris size on the dashboard's camera panel.** The TRACKPixx3's expected
  iris size, the setting LabMaestro adjusts when an eye keeps dropping out of
  tracking, can be stepped or typed under the live camera image while the
  session is paused or during a calibration. The session reads the device
  back and shows what it holds. Each change is logged and recorded as a
  TRACKER_SETTING event, a new reserved event. `eyetracker.iris_size_px` sets
  the size when a session starts; left unset, the size the device holds is
  logged.
- **The TRACKPixx3 calibration is plotted.** The Calibration panel was a
  verdict tile. After a calibration that took, it is now a plot like the
  validation's: each target and each eye's fitted gaze on it, with each eye's
  mean and worst error, computed from the raw eye vectors the device measured
  and the polynomial it fitted, as LabMaestro plots them. The CALIBRATION
  event carries the same per-target numbers.

### Fixed

- **A recording that started late or stopped early can be aligned.**
  `fit_alignment` anchored its seed search on the very first and last
  event, so when either had no pulse — the recorder started a few minutes
  after the session, or stopped before it ended — every seed tied that event
  to another event's pulse, and the fit was refused as a different session.
  It now also tries the first and last few events, as many as the matched
  threshold lets go unmatched (101 of 500 at the default 80%, never more
  than 128). The 0.99–1.01 scale bound and the matched-fraction refusal are
  unchanged, so a different session is still refused, and both refusals now
  say how many events and pulses were compared at each end. A perfectly
  regular train missing an end pulse, where a one-trial shift fits exactly
  as well, is now refused as too evenly spaced instead of returning either
  map. A stray pulse about one trial-gap before the session could
  previously shift the whole map by one trial without complaint — every
  event still matched, and the one extra pulse was reported at the far end;
  the closer-fitting map now wins.
- **The matched-fraction refusal no longer reads "80% < 80%".** Both numbers
  were rounded to whole percents, so 399 of 500 against the 80% threshold
  seemed to contradict itself. The fraction now carries as many decimals as
  it takes to be visibly below the threshold: "79.8% < 80%".

- **A trial that frame QA recycles is paid for what the subject did.** Under
  `frame_qa.policy: recycle_trial`, a trial whose display dropped too many
  frames becomes `DROPPED_FRAMES` and is served again. Its feedback already
  showed the subject's own result, but the reward was then decided on
  `DROPPED_FRAMES`: a correct response was paid nothing, and no `NO_REWARD`
  event said so. Reward now follows the response — the outcome kept as
  `outcome_before_frame_qa` — so a correct trial is paid (`REWARD`, or
  `REWARD_FAILED` if the pump fails) and a completed wrong one gets
  `NO_REWARD`, with the event naming that outcome. The trial is still served
  again for its data. `TrialResult` gains `outcome_before_frame_qa` and
  `response_outcome`. Frame QA judges the data, never the subject.
- **A SPACE pressed during a TRACKPixx3 calibration is no longer lost.** The
  calibration screens waited for keys with PsychoPy's `waitKeys`, which empties
  the keyboard buffer each time it starts waiting. A press made while the walk
  was reading the eye status, flipping or updating the dashboard was thrown
  away, so SPACE had to be pressed again and again, and the extra presses then
  accepted the next target at once. Keys are now read without emptying the
  buffer, which is cleared once when the guide or each target appears. P, the
  session's pause key, now stops the walk and goes back to the pause menu, as
  ESC does.
- **A stray vertical line at the left edge of every line chart.** The hover
  crosshair's stylesheet `opacity` outranked the attribute that hides it.
- **A grouped panel drew its first two factors in the same colour.**
- **Several factors side by side looked like the cells of a design.** The
  panel now says they are marginal means.

## 1.4.4 - 2026-09-10

### Fixed

- **A message taller than the screen shrinks to fit, and says so.**
  `show_message` drew its box centred at the usual letter size whatever the
  text's length, so instructions that laid out taller than the window lost
  their first and last lines off the top and bottom of the screen, and nothing
  was logged. A rig's subject instructions did exactly that. The letters now
  shrink, keeping the same number of characters to a line, until the box fits
  in 95% of the screen's height, and a WARNING says by how much so the text
  can be shortened. They never shrink below 60% of their usual size. Past that
  the box is drawn from the top of the screen, so the text reads from its
  start, and the overflow is logged as an ERROR.

### Changed

- **In simulate mode, the break between blocks resumes by itself after 10
  seconds if nothing is pressed.** A simulation on a real display has a
  keyboard wired, so its break waited for a SPACE that nobody watching a dry
  run had a reason to press. The rest screen now says it will resume by
  itself. Any key other than resume or quit, at the rig or in the dashboard,
  means somebody is there, and from then on the break waits for them. A run
  with no keyboard wired still resumes at once, and fault pauses, such as a
  failed reward or validation, never time out. Real sessions and test mode are
  unchanged: their breaks end when the experimenter says so. `build_session`
  and `SessionRunner` take the wait as `rest_resume_after_s`.

## 1.4.3 - 2026-09-10

### Fixed

- **The pause screen no longer draws its heading over the menu.** The heading
  and the menu rows sat at fixed distances below the panel's top, which left
  room for one line of heading. A fault heading is a sentence, such as "6
  TRIALS FAILED IN A ROW — last NO_SACCADE; check the calibration (V), the
  subject, and the stimulus before resuming", and at heading size it wrapped
  onto second and third lines drawn straight over the first rows of the menu,
  so the screen was unreadable. Every part of the menu is now measured and
  stacked below the one above it. A heading too long for one line is drawn as
  its headline, with the instruction after its dash beneath it at reading
  size; a short one such as "BLOCK 1 OF 2 COMPLETE — REST" is still drawn
  whole. The panel grows when the menu needs more room than its usual share
  of the screen, and a menu taller than the screen says so in the log.

### Changed

- **Tagging a release no longer tries to publish to TestPyPI and PyPI.** No
  trusted publisher is registered for this repository on either index, so
  every release run failed at the upload and showed red even when the release
  was fine. `release.yml` now runs the version gate and builds and checks the
  wheel and sdist, and nothing else. `docs/versioning.md` says how to bring
  publishing back.

## 1.4.2 - 2026-09-10

### Fixed

- **Every text file alhazen reads or writes names its encoding.** Thirty-four
  reads and writes left it to the locale, which is UTF-8 on Linux and macOS
  and cp1252 on the Windows rig. There, a non-ASCII character in a config
  value loaded as different characters with no error; a non-ASCII trial or
  event field went into the CSV as cp1252, for pandas to refuse or mis-read;
  and a character cp1252 has no code for raised inside the recorder in the
  middle of a session. Files a person writes by hand — rig and params YAML,
  scene files, the photometer CSV and the participants table — are read as
  UTF-8 that tolerates the byte-order mark Windows editors add. Everything
  else is plain UTF-8, and nothing is written with a byte-order mark.

  A test now fails if any module reads or writes text without naming an
  encoding. It has to be mechanical: CI does not run on a cp1252 machine, so
  a test that writes a file and reads it back passes there either way.

  Files already on disk read the same when they are ASCII, and every run
  directory checked so far is: YAML snapshots escape non-ASCII, and the CSVs
  hold outcome names and numbers. A CSV an older version wrote with a
  non-ASCII value in it now fails loudly on read instead of being quietly
  mis-decoded.

## 1.4.1 - 2026-09-10

### Fixed

- **A recycled trial ends the failure streak, and the streak's pause names a
  failing display.** The engine only recycles a trial the subject completed,
  but the runner skipped recycles when counting failed trials in a row
  instead of letting them end the streak. On a display dropping half its
  frames, a rehearsal's completed trials were all recycled, the fixation
  breaks and missed saccades between them joined into one streak, and the
  session paused on "6 trials in a row" telling the operator to check the
  calibration. A recycle now ends the streak like the completion it was.
  When the failures that do form a streak happened on trials that dropped
  more frames than frame QA's budget, the pause says so and sends the
  operator to the display first, because a panel missing vsyncs causes real
  fixation breaks. Frame times on a simulated display are not counted as
  evidence, since they measure the host's scheduler.
- **`alhazen_git_describe` reads `unknown` when git refuses to look, not `not a
  source checkout`.** Only git's own "not a git repository" earns that label.
  A directory that does not exist, or a repository git will not open for the
  current user, is git failing to answer. A shallow clone with no tags is
  described by its commit, and a test now pins that because experiment CI
  clones alhazen that way.

## 1.4.0 - 2026-09-10

### Fixed

- **The run snapshot records alhazen's version.** Every snapshot alhazen had
  ever written said `alhazen_version: unknown`. `config/snapshot.py` looked the
  version up under the bare name `alhazen`, which belongs to an unrelated
  project on PyPI — the exact trap `alhazen/version.py` exists to close — so
  the lookup found nothing, or, on a machine with that project installed,
  found theirs. It now calls `get_version()`, and a test fails if any module
  other than `version.py` looks a distribution version up itself. An
  integration test had checked the field only for being non-empty, which
  `unknown` is, so it passed the whole time.

  **Do not trust `alhazen_version` in any snapshot written before 1.4.0.** The
  run's date, `experiment_git_sha` and `environment_digest` are what is left
  to narrow down which alhazen produced it.

### Added

- **`alhazen_git_describe`, in the snapshot's provenance and in the run
  report.** Between releases `main` carries the previous release's number, so
  a run made from a source checkout records a version that several different
  trees share. The describe string — tag, commits past it, `-dirty` —
  identifies the code. It is taken only when alhazen is running from a git
  clone of itself: an installed alhazen inside another repository's
  virtualenv would otherwise be given that repository's commit, and on a
  scratch repository it was. Otherwise it reads `not a source checkout`,
  meaning the version alone identifies the code, or `unknown` when git could
  not answer. An additive key; no existing key changed meaning.

## 1.3.1 - 2026-09-09

Documentation and one log line, cut as its own release rather than left on
`main`: three experiment repos install alhazen by cloning `main`, so anything
sitting in `Unreleased` is already running in their CI under the previous
release's number. A small release makes what they are running nameable.

### Changed

- **`read_run` says what the clock fit cost, on every read.** The worst
  residual is the error bar on every session time the reader produces — every
  latency, every event alignment — and it was computed and then discarded.
  "The fit passed" is not the same fact as "the fit was tight to a tenth of a
  millisecond", and a number nobody sees cannot be used. One INFO line with
  the residual, the mark count and how many were dropped.
- **`FrameQAConfig` says to set its thresholds from the frame log rather than
  from what the policy did.** `frames.csv` holds the intervals; a recycle
  count or a run of aborts is a decision made from them under whatever
  thresholds were in force, so tuning the thresholds from those tunes a
  number against itself.
- **`TrialFeedback` says what an acceptance region cannot distinguish.** When
  the acceptance radius plus the fixation radius reaches the target's
  eccentricity, every saccade large enough to count as leaving fixation
  already lands inside the region, so an undershoot can never go red.
- **`docs/versioning.md` says that a downstream pin follows the push to
  `main` and never leads it**, and that between releases `>=X.Y.Z` is
  satisfied by two different alhazens — the tag, and a `main` that has moved
  past it. An experiment repo that installs from a clone of `main` resolves
  its pin against `main`, so a floor raised before the release commit lands
  fails resolution with a message that reads like a broken pin, and a green
  run there is evidence about `main` rather than about any release.

## 1.3.0 - 2026-09-09

### Changed

- **A phase that declares `must_be_last` is now the trial's closing phase,
  and runs whatever the trial ended as.** The engine returned as soon as any
  phase produced an Outcome, so a trial that ended early — a fixation break,
  a saccade that never came — never reached its last phase. `TrialFeedback`
  was therefore unreachable on exactly the trials a subject most needs to
  hear about: a pilot came back with 72 completed trials all showing feedback
  and 7 failures showing none. There was no way for a task to work around it,
  because the only way to stop a procedural phase from ending the trial is to
  have it ADVANCE, which lets a broken fixation fall through into the phase
  that measures the response.

  A closing phase reads how the trial ended from `TrialContext.outcome`, and
  what it returns is discarded when the trial already had an outcome: feedback
  is shown for a fixation break, it does not turn one into a completed trial.
  It does not run on `PAUSED` or `ABORTED` — neither is a trial result, and
  telling a subject they failed a trial they were still in the middle of would
  be a lie.

- **`TrialFeedback` calls a trial that ended with a non-completed outcome a
  failure without consulting `verdict`.** The predicate judges a measurement,
  and a fixation break has none; a predicate that answers True by default
  would otherwise show a green point for a trial the subject broke.

### Added

- **`TrialContext.outcome`** — how the trial ended, set by the engine before a
  closing phase runs and `None` everywhere else.

## 1.2.2 - 2026-09-09

### Fixed

- **Frame QA no longer judges a display that has no panel.** A simulated
  display's flip times measure how accurately the host can wait between them,
  which on a loaded machine is not the rate the rig file asks for. The
  scaffolded lab rig ships `recycle_trial`, so its own acceptance run —
  `--mode simulate --headless`, the documented way to run an experiment on a
  CI box — aborted with "the display is not holding its 120 Hz refresh" when
  the machine was busy. There was no display. The policy is stood down to
  `log` at build time, with a line saying so; the intervals are still
  recorded and still reach `frames.csv` and the dashboard's timing panel.
  `SimulatedDisplay.measure_refresh_rate` has reported its paced rate for the
  same reason since it was written.

## 1.2.1 - 2026-09-09

### Fixed

- **An unattended run no longer hangs at a pause when the rig config enables
  the dashboard.** The pause asked whether a browser was serving before it
  asked whether anyone was at the rig to answer, so a rig with
  `dashboard.enabled` sat in the browser loop waiting for a click nobody was
  there to make. With the block break added in 1.2.0 that was every simulated
  run of every experiment with more than one block: 28 trials and then
  nothing. The unattended check now comes first, the browser is told the
  session carried on, and the skipped pause is logged at WARNING.
- **Frame QA counts a trial as recycled only where one is recycled.** The
  monitor made the `recycle_trial` verdict for every trial over the
  dropped-frame budget and counted it towards `max_consecutive_recycles`,
  while the engine applied it only to a COMPLETED trial. A run of fixation
  breaks on a display dropping the odd frame could therefore abort the
  session blaming the panel, with no `DROPPED_FRAMES` row in the data to
  support it. `FrameMonitor.end_trial` now takes `completed`.
- **The clock fit proves that a dropped alignment mark is a stamping delay**
  rather than asserting it. A mark is dropped only if it is late, isolated
  (both neighbours on the line) and interior; a clock that stepped during the
  first or last trial used to be inside the five percent budget and was
  quietly re-timed. The 198-mark case from the pilot is unaffected.
- **A fault heading comes back down when the procedure succeeds.** A failed
  validation put a red heading on the pause screen that nothing removed, so a
  successful recalibration left it up and a block break's REST heading never
  returned.
- **The run of failed trials counts only what the subject did.** A completed
  trial whose reward pump failed did not clear the count, and `DROPPED_FRAMES`
  — a display fault with its own counter — was counted as a subject failure.
- **`--mode measure` draws the ruler.** A key left in psychopy's buffer by an
  earlier measurement ended the ruler before its first flip: a black screen,
  and a report saying a bar was drawn.
- **An unregistered monitor is a warning, not an INFO line.** The session runs
  on the rig config's geometry with no measured gamma, which looks identical
  to one that inherited a calibration.

### Note

- **`FEEDBACK` became a reserved event name in 1.2.0.** Reserved names are
  append-only by contract, but a task that already declared `FEEDBACK` of its
  own is refused at session build from 1.2.0 on. Rename it, or use
  `TrialFeedback`, which emits it.

## 1.2.0 - 2026-09-09

### Added

- **`read_run_binocular`, for an experiment whose measurement is the relation
  between the eyes.** `read_run` reduces a recording to one eye, which is what
  most experiments want and is none of what a vergence experiment wants:
  vergence is the difference between the eyes and `average` is not vergence
  either. The new entry point reads the same file once and keeps both, as
  `left_x_dva`/`left_y_dva`/`left_tracked`/`left_pupil` and their `right_`
  equivalents, in the same degrees-from-centre the monocular reader uses. The
  header mapping, the clock fit, the blink rule and the bounds check are the
  same code, so nothing verified is re-implemented to get there.

  Two `tracked` flags rather than one, deliberately: a single flag meaning
  "both eyes" is a different predicate under the same name, and it hides the
  case that matters most — one eye lost while the other tracks. Encoding loss
  only as NaN loses that case too, since `(finite + nan) / 2` is nan, so a
  version estimate silently discards the surviving eye's answer; measured at
  50 of 500 samples on a recording where only the left eye blinked. Vergence
  is not a column, because its absolute value carries the subject's tonic
  vergence and both eyes' calibration offsets and means nothing until it is
  baseline-subtracted — a column would invite plotting it raw. Designed with
  the kde-vergence experiment, whose own adapter it replaces.
- **A session pauses after too many failed trials in a row.** A task's
  params may carry `max_consecutive_failures`, read by name the way `iti`
  is; after that many non-completed trials back to back (PAUSED excluded)
  the session stops at the pause screen with the count and the last outcome
  as its heading, and the count restarts after the pause. It is the task's
  number because what is routine for one design is a subject who cannot see
  the stimulus in another. The case behind it: a session that completed
  none of 33 trials, every one a fixation break, on a calibration that
  passed but sat at the edge of the fixation window, and ran to its end with
  nothing on screen saying so.
- **The monitor is named after the rig file, and registration reads the
  record back.** `load_rig` names an unnamed `monitor` after the file's stem
  (`rig-lab.yaml` registers as `rig-lab`), so two rig files on one machine
  never share PsychoPy's one registration and overwrite each other; a
  `monitor.name` in the file still wins. `monitor register` now looks the
  record up after writing it and refuses if PsychoPy hands back different
  numbers from the ones just given — a stale file under the same name, a
  unit converted on the way in — rather than leaving that for the next
  window to refuse.
- **Trial feedback, with the verdict kept apart from the outcome.** A new
  last phase, `TrialFeedback`, turns the fixation point green or red for a
  fixed time, writes `feedback` (`success`/`failure`) on the record, and
  emits the reserved event `FEEDBACK` on the flip that showed it; the
  session's new `FeedbackSounder` beeps from that event (a phase touches no
  hardware), switchable with `display.feedback_beeps`. The verdict is the
  task's own predicate over the record — an acceptance region, a latency
  bound — and the outcome is the task's too and unchanged by it: a saccade
  that missed is still a completed, scored measurement, and re-serving it on
  the basis of where the eye landed would bias every cell toward its own
  hypothesis. The phase declares it must be last and the engine refuses it
  anywhere else, so feedback is never on screen while something is being
  measured — for a display whose premise is one ink value and one
  background, a red dot mid-trial is a third luminance in the measurement.
  `LandingCheck` accepts `PhaseAction.ADVANCE` in place of either outcome so
  a feedback phase can follow it. The fixation point gained `set_color`, and
  the simulated stand-in records the colours it was given.
- **The session takes the break between blocks.** A block boundary was a
  log line and the experimenter's memory. Now a `BlockPlan` leaves a pending
  break when a block that served trials ends and another follows, and the
  runner takes it before the next block's first trial: the pause screen
  comes up headed `BLOCK 3 OF 6 COMPLETE — REST` — the count, because "how
  much longer" is the one question a break gets asked — in the terminal
  green the instructions use rather than the fault red, so a subject resting
  is never looking at the screen that means a calibration died. It stays up
  until SPACE, goes on the record as `PAUSED` with `reason: block_break`, and
  `blocks.breaks: false` turns it off for a design whose blocks are analysis
  structure only.
- **Docs: test versus pilot.** A section in [docs/modes.md](docs/modes.md)
  on what `--mode test` reduces and what it deliberately does not (block
  structure, with the rationale from `modes/rehearsal.py`), why a default
  config and a pilot config can land on the same trial count from opposite
  directions, and how the two compose as `--mode test --params <pilot>`.
- **`--mode measure` ends by drawing the ruler.** It used to print what a
  10-degree bar should measure and send the operator to run `alhazen
  calibrate ruler` separately; one expected the bar and did not get one. The
  bar is now the last measurement, drawn on the same window everything else
  was measured through, with the centimetres to check between its ticks in
  the report. Skippable with `--skip ruler`, since it is the one measurement
  that needs a person holding a tape.

## 1.1.0 - 2026-09-09

### Fixed

- **The TRACKPixx3's gaze report is a calibrated read, and the backend now
  says so.** With no calibration on the device, `TPxBestPolyGetEyePosition`
  returns NaN for every position whether or not the camera sees an eye, and
  the session reported it as "no eye" — the wrong diagnosis, for an afternoon
  on the rig. The backend now reads the raw eye vectors the same call hands
  back (pypixxlib's wrapper throws them away), keeps the device's calibration
  state (read at `configure()` and after every `calibrate()`), gates
  `get_gaze()` on it with one warning per uncalibrated stretch, and offers
  `gaze_status()`, which says whether it was the calibration or the eye that
  was missing. `SessionRunner` asks a tracker with that capability before
  trial 1 and pauses with `TRACKER NOT CALIBRATED` as the reason. The device
  keeps a calibration across runs, so the log now says at `configure()`
  whether the session starts on one nobody in the room made.
- **`--mode measure` measured the wrong flip, an uncalibrated tracker, and
  printed vendor chatter as if it were an error.** The key-latency prompt was
  drawn by `show_message`, which already flips, and then flipped again — so
  the prompt vanished and the latency was timed from the blank flip. The
  tracker accuracy check compared uncalibrated gaze with target positions;
  it now calibrates first through the tracker's own `calibrate()`, names the
  calibration in the report, and refuses to report an accuracy when the
  calibration was aborted or failed. And pypixxlib's "Recording data is not
  yet directly implemented" print — from two methods that work perfectly
  well — is captured and logged as expected chatter at DEBUG, with anything
  else the library prints kept at INFO.
- **`n_dropped_frames` is 0 on a clean trial, not absent.** The engine
  created the column on the first drop, so a clean trial wrote an empty cell
  that read back as NaN: a column mean overstated drops by a third,
  `astype(int)` raised, and `alhazen report` dropped clean trials from its
  own table. The counter is zeroed at trial start under every marking policy,
  and the report reads an old run's empty cell as 0.

  This does change what lands on disk — a cell that was empty is now `0` —
  and the preamble above reserves changes to column meanings for a major
  version. It is in a minor because the *meaning* is unchanged: an empty cell
  always meant no drops, every file written before this release still reads,
  and `alhazen report` reads the old empty cell as the zero it meant. The
  promise protects a stranger's year-old analysis; a change that keeps their
  files readable and their columns meaning what they meant does not break
  it. Noted here so that nobody reading the preamble literally either blocks
  the next such fix or quietly ships one without saying so.
- **`session.log` is written as UTF-8.** It used the platform default, which
  on Windows is cp1252, and every line with a dash or a degree sign came back
  from the rig as mojibake.

### Changed

- **Frame QA has a proportional policy, and an inert threshold is a config
  error.** `frame_qa.max_dropped_per_trial` was only read under `abort_run`;
  under `mark_trial` it sat in a rig file reading like a tolerance and did
  nothing, and the analysis downstream, excluding on any drop, emptied two
  thirds of a rehearsal's design cells. New policy `recycle_trial` ends a
  trial that dropped more than `max_dropped_fraction` (default 10%) of its
  frames as the reserved outcome `DROPPED_FRAMES` — `completed=False`, so the
  scheduler re-serves the condition exactly as it re-serves a fixation break
  — keeping what the outcome would have been as `outcome_before_frame_qa`
  and the reason as `frame_qa_reason`; a fraction rather than a count because
  three drops are a tenth of a 30-frame trial and nothing in a 350-frame one.
  `max_consecutive_recycles` (default 5) in a row abort the run with a
  message naming the display, so a panel that is not holding its refresh
  cannot re-serve every trial forever with a subject in the chin rest.
  Setting `max_dropped_per_trial` under any policy but `abort_run`, or
  `max_dropped_fraction` / `max_consecutive_recycles` under any but
  `recycle_trial`, is refused when the rig loads — a threshold that does
  nothing is the thing this refuses. (`DROPPED_FRAMES` joins `PAUSED` and
  `ABORTED` as a name a task cannot declare.)
- **The session log records the session, not its dropped frames.** A
  72-trial rehearsal's log was 310 lines: 308 identical per-frame warnings
  and two of anything else, and it stopped mid-trial whether the session
  crashed or ended. Per-frame drops are now DEBUG (the frame log holds every
  interval) and one WARNING per trial that dropped anything sums the trial
  up. What is INFO is the structure: `session start`, a `devices:` line, one
  `setup:` line per thing the mode decided (reductions, stood-down devices —
  `ModeSession.describe()` now goes into the log as well as the terminal,
  because a terminal is not part of the run directory), `block N of M
  starts/ends` from `BlockPlan`, every validation's per-target errors and
  every drift correction beside the calibration verdicts already there, one
  line per trial with its outcome and reason, and `session end:` with the
  status and outcome counts — or `session end: FAILED … <exception>` at
  ERROR.

- **Every mode runs on every rig.** A rig file describes a machine — its
  panel, its devices, where its data goes — and says nothing about what you
  are about to do on it; that is the mode's business. Simulate mode used to
  refuse a rig that configured real hardware, which made the file that
  described the rig the one file the rig could not rehearse on, and the
  scaffold answered by shipping a file per *purpose* (`rig-sim`, `rig-view`,
  `rig-auto`, `rig-mouse`): the machine's file with a device left out or
  swapped for a stand-in, so the machine's numbers lived in five places.

  Now the mode decides what to do with the machine, in one pure function
  (`alhazen.modes.session.rig_for_mode`), and prints what it decided before
  trial one. `simulate` stands the rig's real devices down instead of
  refusing them: the task's autopilot takes the tracker's place, `nidaq`
  reward and sync become `simulated` (deliveries and pulses logged, not
  fired), a `spikeglx` recorder becomes `simulated` and a live spike stream
  is dropped — each a line in `describe()`. `test`, on a rig with no
  tracker, takes the mouse cursor as gaze. The rig file itself is never
  touched; the substituted copy is what `build_session` gets and what the
  snapshot records. `run` drives the rig exactly as written.

  Two new flags override the machine itself, and each belongs to exactly one
  mode: `--headless` (simulate: no window opens and the dashboard does not
  open a browser — CI, ssh) and `--mouse` (test: the cursor as gaze on a rig
  whose tracker is off). Any other mode refuses them by name with the reason
  (`alhazen.modes.flag_refusal`), exit 2, before anything loads.

  `alhazen new` therefore scaffolds two rig files, one per machine:
  `rig-mac.yaml` (a development laptop: a window, no devices, `data_root:
  data`) and `rig-lab.yaml` (the rig). `rig-sim`, `rig-view`, `rig-auto` and
  `rig-mouse` are gone, and so is the `data/dev` convention — `test` and
  `simulate` redirect to the rehearsal root themselves, so no rig file needs
  a second data root for the purpose. The scaffold's `run.py` defaults to
  `rig-mac.yaml`, and its README, `alhazen new`'s closing hints and the docs
  ([docs/modes.md](docs/modes.md#every-mode-on-every-rig)) are rewritten
  around the two files. An experiment that kept a purpose rig can delete it:
  `--mode simulate --headless` on the lab rig is what `rig-sim` was for.

### Added

- **`TRIAL_RECORD_COLUMNS`, and a contract test that drives real trials.**
  The columns the framework writes onto a trial record are named once, in
  `core/trial.py`, and exported — so an analysis in another package imports
  the name instead of typing it. It has to be exported: one experiment's
  dropped-frame exclusion read `dropped_frames` where alhazen writes
  `n_dropped_frames`, matched no trial for the life of the experiment, and
  kept a green suite the whole time because its own fixture was written in
  the same wrong name. `tests/unit/test_contracts.py` now pins the names by
  running real trials through the engine and the runner and comparing what
  they produce against the tuple, in both directions, so a rename at a write
  site fails there rather than downstream. The names are in
  `tests/fixtures/contracts.json` as part of the run-layout contract, which
  already promised column meanings.

- **A ViewPixx (TRACKPixx3) reader, `analysis/io/viewpixx.py`.** Reads a
  run's `*_gaze.csv` and `*_gaze-messages.csv` onto the session clock: an
  affine device→session **fit** from the two-clock message pairs, refused
  when its worst residual exceeds a sample period; a sample table in degrees
  from the screen centre where a lost eye or the device's blink flag is a NaN
  row at its own time rather than a missing one (so a differentiator cannot
  interpolate across a blink and invent a saccade); pupil diameter when the
  file has it; `average` as the mean where both eyes are tracked, by the same
  rule the live backend applies; `event_times` and `trial_spans` from the
  messages; and `gaze_frame`, an explicit setting for which way the device's
  `Screen X/Y` point — centred px with y up for a TRACKPixx3 this backend
  calibrated, which a calibrated accuracy check on the rig has now measured
  rather than argued. Reading the wrong frame displaces every position by
  half a panel while leaving the cluster as tight as ever, so `read_run`
  refuses a run with a quarter or more of its tracked gaze off the panel
  (naming the other frame), warns above a few percent, and takes
  `check_bounds=False` for gaze that really was off the panel. Its column
  names are the device's own — `Timestamp`, `Left Screen
  X`, VPixx's `Right Fixaion` typo included — matched regardless of the
  header's tabs and spaces, and pinned by a test against
  `tests/fixtures/trackpixx3/`, the header and messages of a real recording:
  the reader that preceded it, in an experiment package, passed every test
  written against fixtures in the names it wanted and could not open a real
  file.
- **A *Frame intervals* panel on every dashboard.** A histogram of every
  flip-to-flip interval, in eighths of a frame period, built by the runner
  from its `FrameMonitor` (`dashboard.panels.frame_intervals_panel`) and
  filed under *Session*. The stats strip counts the frames **under half a
  period** and turns red if there are any: impossible on a vsync-locked
  display, so the flip is not waiting for vsync — which a headless rehearsal
  here had 338 of behind a perfect-looking median, and no dropped-frame count
  could show ([docs/dashboard.md](docs/dashboard.md#frame-timing-panel)).

- **A calibration guide, validation and drift correction, and an Eye
  tracker tab on the dashboard.** Before a calibration starts, the subject
  display shows a guide (`devices/eyetracker/guide.py`): which tracker,
  which eye the session reads, how many targets over what part of the
  screen, whether the experimenter presses SPACE for each target or the
  tracker moves on by itself (`eyetracker.calibration_advance: manual |
  auto`), the keys, and — on a TRACKPixx3 — a live line saying which eyes
  the camera sees. `calibrate()` now returns a `CalibrationResult` (`ok`,
  layout, target count, eye, advance mode, the device's own note).
  Validation (the same targets again, per-target error in degrees, passing
  when the *worst* is within `accuracy_max_deg`) and drift correction (one
  centre target, the offset applied to every gaze position from then on
  unless it exceeds `drift_max_deg`) are new, generic over the `EyeTracker`
  protocol (`devices/eyetracker/procedures.py`), so they run the same way
  on every backend and are tested on the scripted one. A validation runs by
  itself after every calibration that was not aborted and that the tracker
  did not itself call bad (`validate_after_calibration`). The pause
  screen offers them as `V` and `D` beside `C`, the dashboard as *Validate*
  and *Drift correct* buttons; while one runs the dashboard's status reads
  *calibrating* and follows the walk target by target, and a new *Eye
  tracker* group shows the camera image (TRACKPixx3, `eyetracker.
  camera_image`), the calibration verdict, the validation's targets and
  gaze on a degree grid with its errors, and the drift offset. All three go
  on the record as the reserved events `CALIBRATION`, `VALIDATION` and
  `DRIFT_CORRECTION`. The EyeLink's `calibration_type` is checked against
  the layouts its Host PC accepts when the rig loads. The session's side of
  all this is `session/eyetracker.py` (`EyeTrackerMonitor`), which
  `SessionRunner` now takes as `eyetracker=` in place of the `on_calibrate`
  callable. Documented in [docs/eye-tracker.md](docs/eye-tracker.md).

- **Instruction screens look like a terminal.** Every message the session
  puts on the subject display — the instructions, `stage: 2`, the
  calibration guide — is drawn as monospace text in pale green on a
  near-black panel with a green outline, sized to what it says and centred
  on the screen, the way the pause menu is drawn in orange and a fault in
  red (the green is `display/palette.py`, the orange and red stay with the
  menu in `session/pause.py`): the border colour alone says which of the
  three a screen is. The two faces the panels use (Noto Sans for headings,
  DejaVu Sans Mono for everything laid out in columns) are registered from
  the copies PsychoPy and matplotlib ship when the display opens, and the
  session log warns by name when a face could not be found at all — pyglet
  would otherwise substitute the system default without a word.

- **A live spike source behind the device seam** (`devices.spikes`): the
  `SpikeSource` protocol with a `spikeglx` backend — SpikeGLX's remote
  command server through the official SpikeGLX-CPP-SDK bindings, imported
  lazily and named in the error when absent — and a `simulated` sibling
  whose configured ground-truth receptive fields fire to the session's own
  stimulus events, so a live pipeline runs and is *asserted on* (known
  field in, same field out) with no hardware. A background thread fetches
  the stream, the new `alhazen.neural` package turns it into threshold
  crossings (median CAR, moving-average high-pass, −kσ against a robust
  noise estimate, chunk-boundary-safe) and places them on the session
  clock with the live estimator's error budget stated. Thread faults
  re-raise on the session's own thread at the next drain — a silently dead
  stream would read as "the neurons stopped responding", which is a
  scientific claim, not a connection status. `check-rig` covers it;
  simulate mode counts a real one as hardware and refuses it. Documented
  in [docs/live-spikes.md](docs/live-spikes.md).

- **A live-analysis seam on Task** (`Task.live_analysis(wiring)` →
  `task/live.py`): between-trials computation that consumes a device,
  contributes its own dashboard panels, and saves an artifact in teardown
  before the manifest is written — never inside the frame loop. The
  dashboard gained the matching `heatmap` wire form (small multiples on one
  shared colourbar, unmeasured cells drawn as unknown rather than zero,
  theme-following via the ordinal ramp). The first user is the
  [rf-mapping](https://github.com/sh4r11f/rf-mapping) experiment, which
  maps V1/V2/V4/MT receptive fields live on exactly these seams. (Its
  tasks briefly lived in this repo as `alhazen.task.templates` between
  releases; they moved to their own repo before ever shipping, so nothing
  released changes.)

- **Movie mode** (`--mode movie`), the sixth way to start an experiment: write
  the conditions to `.mp4` files, for a distributable demo of a stimulus a
  figure in a paper cannot carry. The task implements one hook —
  `Task.movie_clips(setup)`, returning `alhazen.modes.movie.MovieClip`s that
  yield numpy frames, one per screen flip — and the mode owns everything after
  the pixels: the encoder, `--scale`, `--clip` selection, and `--sheet`, which
  tiles every clip into one labelled movie on a common clock. Frames are cut
  against the geometry and refresh rate of the rig `--rig` names, and float
  frames outside 0..1 are refused by name rather than clipped, so a
  compositing bug cannot ship as a movie that looks merely "a bit off". The
  encoder is the new `[movie]` extra; the mode names it if it is missing.
  Because `--mode` choices come from the `Mode` enum, every experiment's
  `run.py` gains the flag by upgrading alhazen — implementing the hook is the
  experiment's only part. Grew out of `amodal-averaging`'s own movie writer,
  which carried four hundred lines of encoder plumbing no experiment should
  have to write twice.

- **One rig file per purpose.** `alhazen new` now scaffolds the full set of
  dev rigs both existing experiments had grown by hand — `rig-view.yaml`
  (demo/movie), `rig-auto.yaml` (simulate, dashboard up), `rig-mouse.yaml`
  (test, mouse cursor as gaze), `rig-mac.yaml` (a Mac dev machine, with the
  Retina device-pixels-versus-points notes) — beside the existing
  `rig-sim.yaml` and `rig-lab.yaml`. Every dev rig points `data_root` at
  `data/dev`, so a rehearsal can never land where the analysis looks for
  subjects, and each file states that its monitor numbers are a starting
  point to be measured, not a measurement. The scaffold's `run.py` is also
  rewritten onto `alhazen.cli.modes.run_experiment`, so a new experiment
  starts in any mode from day one instead of only `run`. Documented in
  [docs/modes.md](docs/modes.md#one-rig-file-per-purpose).

### Fixed

- **A TRACKPixx3 session no longer hangs after a calibration, drops frames
  on every gaze read, or accepts a calibration the device did not keep.**
  Three rig findings (2026-09-01). The per-target calibration call switches
  the device's free-run sampling off and re-points its sample ring at a small
  buffer of its own; the next per-trial drain then saved from a read pointer
  into a ring that no longer existed, and never returned — Windows killed the
  session as "not responding". Every drain now checks the ring is the one it
  was armed with and re-arms it otherwise, and `calibrate()` drains first
  and re-arms after. A gaze read is a USB round trip with a 20-40 ms tail on
  one call in five; read on the render thread it dropped ~30 frames per
  trial at 120 Hz, so the backend now reads on its own thread (one lock
  around every call into libdpx) and a frame only copies the newest report,
  discarding one older than 100 ms. The calibration screen shows whether the
  camera is fitting a pupil in each eye, refuses to accept a target while it
  is not, and checks `isDeviceCalibrated()` after the fit — a "calibrated"
  session with no eye in the image was the tracking-lost sentinel forever.
  The PsychoPy backend also claims the foreground and presents the
  instructions twice: the dashboard's browser window took focus as they were
  drawn and that frame never reached the panel.
- **The TRACKPixx3 backend brings the device up itself, and connects on a
  real rig.** pypixxlib 1.9.2's `TRACKPixx3.open()` leaves libdpx addressing
  the camera controller and then writes the video-overlay register, which is
  on the DATAPixx3 — `DPX_ERR_SETREG16_ADDR_RANGE` on every healthy rig, so
  `check-rig` and every session failed at `connect()`. The backend now does
  what VPixx's own demos do: constructs the tracker object (which opens the
  link), re-selects the DATAPixx3, hides the overlay, wakes the tracker and
  flushes the register cache, then reads libdpx's sticky error flag, which
  its free functions never raise on their own. The missing-package error and
  `docs/getting-started.md` now say where pypixxlib actually comes from: the
  Software Tools installer leaves a source archive on the rig, and that
  archive is what to `pip install` into each environment.

- **A simulated display now paces its frames on time.** `SimulatedDisplay`
  slept the whole remainder of each frame, and a sleep returns one scheduler
  tick late; on Windows that tick is 15.6 ms, so a 60 Hz simulation ran at
  31 ms a frame, every flip was flagged as dropped, and a ten-minute
  rehearsal wrote a megabyte of warnings. It now sleeps to within 2 ms of
  the deadline and polls the clock for the rest, and asks Windows for 1 ms
  ticks while it is open (`timeBeginPeriod`, released on `close()`), which
  is what Python 3.10's `time.sleep` needs to be finer than a frame.

Findings of a post-merge adversarial review of the movie-mode PR, all
verified before fixing:

- **A fresh scaffold now answers every command it prints.** The template task
  implements `demo_views`, `movie_clips` and `simulation` (the smallest
  honest version of each, to build on) — previously `alhazen new`'s own
  closing message and the rig headers printed `--mode demo/movie/simulate`
  commands that all exited with "implement X to use this". The slow
  acceptance test now runs simulate and movie on a scaffolded package.
- **Movie mode's failure modes got loud and clean.** imageio-without-ffmpeg
  (the exact partial install the extra exists to prevent) and a missing
  Pillow now raise the ConfigError naming `alhazen-vision[movie]` instead of
  raw backend tracebacks, and Pillow is pinned in the extra (`>=10.1`, which
  the caption APIs need). A clip that changes frame shape — or switches
  luminance/RGB — mid-stream is refused naming the clip instead of dying in
  the encoder or a numpy broadcast. Every error path now deletes the
  truncated `.mp4` it would otherwise leave looking like an encoder problem.
- **Sheet captions render honestly.** Ink on an RGB sheet is grey, not the
  red that Pillow makes of an integer fill on a multi-band image; fonts are
  fitted to every caption's rendered width (not the longest character
  count); a caption that cannot fit even at the smallest size is elided with
  a visible ellipsis instead of overflowing into the neighbouring panel.
- **An experiment's own `NotImplementedError`, raised from a frames
  generator mid-recording, surfaces with its traceback** instead of being
  misreported as "declares no movie clips" (exit 2) — the missing-hook case
  is now told apart by identity.
- **Prompting for `--sub`/`--ses` requires a terminal.** With stdin not a TTY
  (nohup, CI, a batch script) the missing flags are refused up front with
  exit 2, where `input()` previously blocked forever or died in a raw
  EOFError after the rig config had already loaded.
- **The one order-dependent test in the suite** (the lazy-import invariant on
  `SubjectKeyboard`) now checks its invariant in a subprocess, so it can no
  longer fail when an earlier test has legitimately loaded psychopy.

### Changed

- **The distribution is now `alhazen-vision`** (`pip install alhazen-vision`).
  The import is unchanged — still `import alhazen`, still the `alhazen`
  command — and only the name pip resolves has moved.

  `alhazen` on PyPI is an unrelated project: a cognitive-modelling framework
  from CMU, currently 1.4.1, which has held the name far longer than this one
  has existed. That was not a latent risk, it was a live bug in three places.
  `pip install alhazen` in the README and getting-started guide installed
  their package. Both experiment packages declared `dependencies =
  ["alhazen"]`, so a clean install fetched it — reproduced in a fresh venv,
  which resolved 1.4.1 and a single-module `site-packages/alhazen.py`. And
  `get_version()` looks the *distribution* up by name, so with theirs
  installed it returned **their** version number, which is then stamped into
  the manifest of every run.

  A developer machine never saw any of it, because the right package is
  already installed editable and pip leaves a satisfied requirement alone.
  Which is exactly why it survived: the only environments that meet it are
  clean ones, and until now nothing built one.

  `version.DISTRIBUTION` now names it in one place, `alhazen new` writes the
  correct dependency into every experiment it scaffolds, and the release
  workflow's post-publish smoke test installs the right package.

  Four cases in `tests/unit/test_distribution_identity.py` pin it: that
  `import alhazen` is provided by this distribution and no other, that the
  reported version is this distribution's own and not `unknown`, that no
  document tells a reader to install the bare name, and that the scaffold
  hands new experiments the right dependency — the one that propagates, since
  every future experiment inherits that line.

### Added

- **The five modes** (`alhazen.modes`, `alhazen run --mode`) — `measure`,
  `demo`, `simulate`, `test` and `run`. Every experiment needs the same five
  ways of being started, and before this each one wrote them again: two of
  alhazen's own had independently grown a stimulus viewer, an autopilot, a
  ruler check and a hand-edited config for short runs. `run`, `test` and
  `simulate` are one code path with different arguments — a rehearsal that
  went through different wiring would rehearse the wrong thing — differing
  only in the trial counts, who supplies the gaze and keypresses, and which
  directory the data lands in. See [docs/modes.md](docs/modes.md).
- **`test` mode** runs the whole experiment with the trial counts turned
  down, so it can be sat through once before a subject does. It finds every
  `SchedulerConfig` by type rather than by field name, because experiments do
  not agree on the name and a reduction that silently did nothing would run
  the full session when a short one was asked for. It prints every number it
  changed, and leaves block structure alone. Data goes to a sibling
  `<data_root>-rehearsal` directory: rehearsals write real files in real
  formats, which is the point, and is exactly why they must not land where an
  analysis looks for subjects.
- **`measure` mode** measures what a rig actually does — refresh rate and
  frame timing, geometry, response-key latency and poll lag, eye-tracker
  accuracy — and writes a timestamped report beside the rig config. It is the
  one mode that needs no task: requiring one would mean a rig could not be
  checked until an experiment was installed on it.
- **`demo` mode** shows the stimulus with no trials and no data, through the
  window a session opens rather than a hand-rolled one — so it inherits the
  framebuffer check, the registered monitor and the measured gamma. Both
  experiment packages had the hand-rolled version, which on a Retina Mac
  meant judging the stimulus at half its designed size.
- **`Task.demo_views`, `Task.demo_controls`, `Task.simulation`** — the hooks
  the new modes ask an experiment for. All optional; a mode that has no answer
  says so plainly rather than improvising something that is not the
  experiment.
- **`alhazen.cli.modes.run_experiment`** — one entry point for an experiment
  package's own `run.py`, which drops to naming its task class and where its
  subject wording comes from. It shares its flags with `alhazen run` through
  the same code.

### Changed

- **The pause screen is a menu.** It was one line naming three keys, written
  when three keys were all a session had; a session now also has a reward
  pump, a curriculum whose stage can be moved and a tracker that can be
  recalibrated, and none of them appeared on it. It is now built at each pause
  from what the session actually has wired — a rig with no pump lists no
  reward key — and the live keys are read out of the real keymap, so a rebound
  key shows its own binding. It is orange on a bordered panel, because a
  stopped session has to be distinguishable from a running one across a room;
  an involuntary pause (so far only a reward failure) is a different colour
  and leads with what went wrong.
- **The pause menu stays up until resume or quit.** Calibrating used to
  calibrate and then resume in one press, so calibrating *and* rewarding took
  two pauses.
- **The dashboard pause path draws the menu too.** It drew nothing before, so
  turning the dashboard on silently removed the only thing the person standing
  at the rig could see.
- **`DisplayBackend.show_menu`** joins the display protocol. A message is the
  session talking to the subject; a menu is the session stopped and waiting
  for the experimenter, and the colour that carries that distinction is
  required rather than defaulted.

### Deprecated

- **`session.pause_menu`** — use `build_pause_menu` with `run_pause_menu`.
  It still works and warns; removed in 1.2. The old seam cannot express the
  colour or the controls that depend on what a session has wired, because a
  `show_message` callable expresses neither.

- **`alhazen monitor`** — register a rig's monitor with PsychoPy. `monitor
  register --rig <yaml>` writes the config's geometry, and any gamma from
  `alhazen calibrate gamma`, into PsychoPy's own monitor database under the
  new `monitor.name` field; `monitor list` shows what PsychoPy knows on this
  machine; `monitor show --rig <yaml>` compares one rig against it and exits
  non-zero when they disagree. Sessions open their window against the
  registered monitor, so a calibration measured in PsychoPy's Monitor Center
  is inherited rather than ignored, and a registration that has drifted from
  the rig config is a loud error instead of a window whose deg/px model
  differs from the one placing the stimuli. `check-rig` grew a `monitor`
  check for the same comparison.
- **`MonitorConfig.name`** (default `"alhazen"`) — the name the panel is
  registered under. A machine driving more than one panel needs one name per
  rig config.

## 1.0.0 - 2026-08-27

The first release, and the point from which those three contracts hold.

### The core

- **Trial engine** — one loop per displayed frame. Visual events are stamped
  by the flip that showed them, on one session clock; dropped frames are
  detected against the measured refresh rate and handled by a configured
  policy (log, warn, mark the trial, or abort the run). Phases touch only the
  trial context, so the whole engine runs against fakes.
- **Experiment-declared vocabulary** — events, outcomes and trial structure
  belong to the experiment, not the framework. The engine interprets only
  `completed`, and derived measures come from the task's own `score` hook.
- **Task framework** — one `Task` subclass per experiment declares its params,
  events, outcomes and reward policy; `build_session(task=...)` reads them
  all. Reward policy is data: an outcome absent from the table earns nothing,
  so a typo pays out on nothing rather than on the wrong trials.
- **Phase library** — `AcquireFixation`, `HoldFixation`, `StimulusResponse`,
  `LandingCheck`, `ResponseWindow`, `AdjustmentLoop`, `FrameSequence`,
  `Blank`, `Feedback`.
- **Schedulers** — constant stimuli, up-down staircases (single and
  interleaved), QUEST+, adjustment, and `BlockPlan` over any of them. Every
  scheduler re-serves a condition whose trial did not complete.
- **Training curricula** — stages that override task parameters, ramps,
  promotion and demotion criteria, and per-subject state that persists
  between sessions.
- **Reproducibility** — one resolved seed spawned into named streams, a
  config snapshot written before trial 1, and a hashed manifest of everything
  the run produced.

### Devices

- **Eye trackers** — EyeLink and VPixx TRACKPixx3 behind one protocol.
  `eyetracker.backend` selects between them and nothing else in a config or a
  task changes: gaze reaches phases as centered px on the session clock from
  either, and an unverifiable position is `None` from either. `mouse_sim` and
  a deterministic `scripted` double round out the set.
- **TRACKPixx3 specifics** — it is always binocular, so `eyetracker.eye` picks
  which eye a sample carries (`left`, `right` or `average`, the last requiring
  both eyes tracked); blinks are recognised from the device's own `±9000`
  report; and calibration walks an `HV5`/`HV9`/`HV13` grid over
  `calibration_area` in the session's own window, since there is no Host PC to
  run it.
- **`EyeTracker.shutdown()` takes the run's recording path**, not specifically
  an EDF. Only the directory and base name are a promise; the suffix belongs
  to the backend, so a ViewPixx run directory holds `<base>_gaze.csv` and
  `<base>_gaze-messages.csv` rather than an `.edf`. The parameter is
  positional-only, so a backend may name it after whatever it records.
- **Reward and sync** — NI-DAQ reward pump and TTL sync, one digital line per
  configured event name, each with a simulated twin. A failed delivery is
  recorded and surfaced rather than discarding a completed trial's data.
- **Photodiode** — a patch that turns white on exactly the flip carrying a
  configured event, which is what makes a visual timestamp auditable rather
  than merely claimed.
- **Backend-specific config fields are checked against the backend** — an
  `eyetracker` block setting `host_ip` on a `viewpixx` rig, or `eye` on an
  `eyelink` one, is a load-time error instead of a value that silently does
  nothing.
- **`alhazen check-rig`** constructs the same backends a session would, so a
  clean check predicts a working session.

### Data and analysis

- **Run directories** — trials, events and frame timings, a config snapshot,
  a session log and a manifest. Overwriting an existing run is refused, and
  anything later written into a run directory rewrites its manifest.
- **Experiment database** — every run mirrored into a per-experiment SQLite
  file carrying frame-level gaze and responses, artifacts, sparse device
  samples, compressed dense ephys streams, and cross-device frame queries.
  Configured by `database:` on the rig. It is a mirror: the run directories
  remain the record.
- **Analysis** — readers for SpikeGLX, Kilosort and EyeLink ASC; TTL clock
  alignment stored as its own artifact; photodiode-measured display latency;
  and `alhazen report`. Analysis reads a session's own configuration rather
  than a hand-typed copy of it.
- **Results bundles** — an output directory plus a manifest recording every
  input with its hash, the parameters, and the version that produced them.

### Interfaces

- **Live dashboard** — an isolated local browser process updates standard and
  task-declared plots between trials, saves a self-contained final view, and
  unlocks controls only after a keyboard pause, so it cannot steal focus
  during a trial. Panel data is computed in Python over the whole session and
  thinned to a bounded number of points, so a snapshot costs the same on trial
  4000 as on trial 40.
- **Scenes** — illusion-studio scene JSON rendered unchanged inside trials,
  with a parsed (never `eval`'d) expression language and a headless renderer.
- **CLI** — `new`, `run`, `validate`, `check-rig`, `calibrate`, `report`.
- **Automated mode** — `run.py --auto` drives a real task through the real
  engine with a scripted participant, so an unattended machine can run a
  visible demonstration.
