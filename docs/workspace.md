# Experiment workspace

`alhazen dashboard` opens a local web app for managing downstream Alhazen
experiments. The launcher is separate from the [live session monitor](live_monitor.md):
it configures and starts processes, while the monitor receives trial data and
keeps its existing keyboard-pause policy.

```bash
alhazen dashboard --project ~/projects/amodal-averaging --project ~/projects/kde-vergence
```

**On Windows, start it as `python -m alhazen dashboard`** (same arguments).
The `alhazen` command is a small `alhazen.exe` launcher in the environment's
`Scripts` folder, and Windows locks a running program's file: reinstalling
alhazen into that environment while a dashboard started as `alhazen dashboard`
is running fails part-way on the lock and can leave alhazen uninstalled there,
while the running dashboard carries on as if nothing happened. Started with
`python -m`, the dashboard holds only `python.exe`, which a reinstall never
touches.

**One server per workspace.** Starting `alhazen dashboard` while another
already serves the same workspace (`--state-dir`) does not start a second one:
it prints which process holds the workspace, opens that dashboard's page in the
browser (unless `--no-browser`, which opens nothing in any case), and exits
with code 1. It names and opens an address only once that address answers as
this workspace's dashboard: when the other one is still starting it waits for
it, up to 30 s, and if no address answers by then it opens nothing and says
so. The record a dashboard that was killed left behind is never used for this;
the one that takes the workspace replaces it at once.

**Stopping it.** Ctrl+C in its terminal stops the server and any active run.
**Shut down**, at the right of the page's top bar, does the same for a server
started where nobody has its terminal (in the background, or by a tool): after
an in-place confirmation the server answers, stops serving and releases the
workspace, and the page says it has shut down. It is refused while a session
is running, so a click never ends one; stop the session on its Run page first.
The workspace's `server.json` names the holder's `pid`, its page `url`, the
`alhazen` version it runs, and `shutdown: true` when it accepts
`POST /api/shutdown` (with the page token), so a tool that started it can stop
it the same way. `link` is `true` when the dashboard can be reached through the
terminal link and `false` when it was started without it (`--no-link`); a
dashboard from before the link writes no `link`. `url` and `link` are written
once the port is bound: for a moment after a start the record has neither. When a library is connected, a closing dashboard (Shut down or
Ctrl+C) tells it so: which machine, which alhazen, and the sessions run since it
started, with how each ended and its outcome counts. That takes at most a few
seconds and never stops the shutdown; the console says whether it was told, and
`<state>/library/reports.log` keeps every report.

## Ask AI

The top bar's **Ask AI** opens a side panel with a support chat about the dashboard, the
open experiment, a rig config or an error in the console. The dashboard relays each
exchange to the platform your library is connected to, with the library's machine token;
the platform answers with the AI provider key saved in your platform account (Account > AI
providers there), which never reaches this machine. Without a connected library, or
without a key saved on the platform, the panel says so instead of a prompt box. Replies
are drawn as text (paragraphs, lists, code blocks), never as HTML. The design is in the alhazen-platform
documentation (Accounts and AI).

## Your library

A dashboard can list the experiments in your library on an Experiment Platform (your copies,
"Add to library" on the platform) and download each one only when you want to run it:

```bash
alhazen library connect "http://127.0.0.1:8123/#token=..."            # the URL `alhazen platform local` printed
alhazen library connect https://lab.example/platform --token alm_...  # a machine token from the platform
alhazen library connect https://lab.example/platform --token-file ~/token
```

A **machine token** connects one rig to your library on a platform (`alhazen platform serve`
for a lab, or `alhazen platform local`): make it on the platform's **Machines** page, where it
is shown once, and revoke it there when the machine should no longer read your library. The
same page lists what your machines reported when their dashboards closed. Everything a dashboard
sends with a token (its rig configs from every state folder, its reports) shows under that
token's machine, whatever this computer is called; to reconnect a machine, use **New token** on
its row there rather than making a new machine. The dashboard sends an opaque id of this computer
with each rig sync (a salted hash of the system's machine id, never the id or the host name), so
the page can say when one token is in use on two computers. Without the command
line, paste the platform's address and the token into **Connect a library** on the dashboard's
Experiments page; the connection is checked by listing your copies before it is saved.

Options: `--copies` (where downloads go, default `~/alhazen-experiments`), `--label` (the
library's name on the page), `--machine` (this machine's name in its reports, default its
host name), `--extras` (optional dependencies installed when an experiment declares them;
default `psychopy`, empty for none), `--state-dir` (the dashboard's state folder, as for
`alhazen dashboard`). `--token` puts the token in your shell's history; `--token-file` or
`$ALHAZEN_LIBRARY_TOKEN` do not. `alhazen library show` and `alhazen library disconnect` say
which library is connected and forget it. When Mana runs an experiment on your machine it
connects Mana's dashboard there to your Mana library by itself.

A connection made while the dashboard is open shows up without a reload: the page keeps
asking while no library is connected, and the dashboard reads the list in the background
the first time it sees a new connection (a failure is shown on the Experiments page, and
*Refresh* tries again).

The sidebar then lists every copy that is not registered here, with *Download*; the
Experiments page shows the whole library and what is on this machine. Downloading fetches the
copy's current revision into `<copies>/<copy id>`, builds its environment with `uv sync
--locked` and registers it. On a machine with VPixx's Software Tools it then installs
pypixxlib into that environment from the archive Software Tools left (pypixxlib is not on
PyPI, so no lock can carry it); a failure there is written to the build log and does not
stop the download. Nothing is downloaded twice: a folder already at that revision is
used as it is, and a folder holding another revision and saved sessions is updated only when
you answer *Update the files, keep the data* (files are written over the old ones, nothing is
deleted). Copies already on this machine with saved sessions are registered when the library
is refreshed, so their data shows on the Data and Sessions pages.

**Where each experiment is.** Once the library has been read, every registered experiment
is marked with its place in it, beside its title in the sidebar (an icon), on its
Experiments-page row and in the **Platform** block of its General page:

| Mark | Means |
| --- | --- |
| **Only on this machine** (laptop) | No copy in your library is this experiment. |
| **In your library** (cloud) | A copy in your account that only you can see: uploaded from here, or downloaded from the library. |
| **Shared** (people) | Its listing is shared with people you chose. |
| **Published** (globe) | Its listing is on the platform's marketplace. |

The mark comes from the list the platform gives, nothing else: a downloaded copy is found by
the marker in its folder (`.alhazen-hub/source.json`), an uploaded one by its key (a hash of
the repository's address and the folder in it, or outside git of the folder's path and the
machine). Without a library, or before it is read, nothing is marked. When the platform
allows it, the mark links to the listing on the platform.

**Upload to my account.** An experiment only on this machine has *Upload* on its row and on
its General page. The upload becomes a copy and a private listing (*Only you*) in your
account on the connected platform; publish it to the marketplace from there. An experiment
added on the platform itself (*Add experiment*, from GitHub or a zip) is put in your library
the same way, so it appears in this list without another click. What is sent:

- in a git repository, **the last commit** of the experiment's folder, read from git, by
  default. When files differ from that commit, General says how many and which, and offers
  *Include uncommitted changes*: then the tracked and new (not ignored) files as they are.
  The row's *Upload* sends the commit at once when nothing differs, and opens General to ask
  otherwise;
- outside git, the folder's files;
- never credentials (`.env`, `.env.*` but not `.env.example`, `*.pem`, `*.key`, SSH keys,
  `secrets.*`, `credentials.json`), session data (`data/`, `data-*/` at the top),
  environments or caches. General lists what was left out.

Uploading the same experiment again (General: *Upload a new version*) adds a revision to the
same copy and a version to the same listing; unchanged files add nothing. A listing you shared
or published on the platform keeps showing the version you published: the upload says
*Uploaded vX; publish to update*, and you publish the new version on the platform's page. No
machine or host name is sent with an upload; the platform names the machine as you named it
on its Machines page. The upload is
bounded by the platform's `max_upload_mb` (64 MB by default) and General says when an
experiment is larger. `alhazen platform serve` and `alhazen platform local` take uploads;
Mana's library does not yet, and the page says *Not available with this library*.

**Run from the platform: the machine agent.** On a platform you run yourself (`alhazen
platform serve` or `alhazen platform local`), the Machines page can open this machine's dashboard,
shut it down, and run any copy in your library here, the way Mana does through Mana Terminal. The
platform cannot reach the machine, so the machine asks it: run the agent once the library is
connected with a machine token,

```bash
alhazen machine agent                        # keeps running; Ctrl+C stops it (the dashboard stays open)
alhazen machine start-at-login               # writes what starts it with your session and prints the command
alhazen machine start-at-login --apply       # ... and runs that command (--remove to undo)
```

and the machine's row on the Machines page says *Agent running*. Its buttons then work there:
*Open dashboard* starts the dashboard of the connection's state folder (`--state-dir`, as for
`alhazen dashboard`) when it is not running and opens it in this machine's browser; *Shut down*
stops it, refused while a session runs; *Run on…* beside each copy in your library (My library,
the copy's page) gets the copy ready here exactly as *Download* on the Experiments page does
(the same folder checks, `uv sync --locked`, registering) and opens its Run page with the rig config
you picked. You start the session at the rig. A folder holding another revision and saved sessions
is never overwritten: the run stops with that reason and the Experiments page opens here, where you
choose *Update the files, keep the data*. The agent does nothing else: each job is one of those
three, checked again here, never a command. It sends the platform its alhazen version, the system's
family, whether the dashboard is open and the job it is working on, never the host name or a path,
and the dashboard's address without its token. At login it is a launchd agent on macOS, a systemd
user unit on Linux and a scheduled task on Windows; its log is `<state>/agent/agent.log` there, and
the dashboards it starts write `<state>/agent/dashboard.log`. The design is in the alhazen-platform
documentation (design, section 8b).

The same connection keeps this machine's **rig configs** in step with the platform (alhazen
3.6 or newer on both sides): the platform's Machines page (My machines in Mana) shows each
config, edits it, adds or deletes one; the machine takes an edit at its next sync after the
checks a launch makes, refuses one that fails them with the reason, and never overwrites a
change the other side has not seen ([Rigs §10](rigs.md#10-in-the-dashboard-this-machines-rig-configs)).

The folders are remembered. Next time, `alhazen dashboard` is enough. Add more
with **+** beside *Experiments* in the sidebar, using the path to a checkout
containing `run.py`. The dialog checks the folder as you type: whether it has
a `run.py`, which interpreter would be used, whether it is already registered,
and, for a folder one level too high, the checkouts inside it.
Nothing is installed by registering a folder. Choose a Python interpreter in
**Project settings** if the experiment needs a particular conda environment or
virtual environment. Otherwise the launcher uses the project's `.venv` when
present, then its own interpreter. The project's `src/` and root are placed
first on the child's `PYTHONPATH`; nothing of the launcher's own installation
is, so the interpreter you choose must have `alhazen-vision` installed (an
experiment's `pyproject.toml` requires it). Registering a folder checks this by
importing alhazen with that interpreter, refuses with the reason when it
cannot, and records the alhazen and Python versions it found, and the
[shared rigs](rigs.md) that alhazen ships.

## Experiments, and an experiment's pages

The page opens on **Experiments**: every registered experiment with its
folder, protocol version (its `pyproject.toml` version), environment (Python,
alhazen, PsychoPy), whether it can run, and its last launch, with a search
box and the archive below. **Register experiment** adds a folder; a folder
already registered is refused by name (to read a registered folder again
after it changed, use **Reload from disk** on its Overview card). The folder
is a field that shows the whole path: type or paste it (the space around a
pasted path and the quotes of File Explorer's "Copy as path" are dropped), or
press **Browse…** beside it, which opens the system's own folder chooser on
the computer the dashboard runs on and fills the same field. In a browser on
another computer, or with no display, Browse… is switched off and says why
(its tooltip and a line under the field); the field is still typed in. Every
other path in the dashboard is the same field with Browse…: the Python
interpreter here and in Project settings (a file chooser) and a local upload
server's folder. Paths the dashboard already knows (the interpreters found,
the folders saved servers use) are suggestions under the field: they open
when the field has the keyboard or is typed in, the arrow keys move through
them and Enter takes one. Register's interpreter left empty reads "Find it in
the folder": the folder's own environment is used, and a path in the field
overrides it. In the same
Settings menu, the
**Servers** page holds the upload servers the Data page uploads to (see
*Upload to an archive*), its **Account** page shows the library's account,
read only (see *Account*), and its
**Rigs** page holds this machine's rig configs, which every experiment's
sessions share ([Rigs §10](rigs.md#10-in-the-dashboard-this-machines-rig-configs)):
add one (from an Alhazen preset or a copy of a machine config), edit (by section
or as YAML), rename, make default, delete, history, and their sync with the
platform (Sync now; a refused platform edit and a conflict are shown with
both versions); until the machine has one, the card that adds the first.
The machine itself is named at the top of the page: the name chosen there
(the pencil beside it; Enter saves, Escape puts it back) or on the
platform's Machines page, else how the library connection names the
computer. A rename on either side reaches the other at the next sync, and
the latest rename wins; pairing again with a new token keeps the machine's
current name. A config renamed on both sides between two syncs follows the
same rule.
The rail on the left (Rams + Signal, 2026-11-20) carries, top to bottom: the
logo with the alhazen this dashboard runs, in mono; the **machine chip**, a
display window with this machine's name and the open experiment; the open
experiment's pages; **Experiments here**, every registered experiment that is
not archived with its version in mono and its lamp (green while it runs), each
a link that opens it on the page last used for it; the **Rig** the open
experiment would run on, as lamps with words (display, eye tracker, reward
line, disk); and **Settings** at the foot (Experiments, Rigs, Servers,
Account, Ask AI, Shut down, the theme). With no experiment open, the pages
are the last-used experiment's, so Session setup is always one click away:

| Page | What it is |
| --- | --- |
| **Session setup** | The launch form, laid out as the signal path and three panels: Rig check, Calibration and Session, with More options folded under them ([Configure and run](#configure-and-run)). **Subject** and **Experimenter** menus of the records on General (a subject that is not registered can still be typed under *Type an unregistered subject instead*). The **Session** number offered is one more than the last session that wrote a session folder: a launch that failed or was refused before it wrote one does not use up a number. |
| **Live session** | The run in progress, or the last one: its live monitor framed large, the last trial's events, the console, and what the monitor reports so far ([Live monitor](#live-monitor)). It opens by itself when a run starts here. |
| **Sessions** | Every session folder in the experiment's data folders — launched from here or from a terminal — with a status ring, a mode filter with counts, Sort by and the totals in a display window; then every launch this workspace made, joined where a launch's console names its folder. A session opens to its records, its log, its files (downloads) and its saved live monitor page; a launch to its console, `launch.json` and `run.json`. The details appear above the lists, and Open jumps the page to them. What a record does not say is "not recorded", not a guess. |
| **Results** | One session, picked from the runs started here: dials from its trials file (correct, median reaction time with its IQR, rewarded, completed of all trials, each only when the file has the column), each figure it saved as a panel with the notes alhazen wrote beside it (`figures/<name>.txt`), Open in Data, the saved live monitor, Download trials, and the run's own images and movies. **Compare with another session** opens [Compare](#compare-two-sessions). |
| **General** | The experiment's notes (description, notes), its registration (folder, interpreter, versions, whether its alhazen records the experimenter), and Project settings / Archive. Its **subjects** and **experimenters**: add, edit, archive, import from the data folders' `participants.tsv`, and read back an edited CSV copy. One line links to **Rigs**, where this machine's rig configs are. |
| **Data** | The Data view ([below](#data)). |

Each screen is an address after the `#` — `#/overview`, `#/settings/experiments`,
`#/settings/rigs`, `#/settings/servers`, `#/settings/account`, and for an
experiment `#/setup?project=<id>` (Session setup; or `live`, `sessions`,
`results`, `general`, `data`) — so Back, Forward, a reload and a link in a
new tab land on the same screen; `#/` alone opens Live session while a
session runs, else Overview. Of the addresses earlier dashboards used, only
`/?view=rigs` is still taken (it opens `#/settings/rigs`); any other old
link opens the dashboard on `#/`.
Leaving a page never stops a run: a run in progress shows in the rail on every
page, with a link to its Live session.
Unsaved edits on General are asked about before the page is left.

Unregistering (Project settings → Unregister…) removes the experiment from
this list only: its folder, data, sessions, launch records and people records
stay, and registering the same folder again brings them back. Archiving keeps
it registered and moves it to the archive.

### Subjects and experimenters

A **subject** belongs to one experiment: its ID (the `sub-<ID>` of its
folders, letters and digits, kept as text so `007` stays `007`) is unique in
that experiment only, and its initials follow the command line's rule. Other
columns (handedness, group, …) are kept in order, a missing value apart from
an empty one. Its **age** (years, 0 to 120, whole or one decimal) and **sex**
(Female, Male, Other or Prefer not to say — an answer, kept apart from *Not
recorded*) are optional fields of their own; the record keeps the date an age
was entered, and the Run page says when that is over a year ago. Both stay
editable after sessions: each launch keeps the values it ran with. An
**experimenter** is shared: one record, assigned to the
experiments they run; two people with one name stay two records. Records are
archived, never deleted. A subject's ID, and initials once recorded, are fixed
after its first launch.

Choosing a subject and an experimenter on the Run page sends their record ids;
the server takes the subject's ID and initials from the record, checks both
records (this experiment's, active, the experimenter assigned), checks the
initials against the data folder's `participants.tsv` before anything is
written, and records a snapshot of both records in `runs/<id>/launch.json`,
which is written once and never changed. The session itself records the
experimenter in `session.json` and `session.log` (`--experimenter`,
`--experimenter-id`; [data](data.md)) when the experiment's alhazen has that
flag; the Run page says beforehand when it does not, and the launch keeps it
in the workspace's records only. The subject's age and sex go the same way:
`--age` and `--sex` to an alhazen that records them in `session.json`
(capability `subject-demographics`), in the launch snapshot only otherwise,
and the Run page shows them under the Subject menu with a nudge when either
is missing. A typed subject can be given them too. Run and test with a
registered subject need an experimenter; a typed subject launches as before.

Where they are kept:

| | |
| --- | --- |
| `people/people.sqlite3` | the records: the system of record, one SQLite file per workspace |
| `people/csv/experimenters.csv` | every experimenter (a copy) |
| `people/csv/<experiment id>/subjects.csv`, `…/experimenters.csv` | the experiment's subjects and assigned experimenters (copies) |
| `people/backups/` | a copy of the database before every import, and before an upgrade of its schema |

A registry an older alhazen wrote (people schema 1, alhazen 2.11) is upgraded
when the workspace opens it: a backup first, then, in one transaction, the age
and sex columns, and each subject's extra columns named age or sex (any case)
moved into them, read as an import reads them (BIDS's `F`/`M`/`O`, `n/a`). A
value the rule refuses stays a column, renamed `… (kept as text)` if its name
is now a field's. IDs, codes, initials, notes, statuses, order and sources are
untouched. An older alhazen then refuses the upgraded file, untouched, as it
refuses any newer one: run the workspace from this alhazen or newer.

The CSV copies are rewritten after every change, each file replaced whole.
If they cannot be written (a full disk, a file open in another program), the
change is still saved, General says the copies are behind and why, and **Write
CSV copies again** retries. In a copy, a value that a spreadsheet would run as
a formula (starting with `=`, `+`, `-`, `@`) starts with one extra `'`, and a
value that is missing rather than empty is named in `missing_fields`; reading
the copy back undoes both. An edited copy comes back only through **Read back
edited CSV…**: a preview, then an apply for exactly that file — a row edited
from an older copy is a conflict, a deleted row deletes nothing, a row
without a `record_id` is new.

`participants.tsv` stays what it was: the data folder's record, written by
sessions in the order subjects first ran (which some experiments
counterbalance by). The workspace only reads it. **Import participants.tsv…**
previews every row of every data folder's file — new, already imported, or a
conflict (the same ID with other initials, never merged) — then imports with
a backup first; importing again changes nothing. Its `age` and `sex` columns
fill the fields (a subject's own values are never replaced, only missing ones
filled), and a session started with an age and sex adds them to the row of a
subject it registers.

## The page

```mermaid
flowchart LR
    subgraph browser["the page (browser)"]
        HTML["workspace.html<br/>ids, layout"]
        JS["workspace.js<br/>form, views, theme"]
        PJS["workspace_parameters.js<br/>schema choices"]
        DJS["workspace_data.js<br/>Data view (WorkspaceData)"]
        MJS["workspace_manage.js<br/>Experiments, General, Sessions"]
        LJS["workspace_live.js<br/>Live session, Results"]
        CSS["workspace.css<br/>light / dark tokens"]
    end
    subgraph server["alhazen dashboard (loopback)"]
        DASH["dashboard.py<br/>routes, token, CSP"]
        WS["workspace.py<br/>registry, describe, launch"]
        MAN["workspace_manage.py<br/>people, history"]
        LIVE["workspace_live.py<br/>live reports, system facts"]
        MACH["machine_rig.py<br/>this machine's rig configs"]
        MSYNC["machine_rig_sync.py<br/>configs synced with the platform"]
        PEO["people.py<br/>people.sqlite3, CSV copies"]
        EXP["config/experiment.py<br/>experiment_title"]
        RIGS["config/rigs.py<br/>list_rigs, resolve_rig"]
    end
    JS -- "/api/state, /api/session-rig, /api/machine-rigs, /api/config, /api/runs" --> DASH
    JS -- "show(project, helpers) / hide()" --> DJS
    JS -- "renderHome / showGeneral / showHistory" --> MJS
    JS -- "renderLive / renderResults" --> LJS
    LJS -- "/api/runs/<id>/live, /api/data/*" --> DASH
    JS -- "/api/system" --> DASH
    DASH --> LIVE
    MJS -- "/api/manage/*" --> DASH
    DASH --> MAN
    MAN --> PEO
    PJS --> JS
    DASH --> WS
    WS --> EXP
    WS --> RIGS
    WS --> MACH
    MACH --> RIGS
```

The sidebar lists the registered experiments by their **title**. An
experiment declares it in its `pyproject.toml`, read as a file (the
workspace never imports experiment code):

```toml
[tool.alhazen]
title = "Amodal averaging"
```

Without one, its short name stands in: the `[project] name` (the *slug*,
`amodal-averaging`), else the folder's name. The title heads the page, the
breadcrumb and the browser tab (`Amodal averaging · Alhazen`); the slug and
the folder follow under the heading in small print. A title that is there but
is not a non-empty string is reported in red under the heading, and the
experiment is shown under its slug meanwhile.

**Two tabs.** What another tab (or the platform) can change is read again
when a tab is come back to, that is when it regains focus or becomes visible:
the experiments, the rig configs, the upload servers, and the open
experiment's subjects, sessions and session rig. A dialog or a page with
something typed and not saved is left as it is, with any file chosen in it;
the lists are read once it is saved or discarded.

The selected experiment opens on the page last used for it (the table above);
a page whose script is missing says so plainly ("Data inspection is not
available", "Live session and Results are not available") rather than staying
blank.

The theme switch in the Settings menu at the foot of the sidebar (three icons: a screen for Auto,
a sun for Light, a moon for Dark; each named on hover and for screen readers)
picks the colours: Auto follows the operating system's light or dark setting,
and the choice is remembered in the browser. The framed live monitor is its own page
and keeps its own colours.

The look is **Rams + Signal** (2026-11-19; the contract is
[design/rams-signal.md](design/rams-signal.md)): one instrument. Matte warm
greys for the body, raised panels (the sidebar rail, the forms, the lists)
with rounded corners, controls as raised pill keys, white fields, and one
orange: filled buttons (Register experiment, Save, Add this config) and the
round Start are orange with a dark label, and there are no black buttons.
Whatever the rig or the system reports sits in a dark display window in
JetBrains Mono: the console, the live monitor, the rig's readout on the Run
page, commands to copy. Inside a display, good lines are green and warnings
orange. A state is a lamp (a 9 px dot) beside its word: green live or
healthy, orange needs attention, red a fault, a ring off or idle. Numbers,
ids, versions, paths and times are set in mono with tabular figures; text and
controls in Albert Sans.

Dark is one flat near-black (#0c0c0e page, #141417 panels, displays darker
still at #050506), with the same orange a shade lighter (#f2782f). Every text
colour keeps a contrast of 4.5:1 on what it is drawn on and a field's border
3:1 (WCAG AA): orange as text is a darker `--accent-ink`, and a field's outline
is a 3:1 grey rather than the panels' hairline, so a white field still reads
as one on a light panel. `workspace.css` lists every colour as a token, light
and dark, and a test checks the contrast of every pair the stylesheets draw.
The Rams + Signal layer itself is `workspace_signal.css`, loaded after every
other stylesheet, and the arrangement of the screens (the rail, Session
setup's panels, Live session, Sessions and Results, as the approved mockup
lays them out) is `workspace_layout.css`, loaded after it.

## Configure and run

**Session setup** (Rams + Signal, 2026-11-20) opens with the run's **signal
path**, read left to right as a signal travels: the experiment (with its
version), the rig config, its eye tracker (or *none*), the subject once one is
chosen, and the mode, each a raised key with its lamp, joined by short wires.
It is built from what the form holds and follows it as it changes; pressing a
key takes you to the control that sets it (the experiment's key opens its
General page). At its end, **Simulate first** switches the form to Simulate
and starts it (the safe first run before a person or an animal sits down;
offered while another mode is chosen), and the round orange **Start**, the
page's one launch control: it submits the form, says what it will do on hover
and to screen readers ("Start Test session"), and reads *Running* while a run
is active.

Under the path, three panels side by side (stacked on a narrow window):

- **Rig check**: the rig config this session runs on (its menu and
  Settings), then one lamp row per part of the rig with its readout in mono:
  the display (rate, size, backend), the eye tracker (and its accuracy limit),
  the reward line and the sync lines, each lit green or red by its latest
  measurement on Rigs and a ring when it was never measured or is simulated;
  the disk under the experiment's folder (orange below 10 GB); the
  experiment's alhazen against the dashboard's; and the upload servers. Once
  Measure rig has timed the display, its result sits in a display window
  under the rows. Until the machine has a rig config, the card that adds one
  stands here.
- **Calibration**: the calibration preset, its preview (the target on the
  rig's grey field, in a display window) and its Settings. The accuracy of a
  calibration is measured during the session, when the tracker is calibrated,
  and kept in the session's record; this panel claims none.
- **Session**: the subject (a registered record, or a typed one folded
  under it), the **mode knob** (the menu shown whole as a list, the dial
  turned to the chosen mode), seed and trials per condition, Task parameters
  (or the training stage, or the measurements), and at its foot how long the
  launch would take, what Start will start ("Simulate · Main ·
  amodal-averaging/vpixx · sub-s01 · ses 1") and why the last launch failed.

**More options**, under the panels, folds every other option of the launch,
none dropped: the session number and the experimenter; headless, mouse as
gaze, windowed display and the live monitor's streams; the movie options and
extra arguments; and the rig as this session runs it, with its event lines
and the settings changed for it. Which of them show follows the mode, as
before.

When a run starts from Session setup, **Live session** comes up for it
([Live monitor](#live-monitor)); its media are on **Results**. The run controls
sit above **Configure a run** and stay at the top as you scroll. They show
the launch estimate and anything that prevents starting, with **Fix** when
there is a setting to change. During a run, **Stop run** is in the same
position. The top bar
holds a page's search where it has one (Experiments, Sessions); Ask AI and
Shut down are in Settings at the foot of the rail.


1. Select an experiment in the rail (Experiments here).
2. Choose a mode and its options (the Mode menu lists the modes and the
   experiment's scripts by name, and opens on the mode of the experiment's
   last launch, else on Simulate). **Rig** offers this machine's rig
   configs and nothing else: a chooser with the default chosen (or the one
   the page was opened for, `#/setup?rig=<name>`); a config that cannot run is
   listed with the reason but cannot be chosen
   ([Rigs §10](rigs.md#10-in-the-dashboard-this-machines-rig-configs)).
   Changing it starts the section again from that config. A button opens
   the config's editor on the Rigs page. Under it, the rig's facts as this session
   will run it — **Screen**, **Size**, **Display**, **Live monitor**, **Reward**
   and **Rig**, which says whether the session changed it (`lab · 1 changed
   for this session`). A development rig — one whose settings say
   `real_data: false` ([Rigs](rigs.md#5-real-data-only-on-a-rig-meant-for-it)) —
   adds **Real data: refused**, and in **Run experiment** the note above the
   launch button says, before anything is sent, that the launch will be
   refused and that `real_data` is set in the config.
   **Event lines** assigns the task's events to the machine's sync lines and
   photodiode: the task's own events first, each with a line and a
   photodiode tick, those every task has folded away, and one line saying how
   many go out on a line; it starts from the last session of the same task on
   this config (else the experiment's own rig of the config's name, else
   none) and says which. On a tracker, the EDF file name and a calibration
   limit sit under it in the **Rig settings** dialog. The **Settings**
   button next to the rig dropdown opens that dialog. It groups saved
   setting under the Monitor, Display, Eye tracker, Reward, Sync, Live monitor
   and Data headings, with a search box; a changed setting is marked and has a
   reset button, and **Reset all** restores the settings the dialog starts
   from. Event lines and tracker settings shown with them apply to the
   current task. To measure the saved config, open **Settings → Rigs** and
   choose **Measure** beside its name. Until the machine
   has a config the section is the card that adds
   the first, and nothing can be launched.
   For a rig with an EyeLink, a TRACKPixx3 or a `mouse_sim` tracker, the
   **Calibration preset** dropdown starts at **Use rig default**. Select a
   preset to preview its size, color and motion and use it for the session's
   calibration and validation. The menu reads the experiment's
   `configs/calibration.yaml` or Alhazen's built-in presets when the file is
   absent. Reopen or reload the Run page to pick up file changes.
   **Settings** edits the selected target. Starting from the rig default
   allows a one-run edit or a new named preset. Saving any preset writes to
   the experiment's catalog, copying in the built-in presets on the first save
   when the experiment has no catalog.
   Run, Test and Training can use a preset when they calibrate the rig's
   tracker. A project whose Alhazen predates presets can use its rig
   setting. For the YAML format, see [The calibration target](eye-tracker.md#the-calibration-target).

3. **Task parameters**, below the rig, starts with one menu that chooses the
   parameter file **and the task it runs**; there is no separate Task menu, so
   the two can never be paired wrongly (the owner's request, 2026-10-06).
   Its entries are sorted by name (case ignored, numbers in number order), and
   under the menu a line says which task the chosen entry runs and with which
   file. An experiment names its entries in `run.py`, beside `TASKS`, as a
   module-level dict literal:

   ```python
   PARAMETERS = {
       "Main": ("amodal-averaging", HERE / "configs" / "task.yaml"),
       "Main (less trials)": ("amodal-averaging", HERE / "configs" / "task-light.yaml"),
       "Neon": ("neon-averaging", HERE / "configs" / "task-neon.yaml"),
   }
   ```

   Each value is `(task, file)`, the task one of `TASKS` and the file in
   either of `TASKS`' path forms, or `None` for the task's own defaults; a
   `run.py` with one task (`task_class=`) writes the path alone. The labels are
   display names only: a run keeps its task's name (its folder, `--task`,
   `session.json`), and the run record and history add the label
   (`parameter_set`; "Simulate · Main (less trials)"). Without `PARAMETERS`
   the menu is derived and nothing is guessed: each task on its own file
   (by the task's name), every other file once per task as `<task> · <file>`,
   and, without a task table, every file in `configs/` whose name starts with
   `task` or `params` by its short name (`configs/task-pilot.yaml` is `pilot`,
   `configs/presets/task-x.yaml` is `presets/x`; two that would read the same
   show their paths). A `PARAMETERS` that cannot be read is said under the
   menu, and the derived entries are offered meanwhile. The menu opens on the
   default task's own file. An entry with no file (a task whose table entry
   names none, or one the project lacks) runs on the defaults in its code and
   launches without `--params`. A launch with a file sends that file's
   (edited) values, so its run folder has its `params.yaml`. The session
   loads that copy, and is also told the file as chosen, with
   `--params-source configs/task-light.yaml (Task parameters "Main (less
   trials)")`, or `configs/task-light.yaml as edited on the Run page (...)`
   when the values sent differ from the file's; an entry with no file is
   named by its label. A task that names its params file in a message reads
   it with `alhazen.task.params_source(args)` ([modes](modes.md#parameters-derived-from-the-invocation)),
   so a refusal names the file the operator picked, not
   `runs/<id>/params.yaml`. The flag goes only to a project whose alhazen
   takes it (the `params-source` capability its probe reports); an older one
   gets the launch it always got. An experiment
   with no parameter file shows **Task defaults**: its task runs on the defaults
   written in its code (run.py's `default_params=` or the task's own), and
   launches without `--params`. When the task's parameter choices cannot be
   read (its code fails to import, or run.py builds `task_class` in a way the
   workspace cannot follow), a one-line reason is shown — the error's last
   line — with the full error folded under **Full error**.
4. Open **Settings** beside a dropdown to edit its selected config. Use
   **Use for this run** to apply a draft to the next matching launch,
   **Update config** to overwrite the selected config, or **Save as new**
   to name a copy and select it. **Cancel** discards the dialog's edits.
   Task copies live in `configs/task-presets/` and stay paired with their
   task, including when the experiment declares `PARAMETERS`. Rig copies
   are machine configs with their own measurements. Updating settings from
   fields rewrites the YAML.

   A rig draft kept with **Use for this run** is a draft of the config as it
   was then. When the config changed since (here, in another tab, or by an
   edit on the platform that synced meanwhile), **Update config** from that
   draft is refused with *This config changed since your draft* and two keys:
   **Reload** drops the draft and opens the config as it is now; **Keep my
   draft** saves the draft over the changed config. The change is never taken
   back without that choice.

   The task dialog uses dropdowns for schema choices, checkboxes for booleans,
   and the matching text and number inputs for list items and nested fields.
   Settings opens **Task defaults** with the values from the task's default
   file when it declares one.
   Keyboard bindings offer common keys. **Text (YAML or JSON)** also accepts
   structural changes. Search filters nested fields. When a task class is
   defined inside the launcher function, the Workspace checks the YAML
   mapping and the experiment validates the edited values at launch.
   Standalone scripts without a parameter-file option hide the task
   parameters; those jobs receive no hidden task parameters.

   The fields are grouped under four headings, in this order, each with the
   number of its rows: **Stimulus** (what is drawn: sizes, positions,
   colours, the levels a session runs), **Timing** (how long each part of a
   trial lasts), **Session** (trials, blocks, repeats, their order, who the
   session is for, what pays) and **Other** (anything else: gaze windows,
   response keys, a simulated subject's model). A heading with no rows is
   left out, and the search hides a heading whose rows it hides; nothing is
   ever dropped. Rows keep the file's order under their heading.

   A params model says where a field goes with `alhazen.section`, in the
   field's JSON schema (`x-alhazen-section`):

   ```python
   from pydantic import ConfigDict, Field
   from alhazen import Model, section

   class MyParams(Model):
       hemifields: tuple[str, ...] = Field(("left", "right"),
                                           json_schema_extra=section("stimulus"))

   class Lapse(Model):           # a nested model: all its fields at once
       model_config = ConfigDict(json_schema_extra=section("other"))
   ```

   The names are `stimulus`, `timing`, `session` and `other`; any other
   name fails when the module is imported. alhazen's own models declare
   theirs: every `Duration` is Timing, `paradigm` (`SchedulerConfig`), the
   `reward` policy and `subject_kind` are Session. For each row the page
   takes the field's own declaration, else the nearest enclosing field's or
   model's, else infers one from the field's top-level name (so a group
   such as `paradigm` or `simulation` stays together), first rule first:

   | The top-level field | Goes under |
   |---|---|
   | a `Duration` (`{ms}` or `{frames}`), or a name ending `_ms`, `_frames`, or `_s` that is not a rate | Timing |
   | a session word: `paradigm`, `block(s)`, `trial(s)`, `repeat(s)`, `break(s)`, `session`, `failures`, `order`, `shuffle`, `seed`, `reward`, `subject`, `stages`, or `n_per_…` | Session |
   | a response criterion: `window`, `tolerance`, `threshold`, `clearance`, `key(s)`, `error`, `settle` | Other |
   | a timing word: `timeout`, `duration`, `jitter`, `iti`, `hold`, `dwell`, `delay`, `interval`, `soa`, `latency`, `lifetime`, `period`, `gap` | Timing |
   | a spatial unit last (`_dva`, `_deg`, `_cpd`, `_px`, `_cm`), a rate (`_dva_s`, `_rev_s`, `_deg_s`), or a stimulus word (`color`, `contrast`, `luminance`, `palette`, `background`, `ink`, `size`, `radius`, `diam`, `eccentricity`, `speed`, `coherence`, `dot(s)`, `stimulus`, `stimuli`, `gabor`, `orientation`, `pedestal`, `aperture`, `opacity`) | Stimulus |
   | anything else | Other |

   So an experiment on an older alhazen, whose schema declares nothing,
   still shows every field, each where its name puts it; a declaration is
   how an experiment overrides an inference it disagrees with.
5. Above the launch button, the estimate says how long the launch would
   take, and beside it how many conditions run and how many trials of each,
   then the total: "72 conditions × 8 trials = 576 trials · 8 blocks", or
   "24 conditions, 8–16 trials each = 288 trials" when the counts differ.
   The counts are those of the task's own schedule drained to its end, the
   same that gives the total; **How this is worked out** lists the groups
   and each condition's levels and count. An adaptive plan gives its range
   and who decides ("16–80 trials · 4 conditions, trials decided by the
   staircase", with each staircase's bounds in the disclosure), or "trials
   decided by the stopping rule" for a task that chooses its stimuli as it
   runs. What the number leaves out (calibration, rests until SPACE,
   re-served trials, adaptive bounds) is listed under it as before. A
   project on an alhazen older than these counts shows the total alone.
6. Add any extra `run.py` arguments (below), and start the run. Run and test require a subject ID and the subject's **Initials**
   (1 to 5 letters, sent uppercase as `--initials`); simulate can use its own
   default subject and needs no initials. Initials that break the rule are
   refused on the page in the command line's words ("initials must be 1 to 5
   letters, such as HD"), and again by the launcher, before a run is made.
   They are recorded with the session — never in a file name — and checked
   against the subject's recorded initials: a subject id already recorded with
   other initials is refused ([data on disk](data.md) §2). The history and the
   run summary show who each session was for, `sub-01 · HD`. A project whose
   interpreter runs an alhazen older than 2.0 does not know `--initials`: its
   run and test launches stop at once with that usage error in the console,
   and the fix is to move the project to alhazen 2.0. Only simulate accepts
   headless, and only test accepts mouse gaze. A Training launch with
   **Rehearse this stage** ticked is a simulation too, so it shows the
   Headless box: untick it to watch the stage in a window.
7. Follow the console or view generated media. Images can be enlarged or saved.
   Movies appear once recording finishes, with native playback and seeking.
   When the experiment's last launch failed — a session that refused its
   parameters, or stopped early — the reason is shown above **Start run**,
   with **Open the console** for the full output. The launcher reads it from
   the run's console (`alhazen.cli.launch_failure`); the line printed last
   wins:

   | The console has | Shown as |
   |---|---|
   | a refusal, `INVALID: …` or `CANNOT <WORDS>: …` | **Run refused**, the text after the prefix and the lines that continue it, up to a blank line |
   | a usage error, `<prog>: error: …` (an unknown or malformed flag) | **Run refused**, the message after `error:` |
   | an uncaught exception | **Run stopped with an error**, the last traceback's exception line (`ConfigError: …`, the module path dropped) and its continuation; the frames stay in the Console |
   | neither | **Run failed**, its last three non-empty lines, or the exit code when it printed nothing |

   A run the workspace could not start at all shows the operating system's
   error. The reason is capped at 12 lines; the Console keeps everything. It
   is shown only while that run is the experiment's newest, so a failure
   chosen from the history never reads as the verdict on the next Start.

### The random seed

**Random seed** starts empty, with the placeholder *new each run*. An empty
field sends no `--seed`, so a simulate, test or run session draws a fresh
seed, as `run.py` does when it is typed without one, and records it in
`session.log` and `config_snapshot.yaml`. Every session then gets its own
trial order, jitters and, where a task draws it, block order. A typed seed
is sent as `--seed`, which is how a session is repeated. Demo and movie use
seed 0 when the field is empty, as on the command line, and the field says
so. Measure and the experiment's own scripts take no seed, so the field is
hidden for them.

The history and the run summary show the seed each session ran with:
`seed 2718281828`, or `seed new` until the session has said which one it
drew. A session prints the seed before trial one:

```
seed: 2718281828 (drawn for this run; --seed 2718281828 repeats it)
```

The launcher reads that line from the run's console while the run is active,
and keeps it in `run.json` (`seed`) once the run ends. A run started with a
typed seed records that seed at launch. A run recorded before 2.3.0 shows the
seed its command passed, which was 0 unless one was typed; that is how the
sessions that all ran with seed 0 can be found. A project whose alhazen
predates the line never says, and its sessions stay `seed new`; the seed is
still in each run's `session.log`.

```mermaid
flowchart LR
  field["seed field<br/>(workspace.js readSeed)"] -->|"null or a number"| launch["workspace.py<br/>Launch.seed"]
  launch -->|"--seed only when typed"| child["run.py → cli/main.py<br/>build draws a seed if none"]
  child -->|"seed: N (…)"| console["console.log"]
  child --> record["session.log<br/>config_snapshot.yaml"]
  console -->|"console_seed"| runjson["run.json seed<br/>(kept when the run ends)"]
  runjson --> history["history · run summary<br/>seed N / seed new"]
```

### PsychoPy: said before the launch, not after it

Registering a project (Add, or **Project settings → Save**) asks its
interpreter which alhazen, which Python and which PsychoPy it has. PsychoPy is
looked up, never imported (importing it takes seconds and starts its window
and audio libraries): `importlib.util.find_spec("psychopy")`, then the
installed version from its metadata. The project record keeps it as
`psychopy_version`: a version, `null` when the interpreter cannot import
PsychoPy, or absent for a project registered before the dashboard asked —
which means *unknown*, not *missing*.

PsychoPy is a core dependency of alhazen since 3.8.15, so an interpreter
without it was built for an older alhazen or runs a Python PsychoPy does not
install on (3.13 and later; 3.12 and later on Windows). When the chosen launch
will open a PsychoPy window and the record says the interpreter has none, the
launch footer shows a warning naming the interpreter, its alhazen and the fix:
update that environment (`uv sync --locked` in a project that pins alhazen
3.8.15 or later, or `pip install --upgrade "alhazen-vision"`), or choose
another interpreter in Project settings. The dashboard asks every project
recorded without PsychoPy again each time it starts
(`Workspace.recheck_psychopy`), so an environment updated since registration
loses the warning without a re-registration. For an old record it
says the answer is unknown and asks for a re-registration. It warns and never
blocks, because which launches need PsychoPy is inferred from the modes:

| Launch | Opens a PsychoPy window |
|---|---|
| demo, measure | always, whatever the rig's display backend |
| test, run | when the rig's `display.backend` is `psychopy` (the default) |
| simulate | the same, unless **Headless** is ticked |
| movie, the experiment's own scripts | not known to; no warning |

```mermaid
flowchart LR
  save["Project settings → Save<br/>(and dashboard start, if none)"] --> probe["INTERPRETER_PROBE<br/>(project's Python)"]
  probe -->|"psychopy_version"| record["project record<br/>(projects.json)"]
  record --> page["workspace.js<br/>psychopyWarning()"]
  rig["/api/session-rig<br/>display.backend"] --> page
  form["mode, Headless"] --> page
  page -->|"warning"| footer["launch footer"]
  launch["the launch itself"] -->|"no PsychoPy"| error["CANNOT DEMO/RUN/MEASURE:<br/>interpreter + update command"]
```

A launch that goes ahead anyway without PsychoPy stops at once with one
message, whichever mode it is (`CANNOT DEMO:`, `CANNOT RUN:`,
`CANNOT MEASURE:`, `CANNOT CALIBRATE:`), naming the interpreter and the
command that updates alhazen (and so PsychoPy) in it — the same words the
footer uses — or, on a Python PsychoPy does not install on, saying so.

The six modes are **simulate**, **demo**, **movie**, **test**, **run** and
**measure**. Demo, test, run and measure still use a physical display and its
usual keyboard controls; the browser is not a replacement renderer. In demo,
use the viewer's screenshot control to send images to the run's gallery.
Movies use the task's `movie_clips` implementation and require the movie extra
in the selected interpreter. A mode a task has not implemented fails visibly
in its console, exactly as it would from `run.py`.

**Several tasks in one experiment.** A `run.py` that declares its tasks as a
table and hands it to alhazen —

```python
TASKS = {
    "mib-search": (MIBSearchTask, HERE / "configs" / "task-search-rdk.yaml"),
    "mt-tuning": (MTTuningTask, HERE / "configs" / "task-tuning.yaml"),
}
run_experiment(tasks=TASKS, default_rig=..., argv=sys.argv[1:])
```

— gets a **Task** menu. The page lists the table's names with the first
selected (or, for a project pinned to alhazen 2.x, the one its run.py's
`default_task=` names: that argument was deprecated in 2.5 and removed in
3.0), reads the chosen task's
parameter choices, preselects that task's parameter file in the Task
parameters menu when the table names one, sends `--task <name>` right after
the mode on every launch, and shows the task beside the mode in the history.
Every session names its task, so no launch leaves `--task` out for run.py to
fill in: since alhazen 3.0 a command without it is refused. The
launcher reads the table from `run.py` itself (the way it finds rigs and
scripts), so it must be a module-level dict literal with string keys and, for
the preset, each entry's second element written as `HERE / "configs" / "x.yaml"`
(with `HERE` bound from `__file__`) or as a string path; a `tasks=` written
any other way is reported under the menu, with the shape expected, and a
launch of that project is refused with the same words. A `run.py` that
declares one task (`task_class=`) has no menu, and its launches are named all
the same: when the project's alhazen is 2.5 or later, the launcher sends
`--task` with the task's own name, which the task's parameter schema reports
(an older alhazen's `run.py` takes no `--task` for one task, so it is sent
none). A `--task` typed in the extra arguments names it instead, for an
experiment that reads its own. A launch whose task name cannot be read — the
schema fails to load, or `run.py` builds `task_class` where the file alone
cannot follow it — is refused, saying to type `--task <name>` in the extra
arguments. A project registered under an older alhazen keeps that version in
its record until **Project settings** is saved again.

**Extra run.py arguments** go to the experiment's entry point after the
launcher's own flags, in every mode. The field is split like a shell command
line: quote an argument that contains spaces, and write paths with forward
slashes, since a backslash escapes the character after it. It is how a runner
flag the form has no control for is given: `--curriculum configs/shaping.yaml`
or `--run 3` — and, for an experiment that reads its
own `--task` from the command line instead of declaring a table, how its task
is named. An extra argument naming a flag the launcher sets from the form is
refused, naming the flag, before anything is written, so a run's recorded
settings cannot be contradicted from the text field. Those flags are `--mode`,
`--rig`, `--params`, `--seed`, `--no-live-monitor-browser`, `--sub`, `--ses`,
`--initials`, `--trials-per-condition`, `--headless`, `--mouse`, `--windowed`, `--out`,
`--scale`, `--sheet`, `--columns`, `--clip` and `--screenshots`, in either the
`--seed 5` or the `--seed=5` spelling, and `--task` for a project with a task
table (its Task parameters entry names the task); every other flag passes
through.

**Preview images** draws every stimulus an experiment declares, for an
experiment whose pyproject.toml names the function that draws them
(`[tool.alhazen] stimuli`; [How to](how-to.md#preview-an-experiments-stimuli)).
It runs `alhazen preview --project <experiment> --rig <rig> --out <run>/media`
in the project's interpreter: one PNG per stimulus and an index, at the
chosen rig's pixel scale. It takes no task and no parameter file, because
neither changes what an experiment shows, so the form hides the Task
parameters for it. Its reserved flags are `--out`, `--rig` and
`--project`. It replaces the button the experiment's own `preview.py` would
get. A declaration that cannot be used keeps the button, and launching it
says why. The project's own alhazen must have the command; an older one
stops the run with `invalid choice: 'preview'` in its console.

For an experiment that declares no stimuli, the launcher discovers a
standalone `src/<package>/preview.py` module when it declares a literal
`--out` argparse option and a `__main__` entry point. **Preview images** then
runs the experiment's own PNG generator.
The launcher passes `--rig` and `--params` or `--task-config` when the script
supports them; those and `--out` are the flags reserved for a script, and
anything else it declares goes in the same extra-arguments field, whose help
lists the flags the script offers. A script that is only an internal viewer
helper (such as KDE's preview module) is not presented as a runnable image
generator; use demo or movie instead.

A `movie.py` is not looked for. Movies have one entry in the Mode menu,
**Record movies**, which records the task's `movie_clips`; the workspace used
to list an experiment's own `movie.py` beside it as **Movie script**, and the
two wrote the same clips by different routes.

Parameter choices are read from the class passed to `run_experiment(task_class=...)`
— or, with a task table, from the task of the chosen Task parameters entry —
in a separate process using the project's selected Python interpreter. This
imports the task but does not execute the `run.py` main block or start a session.

Each launch writes an immutable parameter file when parameters were supplied,
a copy of the rig, the actual argument list and working directory, console
output, and its own media folder. Source configuration files are never edited.
The experiment's parameter model still validates values before a session
starts, so unsupported values produce the same errors as the CLI. An
Each session runs on one of this machine's rig configs: its own copy,
`rig-<name>.yaml` in the run folder (with the config's gamma and reward
calibration beside it), passed as `--rig <that file>` and copied as
`rig.yaml` for the Sessions page; Measure rig runs the config's file itself. Relative paths in it (a relative
`data_root`) keep their meaning, because the session's working directory is
the experiment's folder. `run.json` records `rig: "machine"`, the config's
name (`rig_name`) and id (`rig_config`), `rig_source: "machine"`, what the session changed
(`rig_changes`, each `{path, machine, session}`), the settings each
experiment adds as it ran them (`rig_carried`, which the next session of the
same task on this config starts from), where its event lines came from
(`rig_events_source`) and the machine's file and hash (`machine_rig`); an
alhazen that takes `--rig-origin` records the same in `session.json`'s
`rig.origin` ([Rigs §10](rigs.md#10-in-the-dashboard-this-machines-rig-configs)). A
launch request that names a rig (an experiment's file, or `alhazen/<name>`)
still runs it as before: a shared rig by name, an experiment's at its own
path, with `rig.yaml` the merged rig and `rig-source.yaml` the file as
written, and `run.json`'s `rig_source` `experiment` or `alhazen`. It also
records the session's `seed` ([above](#the-random-seed)).
Session data retains the experiment's normal real/rehearsal paths.

Only one job runs at a time in a workspace. **Stop run** interrupts the run:
SIGINT to its process group on POSIX, a console break (`CTRL_BREAK_EVENT`) on
Windows, which `alhazen run` and every `run.py` built on `run_experiment` turn
into the same `KeyboardInterrupt` as Ctrl+C. The session then tears down as
usual — trials file, manifest, tracker recording — and has thirty seconds to
finish, because an EyeLink EDF transfer plus manifest hashing can take that
long. A run still alive after that is killed: its status becomes **killed**
rather than **cancelled**, its `run.json` records `"stopped": "forced"`, and its
console log ends with a line saying the data may be incomplete. A standalone
preview script does not go through `run_experiment`, so a break ends
it at once. Closing the browser does not stop a run; Ctrl+C in the launcher
terminal does. Runs and their output survive restart. A job left marked
running after an unexpected server exit is shown as **interrupted**, not
successful; inspect the OS for surviving processes before restarting hardware
after a crash. On Windows the break is delivered at the run's next Python
statement (a blocking wait delays it), and a forced termination ends the direct
child only; descendants may need to be stopped separately.

If Workspace cannot save the final run record (for example, because the disk
is full), it shows the error in the current run's details and logs it in the
launcher terminal. The finished run does not block a new launch, but its saved
record may still show **interrupted** after Workspace restarts.

## Live monitor

The [live session monitor](live_monitor.md) is a separate loopback server that the
session process starts when the rig has `live_monitor.enabled: true`; the runner
prints its address on the console before trial one (`live monitor: http://127.0.0.1:…`)
and the launcher relays it. **Live session** frames that page large while the
run is active, so the session's trials, eye-tracker panels and pause menu are
watched from the workspace without a second browser tab. **Open in new tab**
in Live session's bar opens the same page on its own. On Session setup, which
shows only the run's status and Console while a run goes, **Open the Live
monitor in a new tab** opens the workspace's Live monitor page for the run
in another tab, so the form and the monitor can be side by side. The monitor keeps its own token and its
pause-only controls; the workspace adds nothing to them, and the launcher
passes `--no-live-monitor-browser` so the session does not open a browser of its
own as well.

For a run started from the workspace, Live session comes up as soon as it
starts; a run picked from the history leaves the page as it is. Before the URL
appears, the frame's place says that it is waiting for the session to open its
monitor — or, when the selected rig has
`live_monitor.enabled: false` (the default for a rig without the block), that the
setting must be turned on in the rig (this machine's rig, or the Rig
section's settings for one session). The Rig section's summary shows the same
fact as **live monitor: on/off**, for the rig as the session will run it.

The monitor's server closes with the session. Once the run has finished, the
frame is emptied and replaced by a note: the monitor's final state was saved in
the run's data directory as `figures/live_monitor.html` (and
`figures/live_monitor_state.json`), which opens on its own with no server. A
run recorded by a project on an alhazen before 2.0 has them under their old
names, `figures/dashboard.html` and `figures/dashboard_state.json`, and the
note names both. A browser error page for a server that no longer exists is
never left in the frame.

Around the frame, Live session draws what the monitor reports, and nothing
else. Its bar names the run from the run's own record (experiment, rig,
subject and session, mode), its state and running time in a display window,
and Stop while it runs. Under the frame, the newest trial's events in order
with their times from its start; under them, the console. On the right: the
trial count and the outcomes as the monitor counts them (its Outcomes panel)
in a display window; a dial for the share counted correct and one for the
median reaction time, each only when the session reports it; the trials per
condition and the experiment's own grouped means (its first grouped-mean
panel, such as a bias by condition, with its intervals; an interval from one
or two trials may run past the axis and is cut at its edge); and the rig's
lamps. The dashboard reads these from the monitor's own `GET /api/state`
(`GET /api/runs/<id>/live`, `alhazen.cli.workspace_live`), on the loopback
only, and keeps the last answer beside the run as `runs/<id>/live.json`, so
after the session the page still shows its last counts, marked as such. A
session that reports no trials (a preview, a movie), or a rig with the live
monitor off, has nothing there, and the page says so instead of drawing
zeros.

With no run in progress and none picked, Live session opens on the last
session and keeps its plots, under **Ready** and "no trial yet". The readouts
beside them (the trial count, the outcomes, the dials) belong to a live run
only: with no run they show "–" and are not filled from the session whose
plots are shown. That session's own numbers are on **Results**.

Embedding needs the monitor to allow being framed, so its responses carry
`frame-ancestors 'self' http://127.0.0.1:* http://localhost:*` in their
Content-Security-Policy: local pages may frame it, nothing else may. The frame
is sandboxed (`allow-scripts allow-same-origin allow-downloads allow-modals`):
the monitor page runs its own script against its own server, can save a figure
and show a dialog, and cannot navigate the workspace or open windows from it.
Running `python run.py` from a terminal is unchanged: the monitor then opens in
its own browser tab as before.

### This dashboard from a paired page: the terminal link

A terminal program that pairs this computer with a remote page (Mana Terminal 2.5 or
newer) lets a program here join its window over the loopback. The terminal link is that
program for the dashboard: from Mana, **Open dashboard** then shows this dashboard and
uses it (start a session, its controls, the settings), and **Watch live** shows a running
session's live monitor. Sessions still run on this computer: only the page's requests
travel, and no frame waits for the network.

**The dashboard runs it.** `alhazen dashboard` starts the link for its own state folder,
on a background thread of the dashboard's process; it ends when the dashboard stops. It
is never part of a session's process and starts no process of its own. There is nothing
to do:

- it joins the newest live terminal window on this computer that offers the app channel
  (the windows are the run files in `~/.mana-terminal/run/`, each naming its port and
  token; a file is read and closed, never held);
- with no such window (none open, or only older terminals) it waits: one line on the
  dashboard's console, then a look every 3 seconds, no message on the page and no
  question;
- when its window closes it joins another, or waits for a new one;
- a window that refuses the link, or that another alhazen link took (a second dashboard
  on this computer), is left alone until it is started again.

`GET /api/state` says where it stands in `terminal_link`:
`{"enabled": true, "attached": true, "window": "s_1a2b", "view_only": false}` (`window` is
`null` while it waits; `enabled` is `false` when it is switched off).

To switch it off, start the dashboard with `--no-link`, or set
`ALHAZEN_DASHBOARD_LINK=0` (also `off`, `no`, `false`) in its environment.

**As a command.** `alhazen machine link` is the same link on its own, for a dashboard
started with `--no-link`, or to name the window:

```bash
alhazen machine link                 # joins the newest terminal window; Ctrl+C stops it
alhazen machine link --sid s_1a2b    # ... or the window named
```

Start it after the dashboard (`--state-dir` as for `alhazen dashboard`) and the terminal
window; it says plainly when either is not running, and joins again by itself when the
window or the dashboard restarts. There is one link for a state folder: when the
dashboard runs the link itself the command says so and exits with code 0 without joining
anything, and a running command stops when such a dashboard takes the folder over.

Like the machine agent it works only through the
dashboard: it asks the dashboard's loopback API what the dashboard's own page asks (the
runs, a run's monitor page and the monitor's channels through
`/api/runs/<id>/monitor/api/...`), and offers the window:

- calls: `runs()` (the active and recent runs: id, experiment, task, mode, started,
  state, whether a monitor answers), `snapshot(run_id)` (the monitor's current state and
  stream switches), `assets(run_id)` and `asset(run_id, name)` (the parts of the monitor
  page this dashboard shows for the run: `index.html`, `live_monitor.css`,
  `live_monitor.js`, `fonts.css`, each with its sha256, so the remote view runs the
  monitor code of this machine; a part over 700 000 bytes is listed as `too_large` and
  not sent);
- `dashboard_assets()` and `dashboard_asset(name)`: the same for the dashboard's own page,
  with `view_only` (below);
- `dashboard(method, path, query, headers, json or body)`: one GET or POST to the
  dashboard, with its page token added here. The answer is its status, headers and body
  (base64 when it is not text). One too long for a line of 1 MiB is fetched in chunks, up
  to 64 MiB; a request may be 1 MiB. Each call is answered on its own thread, so a held
  long poll holds up nothing;
- topics, one per channel: `gaze`, `trial`, `trial_state`, `commands`, `state`,
  `streams`, `camera`. Each publication is `{run_id, seq, body}`: the JSON the channel answered and
  the number the page would send back; `{run_id, ended: true}` when the run ends. A
  channel is asked only while someone is subscribed to its topic, with the waits the
  page uses. `camera` is the eye camera's newest frame as a PNG in base64, at most 10 a
  second; a frame of more than 400 000 bytes of pixels is sent at every 2nd (3rd, ...)
  pixel, and frames that come while one is being sent are dropped.

**What a page from Mana can do.** The terminal window reaches only its owner's own
machines, so a request through it comes from this machine's owner and may do what the
dashboard's own page may, with the experiments of the library. Seven things differ for
every request the link passes on (it marks them `X-Alhazen-Remote: mana`):

- No chooser or browser window opens on this computer: **Browse…** is off with the reason,
  and a path is typed or pasted. A session started from Mana does show its stimulus window
  here, as any session does.
- Only the experiments in the connected library are shown: the copies downloaded from it,
  and the experiments uploaded to it from this computer. One registered from a folder here
  and not in the library is in no list (nor are its finished runs, in the dashboard's state or
  the link's `runs` call), and a request that names it, or one of them, is refused (403) with
  the reason. The dashboard decides this for every request; the page only shows it. With no
  library connected, or while its list cannot be read, no experiment is shown and one line
  says why.
- A session of an experiment that is not in the library can be watched while it runs, not
  controlled. **Watch live** shows its monitor (gaze, trials, camera) and says *View only:
  not in your library*. Every request that would act on it is refused (403) with the reason:
  the monitor's commands, pause and stop, `/api/stop`, `/api/measure/answer` and any POST
  under `/api/runs/<id>/`. The dashboard's own state gives a remote page only the run's id,
  experiment name, task, mode, times and status, marked `watch_only`; its console, its files
  and its experiment stay out. Use this computer to control it.
- The library connection is changed only on this computer: `/api/library/connect` and
  `/api/library/disconnect` are refused with "Change the library connection at the machine."
- No experiment is added from there. In place of every *Register an experiment* the page
  says "Add experiments from your library on the platform.", with a button that opens **My
  library** there; the requests that would add one (`/api/projects`,
  `/api/manage/register`, and `/api/library/download` of a copy that is not set up here)
  are refused with the same words. A copy that is here can still be updated. Once a copy
  is put on this computer from the platform, the page shows it.
- Every change asked for is one line on the dashboard's console (`From Mana: ...`) and in
  `remote_writes.jsonl` in the state folder: when, which request, and whether it was done.
  Settings' values are not written there.
- The dashboard's token and the monitors' tokens are taken out of what is sent.

What the dashboard shows (paths, names, records) is sent to the paired page when it asks.

**View only.** To let Mana show this machine and change nothing, do one of these on the
machine; none can be changed from Mana:

- start the dashboard with `--link-view-only` (`alhazen machine link` takes it too);
- set `ALHAZEN_DASHBOARD_LINK=view-only` in its environment;
- write `{"view_only": true}` in `link.json` in the dashboard's state folder. It is read
  for every request, so it holds without a restart, however the dashboard is started. A
  `link.json` that cannot be read makes the machine view only.

Without the link, the dashboard and sessions work exactly as before.

### Compare two sessions

**Compare with another session** on Results sets session B against session A
(`#/results/<A>/compare/<B>`): two selectors, *Swap*, and one saved panel at a
time drawn as two plots on one value scale. A condition is linked across
both, by pointer, tap or the selector's arrow keys, and the page prints A's
value, B's value and B minus A with its sign and unit.

The values are the ones each session's live monitor saved in its page
(`figures/live_monitor.html`), read by `GET /api/data/compare`
(`cli/workspace_compare.py`); nothing is recomputed, pooled or written.
Panels are paired by what they measure (kind, value, grouping, filter,
aggregate) and their unit, and conditions by their own keys, never by
position. Compared: grouped means and rates, single-number panels, outcome
and response shares. Not compared, and listed as such: panels drawn over one
session's own trials (performance and reward curves, histograms, scatters,
vectors, series), which have no condition to pair on. The page says, and
draws nothing, when a session saved no monitor page this release can read,
when the two ran different tasks, when a panel is in one session only or
differs in unit, and when it has no values; a condition one session lacks
has one value and no difference. B minus A is the difference of two saved
values, not a test.

## Data

Each experiment's **Data** view reads the sessions it has saved: pick a data
folder, browse its runs, open one and load its trials. It only reads —
nothing in a data folder is changed — and it imports none of the
experiment's code.

### How it fits together

```mermaid
flowchart LR
  subgraph Browser
    NAV["workspace.js<br/>(sidebar: Run experiment | Data)"]
    VIEW["workspace_data.js<br/>WorkspaceData.show / hide"]
    NAV -- "show(project, {api, token, node, error})" --> VIEW
  end
  subgraph Server["dashboard.py (loopback, token)"]
    API["GET /api/data/roots · runs · run · text · table · page"]
    FILE["GET /data/file (figures, token in URL)"]
    PAGE["GET /data-page/&lt;ticket&gt;"]
    DV["workspace_data.DataView"]
    API --> DV
    FILE --> DV
    PAGE --> DV
  end
  subgraph Disk
    RIGS["project rigs<br/>configs/rig-*.yaml + shared rigs"]
    ROOTS["data_root/ and data_root-rehearsal/<br/>v&lt;version&gt;/sub-*/ses-*/run-*"]
  end
  VIEW -- "JSON (ids, never paths)" --> API
  VIEW -- "&lt;img src&gt;" --> FILE
  VIEW -- "new tab, noopener" --> PAGE
  DV -- "rig_mapping: data_root" --> RIGS
  DV -- "find_runs, csv, session.json" --> ROOTS
```

The page's navigation opens the view with
`window.WorkspaceData.show(projectRecord, {api, token, node, error})` and
leaves it with `WorkspaceData.hide()`; the view fills `<div id="data-view">`
by creating elements, never by writing markup, since everything it shows
comes from files.

### Data folders

A project does not say where its data goes; its rigs do. The folders offered
are, for this machine's rig first and then every rig the experiment can name
(its own and the shared ones its alhazen ships, for data recorded with them
from the command line or before the machine rig), the rig's `data_root` —
merged, for a rig that
`extends` a shared one, exactly as a launch merges it — resolved against the
project folder when relative, plus its rehearsal sibling
`<data_root>-rehearsal`, where test and simulate write ([Modes](modes.md)).
Each folder is labelled with the rigs that write there and whether it holds
real or rehearsal data. Only folders that exist are offered; the others are
listed under a closed "N more data folders not created yet". A rig that
cannot be read, or names no `data_root`, is named at the top rather than
skipped.

### Runs

The run table lists every run folder `alhazen.data.find_runs` finds in the
folder, in both layouts: version (`pre-2.0` for a run recorded before
alhazen 2.0, which has no version folder), subject and initials, session,
run, task, mode, date, number of trials, rig. The fields come from the run's
`session.json`, or for a pre-2.0 run from its `config_snapshot.yaml` (which
has no mode). The trial count is `report.yaml`'s when the run wrote one, and
otherwise the trials file's lines, shown as `≈N` (its tooltip says so): listing counts lines rather
than parsing a CSV, so a folder of hundreds of runs lists quickly. Menus
filter by version, subject and task. A run whose records cannot be read is
still listed, flagged ⚠, and its problem is said under the table.

Clicking a run opens it: a summary of `session.json` (experiment and version,
task, mode, subject, session and run, seed, when, rig, params file, alhazen),
the files in the folder, buttons that show its text records
(`session.json`, `config_snapshot.yaml`, `rig.yaml`, `rig-source.yaml`,
`params.yaml`, `report.yaml`, `manifest.yaml`, and the last 64 KiB of
`session.log`; other files are listed, not shown), the images under
`figures/`, and **Open saved live monitor ↗** for
`figures/live_monitor.html` (`figures/dashboard.html` before 2.0).

### Tables

**Load trials table** loads the run's `*_trials.csv`; the menu beside it
picks the events, frames or paradigm table instead. Check several runs and
**Load and pool** to read one table from all of them: the rows are stacked,
the columns are the union of the files' (a run without one gets empty
cells), and three columns are added in front — `run` (the folder's id),
`subject`, `session` — so pooled rows stay distinguishable. A CSV column
with one of those names keeps it, and the added one is called
`subject (folder)`. Headers sort (numerically for a numeric column; empty
cells last), the text box keeps the rows in which any cell contains the text,
and the count says how many rows match. The first 500 matching rows are
drawn; sorting and filtering bring the others up.

At most 50 000 rows are sent per load, pooled runs together; a table cut
there says so, with the file's full count. A file that cannot be parsed (a
cell over the csv module's size limit, a file that is not UTF-8, an empty
file) fails the load with the run, the file and the line named. A row with
more or fewer cells than the header is kept, padded or cut to the header,
and named.

**Numbers are parsed in the browser.** The server sends each cell as the
CSV's own text: a CSV has no types, and the page decides per column whether
it sorts by value. A cell is a number when it looks like one (`0x10` and
`Infinity` do not), `True` and `False` (how the trials file writes a
boolean) are 1 and 0, an empty cell is missing, and anything else is text.
A column sorts by value when every non-empty cell is a number, and as text
otherwise.

### Safety

Every route is read-only, on loopback, and needs the workspace token (an
`<img>` carries it in its URL, like the gallery's media). The browser sends
only ids: a data folder's id (computed by the server from the rigs and
looked up again on every request), a run's path relative to that folder, a
file's name relative to the run. A run id must have a run folder's shape
(`[v<version>/]sub-<ID>/ses-<NNN>/run-<NN>…`), and every path is resolved,
symlinks included, and refused when it leaves its folder. Text is served
only for the records listed above; files only for images under `figures/`,
under a `sandbox` Content-Security-Policy so an SVG's script can never run
as the workspace.

The saved live monitor page is a self-contained file with inline script,
which the workspace's own policy forbids, and it reads `sessionStorage`,
which a sandboxed page cannot. So it is served under its own policy — inline
script and style, and nothing else: no requests, frames or forms — and
reached through a random link valid for two minutes, not the token: an
address opened in a tab is readable by the page and kept in the browser's
history, and the token must be in neither. The tab is opened with
`noopener`, so it gets nothing of the workspace's tab.

### Experiment figures (planned)

An experiment will later be able to declare its own analysis figures —
functions of one or several run folders that return a figure — and the Data
view will show them in a card of their own, under the table. Because the
workspace never imports experiment code, those functions will run in the
project's own interpreter, the way the parameter schema is read today
(`workspace._read_schema`), through a new route in `workspace_data.py`; the
view only lists and shows the images they produce, as the Run card shows a
run's `figures/` today. The places to extend are marked in both files'
header comments.

## Upload to an archive

Data is collected on the rig; the archive is somewhere else. The dashboard
copies an experiment's chosen sessions there from its **Data** page and keeps
a receipt of what it copied. Where it copies to is an **upload server**, set
up on the **Servers** page (below) or on the platform's Account page.
It works the same on Windows, macOS and Linux with nothing to install:
the default transport is SSH/SFTP in pure Python (paramiko, a dependency of
alhazen).

**What goes.** Everything in the experiment's data folder: its session
folders and every other file saved there (`participants.tsv`,
`experiment.sqlite3`, calibrations, logs, the receipts of earlier uploads),
and the workspace's people registry — a snapshot of `people.sqlite3` and the
experiment's CSV copies. The sessions ticked on the Data page are uploaded
*with* every non-session file of their data folder. A
SQLite database is uploaded as a consistent snapshot, made from a copy so
the original is never opened; its `-wal`/`-shm` files are folded into it.

**Where.** `<remote base path>/<experiment>/<path inside the data folder>`,
the experiment's `[project]` name as its folder, so the session folders keep
their `v<version>/sub-<ID>/ses-<NNN>/run-<NN>_task-<task>` layout. Rehearsal
data (test, simulate) goes to `<experiment>-rehearsal`, never among the real
sessions; the registry goes to `<experiment>/people/`.

### Servers

The **Servers** page (`#/settings/servers`, beside Rigs in the sidebar) lists where
uploads go. Each upload server has:

| Field | Meaning |
|---|---|
| Name | What the Data page calls it ("Upload to <name>"), up to 40 characters. |
| Protocol | SFTP (any computer, the default), rsync over SSH, or a folder on this machine. |
| Host, port, login user | The SSH account, e.g. `alice` at `archive.example.org`, port 22. |
| Remote base path | The folder each experiment's folder is made in, e.g. `/path/to/remote/data`. |
| Folder | A local copy's destination: a mounted share or a backup disk. |
| Password, private key, key passphrase | SFTP only, all optional: what the dashboard logs in with. |

One server is the **default**, which the Data page preselects. *Add a server*,
*Edit*, *Make default*, *Delete* (asked in place) and *Test connection* (logs
in and checks the remote base path) are on each row.

**Credentials are write-only and never kept in clear.** The page shows that a
password or key is saved, never its text. Editing a server without typing a
password keeps the saved one, unless the edit changes where it logs in (the
protocol, host, port or login user): then every credential not typed again is
removed, so a saved password is never sent to a host it was not saved for.
*Clear* removes one.

On this machine they are kept in the dashboard's state folder,
`upload_servers.json` (written atomically, mode 0600), as ciphertext only:
AES-256-GCM, a fresh nonce per value, bound to its server and field, under a
256-bit key that the operating system's credential store keeps (the macOS
Keychain, the Windows Credential Manager, or a Secret Service keyring such as
GNOME Keyring or KWallet on Linux). The key is never written beside the file,
so a copy of the state folder opens nothing. A computer with no such store (a
headless Linux rig, or only a plain-file keyring backend) keeps no credentials:
the Servers page says so, and the password is typed at each login. If the store
loses the key, the saved credentials are reported as unreadable, kept sealed,
and never cleared on the account; type them again.

On the platform they are encrypted at rest with the store's secret, like AI
provider keys and GitHub tokens: `secret.key`, created owner-only, or a key
file outside the store named by `ALHAZEN_STORE_SECRET_FILE` (recommended when
the store folder is backed up). Only a machine of the owner reads their text,
over https or loopback. Trusted host keys stay in `upload_known_hosts`.

**Kept with your account.** With a library connected (*Your library*), the
servers are kept with the account on that platform: its Account page lists
the same ones, and every machine connected to the account has them. Changes
on either side travel both ways at a sync (after every change here, every few
minutes while the dashboard runs, and *Sync now*). Each server has a revision;
a change made from an older one is refused, never merged, so when the same
server changed here and on the account the page shows both and you keep one
(*Keep this machine's* / *Keep the account's*). A server deleted on one side
is deleted on the other. Credentials travel only over the library's
authenticated connection, to the account's own machines; the Account page
itself never receives them back. Without a library, or with a platform that
keeps no upload servers (an alhazen before 3.8.13, or Mana's library), the
servers stay on this machine and uploads work the same.

The upload settings of an alhazen before 3.8.13 (`upload.json`, one
destination) become the first server, the default, the first time the
Servers page or an upload reads them.

**Logging in (SFTP).** Before a preview, the dashboard logs in with the
server's saved credentials: its private key first, then keys from an SSH
agent or `~/.ssh`, then its password for the host's password question. On
the first connection to a host the page shows its key's fingerprint
(`SHA256:…`, as `ssh-keygen -l` prints it); check it, then *Trust this host*.
A key that later differs from the trusted one refuses the connection.
Whatever the saved credentials do not answer (a second-factor code, a choice
of push, a password when none is saved) is asked on the page, one question at
a time; nothing typed there is stored. A saved password the host refuses is
said as such, with where to change it. The dashboard holds the connection,
with keepalives, until it stops, so the login happens once per dashboard.

**What an upload does.**

1. *Preview* (a dry run; nothing is copied): per session, and for the other
   files and the registry, the files to copy, those already there, changed
   files that will be kept as new versions, and session files that differ
   there.
2. *Copy*: each file is written to `.alhazen-partial/<name>` beside its final
   name, resumed from its size after an interruption, checked by SHA-256 on
   the host, and only then renamed to the final name — with SFTP's plain
   rename, which never replaces an existing file. The only thing the
   upload ever removes at the destination is its own partial copy.
3. *Verify*: every file must be at the destination with the local SHA-256.
   The host computes it (`sha256sum`, else `shasum -a 256`); an account that
   runs no commands (SFTP only) is verified by reading the files back.

**Changed files.** Nothing at the destination is deleted or replaced. A file
there with the same content is left. Outside the session folders, a file
that changed here (`participants.tsv` after a new subject) is uploaded
beside the old one as `participants.<UTC time>.tsv` — unless an earlier
version already holds the same content. Inside a session folder a different
file there is a *conflict*: reported and left alone, and nothing is added,
because the session folder must stay exactly what its manifest lists.

**Receipts.** Every upload leaves receipts in the data folder:
`uploads/<run id>/<UTC time>.json` for each session (beside it, never inside
it), `uploads/_shared/…` for the other files, and the registry's in the
workspace's `uploads/_people/`. Each records the destination (the server's id and name and the path),
every file
with its size, SHA-256 and the name it is stored under, what was copied,
already there, kept as a version or in conflict, the local manifest check
and the outcome: `verified`, `conflict`, `incomplete`, `failed` or
`cancelled`. Receipts are only added; the newest is the session's state.

**Where it shows.** Uploads start from the *Data* page only: tick sessions in
the run table (*Select all shown* takes every run the filters show, *Select
none* clears), choose the server (the default is preselected), then *Upload*:
the preview, then *Upload now*, with progress and each session's result. The
table's *Upload* column marks each session's latest receipt (*UPLOADED* when
verified), and *History* shows the same in its *Upload* column. With no
server set up, the Data page says so and links to the Servers page. A session without a manifest
(still being written, or killed before teardown) goes only when the preview's
box is ticked; the one the active run is writing never does. One upload runs
at a time; *Stop* keeps what was copied, and the next upload resumes it.
While another experiment's upload runs, this experiment's upload blocks say
so and offer *Cancel upload*, which stops it the same way.

**rsync (optional).** Where rsync 3.1+ and OpenSSH master connections exist
(Linux, macOS), choose *rsync over SSH*: you open the connection once in a
terminal (the server's row on the Servers page shows the exact
`ssh -fN -o ControlMaster=yes …` line) and the dashboard rides it; no
credentials are saved for it. Copies are `rsync -rt --ignore-existing
--partial-dir .alhazen-partial`, never `--delete`; the rules above are the
same.

## Account

The **Account** page (`#/settings/account`, after Servers in the sidebar) shows the
account behind the dashboard's library. It is **read only**: every change is
made on the platform, and each section ends in one link, *Change on the
platform*, that opens the platform page where it is changed in a new tab.

| Section | What it shows | Where it is changed |
|---|---|---|
| Library | The platform's name and address, its kind (server, local platform or Mana), the connection (connected, cannot be reached, signed out, token expired), when it last synced, when the copies were last read, and this machine's copies folder | The platform's Machines page (its tokens); the connection itself on the Experiments page |
| Account | Name, username, email, lab, account id, when it was made, and a role where the platform has one | Account page, Profile |
| This machine | Its name and id as the account knows it, and its token's name and when it was last used | Machines page |
| Upload servers | Each server's name, protocol and host, and which is the default | Account page, Upload servers (editable here too, on the Servers page) |
| AI providers | The providers a key is saved for, their model, and the default | Account page, AI providers |
| GitHub tokens | What each saved token is for (an owner, or a repository) | Account page, GitHub tokens |
| Rigs and experiments | Rig configs (how many, on how many machines), your copies, and your listings by who may see them | My library |

**No secret reaches the page.** The dashboard asks the platform for
`GET /api/account/summary` (alhazen 3.8.14 or newer), which answers with names
only, and keeps only the fields in the table above, rebuilt one by one, so a
password, a private key, an API key, a GitHub token or this machine's own token
never appears, whatever a platform sends. Only the account's own machines (a
machine token, or the local platform's token) may ask; a browser signed in to
the platform is refused and has the Account page itself.

**Not connected.** Without a library the page says so, and how to connect one
(the Experiments page, with the platform's address and a machine token from its
Machines page); it shows no account. When the platform cannot be reached, its
token was revoked or the link expired, the page says which, and keeps showing
what the platform said last, marked with when that was.

**Mana.** Mana's library has no Account page. Its service answers with the
identity it knows (the Mana account id, this machine's name and link) and what
the account keeps there (copies, listings, rig configs); the page says account
settings live on the Mana platform page and links there. Mana keeps no upload
servers, AI keys or GitHub tokens for alhazen; upload servers stay on the
machine (Servers page). Nothing about the account is written to Firebase by
the dashboard.

The answer is read when the page opens and again at most once a minute;
*Check again* reads it now (`GET /api/account`, `POST /api/account/refresh`,
`workspace_account.py`).

## Storage and local access

By default, state is under `~/.alhazen/dashboard/` (`--state-dir` names another folder):

```text
projects.json       # registered experiments, their notes and archive flag
people/             # subjects and experimenters (see "Subjects and experimenters")
runs/<unique-id>/
  launch.json       # written once at launch: who it was for, who ran it, the command
  run.json          # the command, status — and subject, session, initials for a session
  params.yaml       # when supplied
  rig.yaml          # the rig as it ran (merged, when it extends a shared one)
  rig-source.yaml   # the experiment's file as written, when it extends one
  console.log
  media/
```

Use `--state-dir PATH` for a different workspace, `--port PORT` for a fixed
port, `--no-browser` to print the URL without opening it, or `--no-link` to leave
out the [terminal link](#this-dashboard-from-a-paired-page-the-terminal-link). One server holds a
workspace at a time: a second `alhazen dashboard` on the same workspace is refused,
and the refusal names the process that has it and the address of its page, so you
can open that page, stop that process, or start another workspace with
`--state-dir`. The UI requires
no Node server, build step or internet resources. Its assets ship in the Python
wheel, the fonts among them: text is set in Albert Sans and every number,
id, path and readout in JetBrains Mono (both SIL Open Font License,
`cli/assets/fonts/OFL-AlbertSans.txt` and `OFL-JetBrainsMono.txt`), Latin
subsets of the variable fonts, served by the dashboard itself (`/fonts/…`, CSP
`font-src 'self'`), with the system's faces as the fallback. The logo is the
Penrose triangle, an inline SVG in the page and, standalone, the tab's icon
(`/favicon.svg`): its ink faces in the text colour and its second face in the
orange accent, kept as SVG paths rather than text so it looks the same in
every browser and in the favicon (which cannot read the page's tokens, so its
two colours are written into it for light and dark).

The server binds to `127.0.0.1` only and authenticates API/media requests with
a random per-server token. The opening URL carries it in a fragment, which
the page removes and stores for reloads. Host and origin checks reject remote
web pages; media is limited to supported image/video files inside each run's
output directory, including symlink resolution. Byte-range responses allow
video seeking. Requests are limited to 1 MiB and the visible console is the
last 64 KiB; the complete log remains on disk. The gallery lists up to 500
artifacts per run.

Only add trusted local experiment repositories: launching one executes its
Python code with your account's permissions. This app is a local launcher,
not a remote multi-user service or a sandbox for untrusted experiments.
