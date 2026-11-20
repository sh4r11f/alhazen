/* Alhazen experiment workspace — the launcher page's behavior.
 *
 * The page is served by alhazen/cli/dashboard.py and talks to it over a
 * small JSON API (/api/state, /api/runs, /api/config, …). Everything shown
 * is a rendering of the server's state: the browser keeps no truth of its
 * own beyond which project and run are selected and what the reader has
 * typed, so a reload — or a second tab — shows the same workspace.
 *
 * How it stays current: poll() asks for /api/state every 1.5 s and redraws.
 * Redraws are cheap because each list (projects, history, gallery) keeps a
 * JSON "signature" of what it last drew and skips the DOM work when nothing
 * moved; a playing video must not be replaced under the reader on every poll.
 *
 * The Run output card has three tabs: Media (the run's images and finished
 * movies), Console (its output tail) and Live monitor, which frames the
 * session's own live monitor — a separate loopback server the session starts —
 * while the run is active (see renderMonitor).
 *
 * Companion: workspace_parameters.js (ParameterChoices) holds the schema
 * lookups that decide which parameter fields become dropdowns. It is loaded
 * first by workspace.html and tested on its own.
 */
'use strict';

/** The one DOM lookup this script uses: every control has an id. */
const $ = (id) => document.getElementById(id);

/* The built-in modes as [button label, help sentence], in menu order. A
 * project's discovered script (its preview.py, or alhazen's preview of the
 * stimuli it declares) joins the menu at runtime with the label the server
 * supplies; see chooseProject. */
const MODES = {
  simulate: ['Simulate', 'Run the complete session with a simulated participant.'],
  demo: ['Demo', 'View the stimulus on the rig’s display. Screenshots you save appear here.'],
  movie: ['Record movies', 'Render stimulus clips without opening a display.'],
  test: ['Test session', 'Rehearse with a person, using fewer trials and rehearsal data.'],
  run: [
    'Run experiment',
    'Collect a real session using the selected rig and its data directory.',
  ],
  measure: ['Measure rig', 'Check the physical display, response keys and eye tracker.'],
  // Offered only for a project whose run.py registers a training ladder and
  // whose alhazen runs one (describe's `trains`; chooseProject).
  training: [
    'Training',
    'Run one stage of the monkey training ladder: paid on that stage’s success alone, '
      + 'filed apart from the experiment’s data.',
  ],
};

/* The rule a subject's initials are held to, word for word as the command
 * line says it (alhazen.config.models.INITIALS_RULE; a Python test holds the
 * two together), so the page and a terminal refuse the same answer the same
 * way. The server checks again, with the same words, before a run starts. */
const INITIALS_RULE = 'initials must be 1 to 5 letters, such as HD';
const INITIALS_REQUIRED = 'Subject initials are required for run and test modes';

/* A subject's sex, as recorded (alhazen.config.models.SUBJECT_SEXES; a Python
 * test holds the codes together), with the words the page shows for each.
 * Not recorded is no code at all. The General page's form and lists, and the
 * Run page, take them from here (pageHelpers). */
const SUBJECT_SEXES = [
  ['female', 'Female'],
  ['male', 'Male'],
  ['other', 'Other'],
  ['prefer_not_to_say', 'Prefer not to say'],
];
/* An age older than this many days is shown as worth checking before a run:
 * the registry keeps an age with the date it was entered, not a birthday. */
const AGE_CHECK_DAYS = 365;

/* The modes whose session draws a new seed when it is given none, records
 * it, and prints it on its console, where the launcher reads it for the
 * history (workspace.py SEED_DRAWING_MODES). Demo and movie use seed 0 when
 * given none, the command line's own default; measure takes no seed. */
const DRAWS_SEED = ['run', 'test', 'simulate', 'training'];
/* What the seed field accepts, said when it holds anything else. */
const SEED_RULE = 'The random seed must be a whole number of 0 or more, or empty for a new one';

/* What puts PsychoPy into an environment, word for word as the error a launch
 * without it prints (alhazen.display.psychopy_backend.PSYCHOPY_INSTALL and
 * PSYCHOPY_INSTALL_UV; a Python test holds them together). PsychoPy is a core
 * dependency of alhazen-vision since 3.8.15, so the fix is updating alhazen in
 * that environment. The distribution is alhazen-vision: a bare `alhazen` on
 * PyPI is an unrelated project. */
const PSYCHOPY_INSTALL = 'pip install --upgrade "alhazen-vision"';
const PSYCHOPY_INSTALL_UV = 'uv sync --locked --inexact';

/* The API token. The opening URL carries it in the fragment (#token=…), which
 * a browser never sends to a server, so it stays out of request logs; the
 * page keeps it for reloads and then takes it out of the address bar.
 * sessionStorage, not localStorage: the token should die with the tab, as
 * the server that issued it dies with the terminal. */
let token = new URLSearchParams(location.hash.slice(1)).get('token')
  || sessionStorage.getItem('alhazen-workspace-token')
  || '';
if (token) sessionStorage.setItem('alhazen-workspace-token', token);
/* The address keeps its query — which screen this is (route()) — and loses
 * only the fragment that carried the token. */
if (location.hash) history.replaceState(null, '', location.pathname + (location.search || ''));

/* The server's last /api/state answer: the registered projects, every run
 * (newest first) and the id of the one active run, or null. */
let state = {projects: [], runs: [], active: null};
/* Which project and which run the page is looking at. */
let selected = null;
let runId = null;
/* The parameter values being edited — null while a file is loading, and for
 * a project with no parameter file at all, whose task then runs on the
 * defaults in its code — and which editor shows them, 'fields' or 'yaml'. */
let values = null;
let editor = 'fields';
let parameterValues = null;
let parameterStamp = null;
let parametersEdited = false;
let configDraft = null;
/* Which of the open experiment's pages is shown: 'general' (its notes and
 * people: #general-view), 'run' (the launch form, run output and
 * recent runs: #workspace), 'data' (#data-view, drawn by workspace_data.js)
 * or 'history' (#history-view). With no experiment open, `homePage` says
 * which of the workspace's own pages is: 'experiments' (#home-view),
 * 'rigs' (#rigs-view, this machine's rig configs, which every experiment
 * shares), 'servers' (#servers-view, the upload servers, workspace_servers.js) or
 * 'account' (#account-view, the library's account, read only, workspace_account.js). Each is an address (route()); the last page used for an
 * experiment is remembered in localStorage (VIEW_KEY) for a link that names
 * none. */
let view = 'run';
let homePage = 'experiments';
/* The workspace's own pages besides Experiments: each is `?view=<page>` with
 * no experiment open (Rigs; Servers, where uploads go; Account, read only). */
const HOME_PAGES = ['rigs', 'servers', 'account'];
/* An experiment's pages by address (?view=), with the names the rail shows,
 * in the rail's order (Rams + Signal): the four of a session first —
 * Session setup (the form, ?view=run), Live session, Sessions (the history,
 * ?view=history) and Results — then General and Data. The addresses are the
 * ones every earlier dashboard used, so old links still land. */
const VIEWS = {
  run: 'Session setup', live: 'Live session', history: 'Sessions', results: 'Results',
  general: 'General', data: 'Data',
};
/* The pages the rail sets apart under a hairline: not about one session. */
const SECONDARY_VIEWS = ['general', 'data'];
/* The rail's glyph for each page, drawn with the page's name. */
const VIEW_GLYPHS = {
  general: '◇', run: '▶', live: '◉', history: '↺', results: '◫', data: '▦',
};
const VIEW_KEY = 'alhazen-workspace-view:';
/* The colour theme the reader chose: 'system' (follow the operating
 * system's light or dark setting; the default), 'light' or 'dark'. */
const THEMES = ['system', 'light', 'dark'];
const THEME_KEY = 'alhazen-workspace-theme';
/* The project open in the settings dialog, or null for "Add experiment". */
let editProject = null;
/* Epochs for the three loads a reader can re-trigger faster than they finish:
 * each load takes the next number and, after awaiting, writes its answer
 * only if no newer load has started. Without this a slow answer for the
 * previous rig, parameter file or task would land on top of the current one. */
let configEpoch = 0;
let rigEpoch = 0;
/* This machine's rig as the Run page's Rig section holds it (loadRig):
 * {machine: {name, file, sha256, values, problem}, prefill, current, events,
 *  taskEvents, source, dropped, rewardCalibration, key} — `current` is what a
 * launch sends as `rig_values`. Null before it is read, or while the machine
 * has no rig (the set-up card shows then). */
let sessionRig = null;
/* The rig config the person chose on the Run page (an id), or the one the
 * address named (?rig=<name or id>), kept across experiments: the configs
 * are the machine's, not an experiment's. Null: the default. */
let rigConfigChoice = new URLSearchParams(location.search || '').get('rig') || null;
/* The configs as last read for the Run page (rigSignature), so a poll reads
 * the Rig section again only when one was added, renamed, saved or deleted. */
let loadedRigSignature = null;
/* RigConfig's JSON schema (GET /api/machine-rig/schema), read once, for the
 * rig settings' choices; null until read, or when it cannot be. */
let rigSchema = null;
let schemaEpoch = 0;
/* The open experiment's people (GET /api/manage/people): its subjects,
 * its experimenters and the CSV copies' state; null until loaded. The Run
 * page's Subject and Experimenter menus are drawn from it, and each
 * experiment's choice in them is kept apart (identityChoice), so opening
 * another experiment never carries a subject over. */
let people = null;
let peopleEpoch = 0;
const identityChoice = {};
/* Whether the first poll has placed the page on the address's screen. */
let routed = false;
/* JSON signatures of what each list last drew (see the file comment). */
let gallerySignature = '';
let historySignature = '';
let projectSignature = '';
/* In-flight flags. The first three gate the launch button; connectionError
 * remembers that the banner shows a connection failure to clear later. */
let launching = false;
let loadingConfig = false;
let connectionError = false;
let loadingSchema = false;
/* The selected task's JSON schema, read once per project (and again when
 * the reader picks another of its tasks) for the parameter dropdowns; {}
 * until it arrives or when it could not be read. */
let parameterSchema = {};
/* The task parameterSchema was asked for (null: the project's one task), so
 * choosing another Task parameters entry for the same task reloads only its
 * file. */
let schemaTask = null;
/* Whether each rig YAML the page has read turns the live monitor on, keyed
 * "<project id>:<rig path>" (two projects may both have a configs/rig.yaml).
 * The Live monitor tab reads it to say why an active run shows no monitor. */
const rigMonitor = {};
/* Each rig's display backend, as its merged YAML says it (keyed like
 * rigMonitor): 'psychopy' or 'simulated'. A rig not read yet has no entry,
 * which psychopyNeeded treats as "cannot tell yet", not as either answer. */
const rigBackend = {};
/* The rigs that say `real_data: false` — development rigs, which run mode
 * refuses before anything is written (docs/rigs.md §5) — keyed like
 * rigMonitor, holding the name the summary shows; null for a rig that
 * collects. A rig not read yet has no entry, and the footer then says
 * nothing about it: the server makes the same check at launch, so the page
 * only warns ahead of it and never blocks. */
const rigDevelopment = {};
/* The run most recently started from this page, and the run whose monitor
 * tab has already been brought up on its own: the tab is switched once, for
 * the reader who is waiting on the run they launched, and never again. */
/* The Rig section's calibration preset and the settings used to preview it. */
let calibration = null;
/* The preview's animation frame, while one is scheduled. */
let calibrationFrame = null;
let launchedRun = null;
let monitorShown = null;
/* Measure rig's checklist (workspace_measure.js): its state, the line saying
 * what a tick also changed, and the selected rig's merged settings for the
 * module's hints. */
let measureState = null;
let measureNote = '';
let measureRig = null;
const MEASURE_KEY = 'alhazen-workspace-measurements:';
/* The chosen rig config's measurements (GET /api/machine-rigs/measurements),
 * whose latest results the checklist shows: {config, view, at}. */
let measureKept = null;
/* The URL loaded in the monitor frame, '' when it shows about:blank. The
 * frame is (re)loaded only when this changes, never on a poll. */
let framedMonitor = '';

/* A restarted launcher issues a new token and reopens the same tab with it in
 * the fragment: take it, hide it, and redraw everything that embeds it. */
window.addEventListener('hashchange', () => {
  const fresh = new URLSearchParams(location.hash.slice(1)).get('token');
  if (!fresh) return;
  token = fresh;
  sessionStorage.setItem('alhazen-workspace-token', token);
  history.replaceState(null, '', location.pathname + (location.search || ''));
  // Media URLs carry the token, so the gallery must be rebuilt.
  gallerySignature = '';
  guard(refresh)();
});

/* ------------------------------------------------------------------ */
/* Small helpers                                                       */
/* ------------------------------------------------------------------ */

/** Create an element with a class and text. Text goes in as text, never as
 *  markup: paths, log lines and error messages come from the experiment. */
function node(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text !== undefined) el.textContent = text;
  return el;
}

/** Show a message in the page's error banner; an empty message hides it. */
function error(message) {
  $('error').textContent = message;
  $('error').hidden = !message;
}

/**
 * One request to the launcher's JSON API: a GET without a body, a POST with
 * one. The token travels in a header so it never appears in a URL. A non-2xx
 * answer becomes an Error carrying the server's own message, which every
 * caller shows through error() — nothing fails quietly.
 */
async function api(path, body) {
  const headers = {'X-Alhazen-Token': token};
  const init = {method: 'GET', headers};
  if (body !== undefined) {
    init.method = 'POST';
    headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(body);
  }
  const response = await fetch(path, init);
  const data = await response.json();
  if (!response.ok) {
    // The status travels with the message: a 409 is a file changed since it
    // was read, which a caller words differently from a refusal.
    const failure = new Error(data.error || `Request failed (${response.status})`);
    failure.status = response.status;
    throw failure;
  }
  return data;
}

/** Wrap an async handler so a rejection lands in the error banner instead
 *  of an unhandled-promise message in a console nobody has open. */
function guard(fn) {
  return async (...args) => {
    try {
      await fn(...args);
    } catch (e) {
      error(e.message);
    }
  };
}

/** The selected project's record, or undefined while none is selected. */
function project() {
  return state.projects.find((p) => p.id === selected);
}

/** A mode's display name: built-in, a discovered script's label, or the id
 *  itself for a run whose script has since disappeared. */
function label(mode) {
  return MODES[mode]?.[0] || project()?.scripts.find((s) => s.id === mode)?.label || mode;
}

/** A run's heading for the history and the summary line: its mode, then the
 *  Task parameters entry it was launched from — "Simulate · Main (less
 *  trials)" — or, for a run recorded before entries had labels, the task it
 *  ran when the experiment ships several — "Simulate · mt-tuning". */
function title(run) {
  if (run.training) {
    const stage = `stage ${run.training.stage}${run.training.rehearse ? ' (rehearsal)' : ''}`;
    return `${label(run.mode)} · ${stage}`;
  }
  const what = run.parameter_set || run.task;
  return what ? `${label(run.mode)} · ${what}` : label(run.mode);
}

/** The tasks a project's run.py declares (`run_experiment(tasks=TASKS)`),
 *  as {name, params}. Empty for a run.py with one task the old way, when
 *  the table could not be read (see `tasks_error`), and for a project a
 *  server from before task tables lists without the field at all. */
function tasks(p) {
  return p?.tasks || [];
}

/** Labels in the order a person looks for them: alphabetical, ignoring
 *  case, with numbers in number order ("Block 2" before "Block 10"). Every
 *  menu on the form is sorted this way, at the owner's request (2026-10-06). */
function byName(a, b) {
  return a.localeCompare(b, undefined, {numeric: true, sensitivity: 'base'});
}

/** The project's Task parameters entries, {label, task, params}, sorted by
 *  label. Each one is a parameter file (or none: the task's own defaults)
 *  AND the task it runs — run.py's PARAMETERS, or the pairs the server
 *  derives from TASKS and configs/ when run.py names none
 *  (workspace.project_parameter_sets). */
function parameterSets(p) {
  return [...(p?.parameter_sets || [])].sort((a, b) => byName(a.label, b.label));
}

/** The entry the Task parameters menu shows, or undefined (no entries). */
function selectedSet() {
  return parameterSets(project()).find((s) => s.label === $('params-config').value);
}

/** The task a launch or a schema request names: the one the chosen Task
 *  parameters entry runs, for a project with a task table; null otherwise.
 *  Null, not '', so a project without tasks never sends a task the server
 *  would refuse. There is no Task menu: the parameter entry says the task,
 *  so the two cannot be chosen apart (the owner's request, 2026-10-06). */
function selectedTask() {
  if (!tasks(project()).length) return null;
  return selectedSet()?.task ?? null;
}

/** The parameter file the chosen entry starts from, '' for none. */
function selectedParams() {
  return selectedSet()?.params || '';
}

/**
 * Fill the Task parameters menu for project `p`, sorted by name, and open it
 * on `previous` when that is still an entry, else on the server's
 * `default_parameter_set` (the default task's own file). Under the menu,
 * which task the entry runs — or why run.py's task table or PARAMETERS
 * could not be read. A project with no entry at all has no menu, and the
 * editor says what runs instead (renderEditor).
 */
function presetMenu(p, previous = null) {
  const sets = parameterSets(p);
  const labels = sets.map((s) => s.label);
  const start = labels.includes(previous) ? previous : p.default_parameter_set;
  const entries = sets.length ? sets.map((s) => [s.label, s.label]) : [['', 'Task defaults']];
  options($('params-config'), entries, start || '');
  describeSet(p);
}

/** The sentence under the Task parameters menu: which task the chosen entry
 *  runs (when the experiment declares several) and with which file, and
 *  any problem reading run.py's PARAMETERS, said rather than hidden. */
function describeSet(p) {
  const set = selectedSet();
  const parts = [];
  if (p?.tasks_error) parts.push(p.tasks_error);
  else if (set?.task) {
    parts.push(`Runs the task ${set.task}`
      + (set.params ? ` with ${set.params}.` : ' on the defaults in its code.'));
  }
  if (p?.parameter_sets_error) {
    parts.push('run.py’s PARAMETERS could not be read, so the menu pairs each task with each '
      + `file instead: ${p.parameter_sets_error}`);
  }
  if (set?.missing) parts.push(`Missing parameter file ${set.missing}.`);
  if (!set?.params && !set?.task) parts.push('Using the task defaults.');
  if (parametersEdited) parts.push('Using edits for this run.');
  $('parameter-set-help').textContent = parts.join(' ');
  $('parameter-set-help').hidden = !parts.length;
}

/** What the selected experiment is called on the page: the title its
 *  pyproject declares, else its slug; a server from before titles sends
 *  neither, and the registered folder name stands in. */
function titleOf(p) {
  return p?.title || p?.name || '';
}

/** The experiment's short name, the owner part of its rigs' names
 *  (amodal-averaging/lab); the folder name from a server before slugs. */
function slugOf(p) {
  return p?.slug || p?.name || '';
}

/** Who a run was for, "sub-01 · HD", from its record; '' for a run that
 *  names no subject (a script, a movie, a simulation left to name its own,
 *  or a run recorded before the workspace kept it). */
function who(run) {
  if (!run.subject) return '';
  return run.initials ? `sub-${run.subject} · ${run.initials}` : `sub-${run.subject}`;
}

/** The seed a run's session used, for the history and the summary line:
 *  "seed 2718281828" when the record knows it — the one the launch passed,
 *  or the one the session drew and printed, which the launcher reads from
 *  its console — else "seed new" for a session that draws its own and has
 *  not said which yet (or never will: an alhazen from before the console
 *  line). '' for a launch with no seed to show: measure, a script, and demo
 *  or movie left on their default. A record from before the launcher kept
 *  the seed has it filled in from its command (workspace.py seed_argument). */
function seedText(run) {
  if (run.seed !== null && run.seed !== undefined) return `seed ${run.seed}`;
  return DRAWS_SEED.includes(run.mode) ? 'seed new' : '';
}

/**
 * The seed field as a launch sends it: `value` null when the field is empty
 * — the session then draws its own — or the whole number typed. `problem`
 * says why anything else cannot be sent, in words the reader can act on,
 * rather than letting it turn into "empty" and a new seed nobody asked for.
 * A browser hands an unreadable number field over as '' and flags it
 * (`validity.badInput`), so that flag is read as well as the text; a number
 * past 2^53 would not survive the trip through JSON and is refused too.
 */
function readSeed(field) {
  const text = field.value.trim();
  if (field.validity?.badInput) return {value: null, problem: SEED_RULE};
  if (!text) return {value: null, problem: ''};
  const value = Number(text);
  if (!/^[0-9]+$/.test(text) || !Number.isSafeInteger(value)) {
    return {value: null, problem: `${SEED_RULE}; got '${field.value}'`};
  }
  return {value: value, problem: ''};
}

/**
 * The initials as they are sent — trimmed and uppercase, as run.py records
 * them — or, as `problem`, why they cannot be: missing where the mode names a
 * real subject (`required`), or not 1 to 5 letters. Letters in any script
 * count, as they do on the command line (Python's str.isalpha).
 */
function checkInitials(text, required) {
  const value = text.trim().toUpperCase();
  if (!value) return {value: '', problem: required ? INITIALS_REQUIRED : ''};
  if (!/^\p{L}{1,5}$/u.test(value)) return {value, problem: `${INITIALS_RULE}; got '${text}'`};
  return {value, problem: ''};
}

/** A sex code as the page says it ('' for none); an unknown code as it is. */
function sexLabel(code) {
  if (!code) return '';
  return SUBJECT_SEXES.find(([value]) => value === code)?.[1] ?? code;
}

/** A subject's age and sex in a few words — "27 y · Female", "age not
 *  recorded · Male" — or '' when neither is recorded. */
function demographicsText(s) {
  if (s?.age == null && !s?.sex) return '';
  const age = s.age == null ? 'age not recorded' : `${s.age} y`;
  return `${age} · ${s.sex ? sexLabel(s.sex) : 'sex not recorded'}`;
}

/** The age a session would record, read from a typed field: '' for none,
 *  else the same rule as the command line (config.models.normalize_age:
 *  0 to 120 years, at most one decimal), the server checking again. */
function checkAge(text) {
  const value = text.trim();
  if (!value) return {value: '', problem: ''};
  const ok = /^\d{1,3}(\.\d)?$/.test(value) && Number(value) <= 120;
  return ok ? {value, problem: ''}
    : {value, problem: `Age must be a number of years from 0 to 120, with at most one decimal; `
      + `got '${text}'`};
}

/** A short local timestamp for history rows and the run summary. */
function date(value) {
  return new Date(value).toLocaleString([], {
    month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
  });
}

/** Refill a <select> from [value, text] pairs, keeping the reader's previous
 *  choice when it is still on offer. */
function options(select, items, previous) {
  const nodes = items.map(([value, text]) => {
    const option = node('option', '', text);
    option.value = value;
    return option;
  });
  select.replaceChildren(...nodes);
  if (items.some(([value]) => value === previous)) select.value = previous;
}

/** Refill a <select> from groups of [value, text] pairs, each group under an
 *  <optgroup> with its heading as the label; an empty group is left out.
 *  Keeps the reader's previous choice when it is still on offer, else opens
 *  on the first option, as a browser does. */
function groupedOptions(select, groups, previous) {
  const nodes = [];
  const values = [];
  for (const [heading, items] of groups) {
    if (!items.length) continue;
    const group = node('optgroup');
    group.label = heading;
    for (const [value, text] of items) {
      const option = node('option', '', text);
      option.value = value;
      group.append(option);
      values.push(value);
    }
    nodes.push(group);
  }
  select.replaceChildren(...nodes);
  select.value = values.includes(previous) ? previous : (values[0] ?? '');
}

/* ------------------------------------------------------------------ */
/* Rigs                                                                */
/* ------------------------------------------------------------------ */

/* Every session the workspace launches runs on one of this machine's rig
 * configs (docs/design/machine-rig-configs.md; a project's `machine_rigs` is
 * {default, configs: [{id, name, default, problem}]}, and `machine_rig` the
 * default's brief, null before there is one). Runs launched before 3.5 named
 * an experiment's rig or a shared one, which the history still shows by
 * their qualified names (rigName). */

/** Rig `name`'s qualified name: `alhazen/<name>` for a shared rig
 *  (`source` 'alhazen'), `<slug>/<name>` for one of experiment `slug`'s own
 *  — the one spelling of a rig the menu, its summary and the history share,
 *  and that the command line takes (alhazen.config.rigs.resolve_rig). */
function rigName(name, source, slug) {
  return `${source === 'alhazen' ? 'alhazen' : slug}/${name}`;
}

/** This machine's rig configs as the Run page lists them ([{id, name,
 *  default, problem}]); a project from a 3.5 dashboard's answer has only the
 *  one machine rig, listed as the default. */
function rigChoices(p) {
  if (Array.isArray(p?.machine_rigs?.configs)) return p.machine_rigs.configs;
  const m = p?.machine_rig;
  return m ? [{id: m.id || m.name, name: m.name, default: true, problem: m.problem ?? null}] : [];
}

/** What the Rig section was read from, to notice a change on a poll. */
function rigSignature(p) {
  const choices = rigChoices(p).map((c) => [c.id, c.name, !!c.default, c.problem || null, c.sha256 || null]);
  return JSON.stringify([choices, p?.machine_rig?.sha256 || null]);
}

/** The Rig section's heading and config menu for project `p`: this
 *  machine's configs, `chosen` (an id) selected, the ones that do not load
 *  listed but not selectable, with why. */
function machineHeader(p, choices = rigChoices(p), chosen = null) {
  const count = choices.length;
  $('rig-machine-edit').disabled = !chosen || sessionRig?.config?.id !== chosen;
  $('rig-note').textContent = '';
  $('rig-note').hidden = true;
  $('rig-config-field').hidden = !count;
  const menu = $('rig-config');
  menu.replaceChildren();
  for (const c of choices) {
    const label = `${c.name}${c.default ? ' (default)' : ''}${c.problem ? ' — does not load' : ''}`;
    const option = node('option', '', label);
    option.value = c.id;
    option.disabled = !!c.problem;
    menu.append(option);
  }
  menu.value = chosen || '';
  const broken = choices.filter((c) => c.problem);
  const help = $('rig-config-help');
  const why = (problem) => RigEditorOr()?.problemText(problem) || problem;
  help.textContent = broken.length
    ? broken.map((c) => `${c.name} cannot be chosen until it loads: ${why(c.problem)}.`).join(' ')
      + ' Fix it on the Rigs page.'
    : '';
  help.hidden = !broken.length;
}

/**
 * Show a rig's facts under the Rig menu as a small list of labels and
 * values: [[label, [part, part, …]], …]. Each part is kept whole (it never
 * breaks inside, "30.4 cm wide"), and a line may break only between parts,
 * at their " · " separators.
 */
function rigFacts(facts) {
  const list = node('dl', 'rig-facts');
  for (const [label, parts] of facts) {
    const value = node('dd');
    parts.forEach((part, index) => {
      if (index) value.append(node('span', 'fact-separator', ' · '));
      value.append(node('span', 'fact', part));
    });
    list.append(node('dt', '', label), value);
  }
  $('rig-summary').replaceChildren(list);
}

/**
 * The Rig summary's Reward line: the line the juice goes out on, then what
 * the Measure rig recorded for each pulse width ("118.5 µL per 200 ms
 * pulse"), or that no volume was measured. Nothing for a rig with no reward
 * line. Only widths measured on the rig's current line and voltage count,
 * as a session counts them (config/reward_calibration.py).
 */
function rewardFact(reward, calibration) {
  if (!reward) return [];
  // A DATAPixx3 gate's device has one right answer, which the rig file may
  // leave out; its gate polarity and the pump settings declared beside it are
  // part of what a calibration must match (config/reward_calibration.py).
  const gated = reward.backend === 'datapixx' || reward.polarity != null;
  const device = reward.device || (gated ? 'DATAPIXX3' : 'Dev1');
  const line = `${device}/${reward.channel || 'ao0'}`;
  const voltage = reward.voltage ?? 5.0;
  const polarity = reward.polarity ?? null;
  const pump = reward.pump ?? null;
  // The backend family a calibration records (RewardHwConfig.calibration_identity).
  const family = gated ? 'datapixx' : null;
  // An analog-output gate's HIGH level is a setting (0 V and `voltage`).
  const analog = /^dac[0-3]$/.test(reward.channel || '');
  // JSON object member order is not part of a pump's calibration identity.
  const samePump = (entry) => {
    const measured = entry.pump ?? null;
    if (measured === null || pump === null) return measured === pump;
    const keys = Object.keys(pump);
    return Object.keys(measured).length === keys.length
      && keys.every(key => Object.prototype.hasOwnProperty.call(measured, key)
        && measured[key] === pump[key]);
  };
  const where = gated
    ? `${line}, ${polarity} gate` + (analog ? ` at ${voltage} V` : '')
      + (pump ? `, pump ${pump.rate_ul_per_min} µL/min, ${pump.syringe_diameter_mm} mm syringe` : '')
    : `${line} at ${voltage} V`;
  const parts = [reward.backend === 'simulated' ? 'simulated' : where];
  if (typeof calibration === 'string') {
    parts.push(`calibration ${calibration}`);
  } else {
    const measured = Object.entries(calibration || {})
      .filter(([, entry]) => entry.line === line && Number(entry.voltage) === Number(voltage)
        && (entry.backend ?? null) === family
        && (entry.polarity ?? null) === polarity && samePump(entry))
      .map(([width, entry]) => `${Number(entry.ul_per_pulse).toFixed(1)} µL per ${width} ms pulse`
        + (entry.measured_at ? ` (${String(entry.measured_at).slice(0, 10)})` : ''));
    parts.push(...(measured.length ? measured : ['volume not measured (Settings → Rigs → Measure)']));
  }
  return [['Reward', parts]];
}

/** A run's rig as the history shows it: its qualified name, not its file —
 *  alhazen/<name> for a shared rig, <slug>/<name> for one of experiment
 *  `slug`'s own. A run recorded before runs kept the name gets it back from
 *  its file name (rig-lab.yaml is lab), and is the experiment's unless it
 *  was launched as alhazen/<name>. */
function runRig(run, slug) {
  // A session on this machine's rig: the machine's name, and that the
  // session changed it when it did.
  if (run.rig_source === 'machine') {
    const changed = (run.rig_changes || []).filter((c) => !c.path.startsWith('devices.sync.event_lines')
      && !c.path.startsWith('display.photodiode.events')).length;
    return changed ? `${run.rig_name} (${changed} changed)` : run.rig_name;
  }
  if (run.rig_name) return rigName(run.rig_name, run.rig_source, slug);
  const name = run.rig.split('/').pop().replace(/\.ya?ml$/, '').replace(/^rig-/, '');
  return rigName(name, run.rig.startsWith('alhazen/') ? 'alhazen' : 'experiment', slug);
}

/** Whether the selected mode takes task parameters (see ParameterChoices). */
function usesParameters() {
  return ParameterChoices.usesParameters($('mode').value, project()?.scripts || []);
}

/* ------------------------------------------------------------------ */
/* Training (workspace_training.js)                                    */
/* ------------------------------------------------------------------ */

/** The Training panel's controller, mounted once the page is up; null when
 *  its script did not load. */
let trainingPanel = null;
/** How many finished Training launches the panel's history has seen. */
let trainingRunsSeen = -1;

/** Whether the form is a Training launch, and the panel's choice. */
function isTraining() {
  return $('mode').value === 'training';
}

function trainingChoice() {
  return isTraining() && trainingPanel ? trainingPanel.selection() : null;
}

/** A Training launch that rehearses its stage (simulate mode; in a window
 * unless the Headless box is ticked). */
function rehearsing() {
  return !!trainingChoice()?.rehearse;
}

/** Whether the Headless box applies: a simulation, which is also what a
 * Training rehearsal is. Unticked, the session opens a window to watch. */
function takesHeadless(mode) {
  return mode === 'simulate' || (mode === 'training' && rehearsing());
}

/** The mode as the session will run: Training's rehearsal is a simulation. */
function effectiveMode() {
  return isTraining() && rehearsing() ? 'simulate' : $('mode').value;
}

/** Why a Training launch cannot go yet, or ''. */
function trainingProblem() {
  if (!isTraining()) return '';
  if (!trainingPanel) return 'The Training panel did not load; reload the page.';
  return trainingPanel.problem();
}

/** The modes that name a real subject in the chair: run, test, and Training
 *  (unless it is only rehearsing the stage). */
function namesSubject(mode) {
  return ['run', 'test'].includes(mode) || (mode === 'training' && !rehearsing());
}

/** Read the open experiment's training history (GET /api/training) for the
 *  Training panel: per stage, the sessions and the criterion's verdict. */
async function loadTraining(id) {
  const p = project();
  if (!trainingPanel || !p || p.id !== id || !(p.ladders || []).length) return;
  let answer;
  try {
    answer = await api(`/api/training?project=${encodeURIComponent(id)}`);
  } catch (e) {
    answer = {ladders: [], error: e.message};
  }
  if (selected !== id) return;
  trainingPanel.setHistory(answer);
}

/* ------------------------------------------------------------------ */
/* The launch form                                                     */
/* ------------------------------------------------------------------ */

/**
 * Will this launch open a PsychoPy window? true, false, or null when that
 * cannot be told yet (the rig has not been read).
 *
 * The rule, read from alhazen's modes (it is inferred there, so the page
 * only warns on it and never blocks a launch):
 *   demo, measure       always: both open alhazen's PsychoPy display
 *                       whatever the rig's display backend says
 *                       (modes/demo.py run_demo, modes/measure.py).
 *   test, run           when the rig's display backend is psychopy (the
 *                       model's default when the YAML does not say).
 *   simulate            the same, unless headless, which swaps the display
 *                       for the simulated one (modes/session.py rig_for_mode).
 *   movie, scripts      never known to: movie renders off screen, and a
 *                       script's needs are its own.
 */
function psychopyNeeded(mode, backend, headless) {
  if (mode === 'demo' || mode === 'measure') return true;
  if (mode === 'training') {
    // A rehearsal is a simulation, and needs a window unless it is headless.
    mode = rehearsing() ? 'simulate' : 'run';
  }
  if (!['test', 'run', 'simulate'].includes(mode)) return false;
  if (mode === 'simulate' && headless) return false;
  if (backend === undefined) return null;
  return backend === 'psychopy';
}

/**
 * The launch footer's warning when the selected launch needs PsychoPy and
 * the project's interpreter may not have it, else null.
 *
 * `psychopy_version` is what the interpreter probe found when the project
 * was registered (workspace.py INTERPRETER_PROBE): a version string, null
 * for "not importable there", and absent for a registration made before the
 * probe asked, which says nothing either way — so that case asks for a
 * re-registration rather than claiming PsychoPy is missing.
 */
function psychopyWarning(p, mode, backend, headless) {
  if (!p || psychopyNeeded(mode, backend, headless) !== true) return null;
  const opens = `${label(mode)} opens a PsychoPy window`;
  if (!('psychopy_version' in p)) {
    return `${opens}. Whether this project’s interpreter (${p.python}) has PsychoPy is `
      + 'unknown: it was registered before the dashboard checked. Re-register to check: '
      + 'Project settings → Save.';
  }
  if (p.psychopy_version !== null) return null;
  /* PsychoPy comes with alhazen from 3.8.15, so an interpreter without it was
   * built for an older alhazen or runs a Python PsychoPy does not install on.
   * The dashboard checks again each time it starts (Workspace.recheck_psychopy). */
  const which = p.alhazen_version ? ` with alhazen ${p.alhazen_version}` : '';
  return `${opens}, and this project’s interpreter (${p.python}${which}) has no PsychoPy, so `
    + 'the run will stop with an error. PsychoPy comes with alhazen from 3.8.15 (on Python '
    + `3.10 to 3.12): update that environment (${PSYCHOPY_INSTALL_UV} in a project that pins `
    + `alhazen 3.8.15 or later, or ${PSYCHOPY_INSTALL}), or choose another interpreter in `
    + 'Project settings.';
}

/**
 * The launch footer's warning when a Run launch is about to be refused
 * because the selected rig is a development rig (`real_data: false`), else
 * null. `name` is the rig as the summary names it, or null/undefined for a
 * rig that collects or has not been read. The server refuses the launch
 * itself, in the session's own words and naming the rigs that do collect;
 * this says so before the click.
 */
function developmentRigWarning(mode, name) {
  if (mode === 'training' && !rehearsing() && name) {
    return `${label('training')} drives a real subject, and ${name} is a development rig `
      + '(real_data: false): this launch will be refused before anything is written. Tick '
      + 'Rehearse to try the stage on this machine, or choose a config that collects (or set '
      + 'real_data: true in this one on the Rigs page) if the monkey works here.';
  }
  if (mode !== 'run' || !name) return null;
  return `${label('run')} records real data, and ${name} is a development rig `
    + '(real_data: false): this launch will be refused before anything is written. Use '
    + `${label('test')} or ${label('simulate')} to try the session on this machine, or choose a `
    + 'config that collects (or set real_data: true in this one on the Rigs page) if subjects '
    + 'are recorded here.';
}

/**
 * The launch button's state and the note under it. Disabled while a run is
 * active (one job at a time), while a launch is in flight, while parameters
 * are still loading (a launch then would silently use defaults for the
 * rest), when the project has no rig or its interpreter is missing, and
 * when run.py's task table could not be read: the server would refuse the
 * launch with the same message, so the page says so first.
 */
/**
 * The launch in one line, for the footer: the mode, the Task parameters
 * entry (when the mode takes parameters), the rig by its menu name, and the
 * subject and session (when the mode names one) — "Simulate · Main ·
 * alhazen/laptop · sub-s01 · ses 1". What the button will start, read before
 * pressing it; '' with no project.
 */
function launchSummary() {
  const p = project();
  if (!p) return '';
  const mode = $('mode').value;
  const parts = [label(mode)];
  if (usesParameters() && selectedSet()) parts.push(selectedSet().label);
  const training = trainingChoice();
  if (training) {
    parts.push(training.label);
    if (training.stage) parts.push(`stage ${training.stage.number} ${training.stage.title}`);
    if (training.rehearse) parts.push('rehearsal');
  }
  if (sessionRig) {
    const changed = RigEditorOr()?.settingChanges(sessionRig).length || 0;
    parts.push(changed ? `${sessionRig.machine.name} (${changed} changed)` : sessionRig.machine.name);
  }
  if (['run', 'test', 'simulate', 'training'].includes(mode)) {
    const subject = chosenSubject()?.code || $('subject').value.trim();
    if (subject) parts.push(`sub-${subject}`);
    parts.push(`ses ${$('session').value || 1}`);
  } else if (measureNeed() !== 'none') {
    const subject = chosenSubject()?.code || $('subject').value.trim();
    if (subject) parts.push(`sub-${subject}`);
  }
  if (['run', 'test', 'simulate', 'measure', 'training'].includes(mode) && chosenExperimenter()) {
    parts.push(`by ${chosenExperimenter().name}`);
  }
  return parts.join(' · ');
}

/* ------------------------------------------------------------------ */
/* The signal path (Rams + Signal, docs/design/rams-signal.md)         */
/* ------------------------------------------------------------------ */

/** The run above its form, left to right as a signal travels: the
 *  experiment, the rig config, its eye tracker, the subject (once one is
 *  chosen) and the mode, each a raised key with its lamp, joined by short
 *  wires and ending in the round Start (#launch). Built only from what the
 *  form already holds; each key takes the reader to the control that sets
 *  it. Lamps: live (green) healthy, warn (orange) needs a hand, bad (red) a
 *  fault, off (a ring) none or idle. */
function renderSignalPath() {
  const host = $('signal-nodes');
  if (!host) return;
  const p = project();
  if (!p) {
    host.replaceChildren();
    return;
  }
  const mode = $('mode').value;
  const running = state.active ? state.runs.find((r) => r.id === state.active) : null;
  let rigText;
  let rigLamp;
  if (sessionRig) {
    const changed = RigEditorOr()?.settingChanges(sessionRig).length || 0;
    rigText = (sessionRig.config?.name ?? sessionRig.machine.name)
      + (changed ? ` · ${changed} changed` : '');
    rigLamp = 'live';
  } else {
    rigText = rigChoices(p).length ? 'none loads' : 'none yet';
    rigLamp = 'warn';
  }
  const tracker = sessionRig?.current?.devices?.eyetracker;
  const trackerName = tracker && typeof tracker === 'object'
    ? String(tracker.backend || 'on') : 'none';
  const simulatedTracker = ['simulated', 'mouse', 'mouse_sim', 'none'].includes(trackerName);
  const subject = chosenSubject()?.code || $('subject').value.trim();
  const experimentLamp = !p.available ? 'bad' : (p.tasks_error ? 'warn' : 'live');
  const keys = [
    {key: 'Experiment', value: titleOf(p), mono: p.version ? `v${p.version}` : '',
      lamp: experimentLamp, page: 'general'},
    {key: 'Rig', value: rigText, lamp: rigLamp, target: 'rig-config'},
    {key: 'Eye tracker', value: trackerName, lamp: !sessionRig ? 'off'
      : (simulatedTracker ? 'off' : 'live'), target: 'rig-config'},
  ];
  if (subject) keys.push({key: 'Subject', value: subject, monoValue: true, target: 'subject-record'});
  keys.push({key: 'Mode', value: label(mode) || mode, target: 'mode',
    lamp: running?.project === p.id ? 'live' : null});
  const items = [];
  keys.forEach((k, index) => {
    if (index) {
      const wire = node('li', 'sp-wire');
      wire.setAttribute('aria-hidden', 'true');
      items.push(wire);
    }
    let control;
    if (k.page) {
      control = link('sp-node', '', p.id, k.page);
      control.title = `${k.key}: ${k.value} (open its General page)`;
    } else {
      control = node('button', 'sp-node');
      control.type = 'button';
      control.title = `${k.key}: ${k.value} (change it in the form)`;
      control.addEventListener('click', () => {
        const field = $(k.target);
        // A field the mode hides cannot take focus; the form says why.
        if (!field || field.disabled) return;
        field.scrollIntoView?.({block: 'center', behavior: 'smooth'});
        field.focus?.({preventScroll: true});
      });
    }
    control.dataset.key = k.key.toLowerCase().replace(/\s+/g, '-');
    const value = node('span', 'sp-value');
    if (k.lamp) value.append(node('span', `lamp ${k.lamp}`));
    value.append(node('span', k.monoValue ? 'sp-text mono' : 'sp-text', k.value));
    if (k.mono) value.append(node('span', 'sp-mono', k.mono));
    control.append(node('span', 'sp-key', k.key), value);
    const item = node('li', 'sp-item');
    item.append(control);
    items.push(item);
  });
  host.replaceChildren(...items);
}

/* ------------------------------------------------------------------ */
/* Who: the Run page's Subject and Experimenter menus                  */
/* ------------------------------------------------------------------ */

/** The registered subject chosen in the Subject menu, or null. */
function chosenSubject() {
  const id = $('subject-record').value;
  return id ? (people?.subjects || []).find((s) => s.id === id) || null : null;
}

/** The experimenter chosen in the Experimenter menu, or null. */
function chosenExperimenter() {
  const id = $('experimenter').value;
  return id ? (people?.experimenters || []).find((e) => e.id === id) || null : null;
}

/** "sub-007 · HD", or "sub-007 · no initials" for a record without them;
 *  its age and sex after them when the record has either ("sub-007 · HD ·
 *  27 y · Female"). */
function subjectLabel(s) {
  const facts = demographicsText(s);
  return `sub-${s.code} · ${s.initials || 'no initials'}${facts ? ` · ${facts}` : ''}`;
}

/** What the session will record of the chosen subject's age and sex, under
 *  the Subject menu: the values and the date the age was entered, a nudge
 *  when either is missing or the age is old, and where they go when the
 *  experiment's alhazen cannot write them into its session folders. */
function subjectFacts(p, record) {
  const box = $('subject-facts');
  box.replaceChildren();
  box.hidden = !record;
  if (!record) return;
  const add = (cls, text) => box.append(node('span', cls, text));
  // One group per fact: the value in the instrument's mono voice, then its
  // provenance in words.
  const fact = (value, note, warn) => {
    const group = node('span', 'facts-group');
    group.append(node('span', 'facts-value', value));
    if (note) group.append(node('span', warn ? 'facts-warn' : 'facts-note', note));
    box.append(group);
  };
  if (record.age == null) {
    fact('Age —', 'not recorded', true);
  } else if (record.age_recorded) {
    const days = (Date.now() - Date.parse(record.age_recorded)) / 86400000;
    fact(`Age ${record.age}`, days > AGE_CHECK_DAYS
      ? `entered ${record.age_recorded}, over a year ago: check it`
      : `entered ${record.age_recorded}`, days > AGE_CHECK_DAYS);
  } else {
    fact(`Age ${record.age}`, 'date entered not known');
  }
  fact(record.sex ? `Sex ${sexLabel(record.sex)}` : 'Sex —', record.sex ? '' : 'not recorded',
    !record.sex);
  if (record.age == null || !record.sex) {
    const both = record.age == null && !record.sex;
    add('facts-line', `Add ${both ? 'them' : 'it'} on the General page, or the session records `
      + `${both ? 'them' : 'it'} as not recorded.`);
  } else if (p.records_demographics === false) {
    add('facts-line', `${titleOf(p)}’s alhazen (${p.alhazen_version}) does not write age and `
      + 'sex into its session folders: they are kept with the launch only.');
  } else if (p.records_demographics == null) {
    add('facts-line', 'Whether this experiment’s alhazen records age and sex is not known: '
      + 'open Project settings and save to ask it.');
  }
}

/** An experimenter as the menus name them: their name, their initials when
 *  recorded, and the end of their id when two share a name, so two records
 *  are never shown as one person. */
function experimenterLabel(e, among) {
  const twin = among.some((o) => o.id !== e.id && o.name === e.name);
  let text = e.initials ? `${e.name} (${e.initials})` : e.name;
  if (twin) text += ` · ${e.id.slice(-4)}`;
  return text;
}

/** What Measure rig's ticked measurements need of the subject: 'required',
 *  'optional' or 'none' (MeasureChoice.subjectNeed); 'none' in other modes. */
function measureNeed() {
  if ($('mode').value !== 'measure' || !usesMeasurements()) return 'none';
  return MeasureChoice.subjectNeed(measureState);
}

/** Why a launch cannot go yet for want of who, or ''. A run or test subject
 *  chosen from the register needs the experimenter who runs it (the server
 *  asks the same); with none chosen, the typed fields must be open. A
 *  measurement of the subject in the chair needs the subject. */
function identityProblem() {
  const mode = $('mode').value;
  if (measureNeed() === 'required' && !chosenSubject() && !$('subject').value.trim()) {
    return 'A ticked measurement is of the subject in the chair: choose the subject.';
  }
  if (!namesSubject(mode) || people?.error) return '';
  if (chosenSubject() && !chosenExperimenter()) {
    return 'Choose the experimenter who runs this session.';
  }
  if (!chosenSubject() && !$('typed-identity').open) {
    return 'Choose the subject for this session, or type an unregistered one.';
  }
  return '';
}

/** Fill one menu, opening on `chosen` when it is still on offer and on its
 *  prompt otherwise — never on a value left from another experiment. */
function fillMenu(select, items, chosen) {
  options(select, items, chosen || '');
  if (!items.some(([value]) => value === chosen)) select.value = '';
}

/** Fill the Subject and Experimenter menus from the open experiment's
 *  people: its active subjects in their registry order, and the active
 *  experimenters assigned to it, keeping this experiment's own earlier
 *  choice. With no subject registered there is nothing to choose, and the
 *  typed fields open. */
function renderIdentity() {
  const p = project();
  if (!p) return;
  const choice = identityChoice[p.id] || {};
  const subjects = (people?.subjects || []).filter((s) => s.status === 'active');
  fillMenu($('subject-record'), [
    ['', subjects.length ? 'Choose a subject…' : 'No subjects registered yet'],
    ...subjects.map((s) => [s.id, subjectLabel(s)]),
  ], choice.subject);
  const assigned = (people?.assigned || [])
    .filter((e) => e.status === 'active' && e.assignment_status === 'active');
  fillMenu($('experimenter'), [
    ['', assigned.length ? 'Choose who runs it…' : 'No experimenters assigned yet'],
    ...assigned.map((e) => [e.id, experimenterLabel(e, assigned)]),
  ], choice.experimenter);
  if (!subjects.length) $('typed-identity').open = true;
  identityChanged();
}

/** After a change of who: remember it for this experiment, lock the typed
 *  fields while a record is chosen, set what is required, and say what the
 *  session will record. */
function identityChanged() {
  const p = project();
  if (!p) return;
  const mode = $('mode').value;
  const record = chosenSubject();
  const person = chosenExperimenter();
  // Kept only once this experiment's people are loaded: before that the
  // menus are empty, and an empty choice must not replace its real one.
  if (people) {
    identityChoice[p.id] = {subject: record?.id || '', experimenter: person?.id || ''};
    sessionStorage.setItem('alhazen-workspace-identity', JSON.stringify(identityChoice));
  }
  if (record) $('typed-identity').open = false;
  $('subject').disabled = !!record;
  $('initials').disabled = !!record;
  $('age').disabled = !!record;
  $('sex').disabled = !!record;
  subjectFacts(p, record);
  // The Training panel shows how the chosen subject has done at each stage.
  if (trainingPanel && isTraining()) {
    trainingPanel.render(p, record?.code || $('subject').value.trim());
  }
  const named = namesSubject(mode);
  const typedOpen = !!$('typed-identity').open;
  $('subject').required = (named || measureNeed() === 'required') && !record && typedOpen;
  $('initials').required = named && !record && typedOpen;
  $('experimenter').required = named && !!record;
  let help = '';
  if (people?.error) {
    help = `${people.error}. Type the subject below; no experimenter can be recorded.`;
  } else if (person && p.records_experimenter === false) {
    help = `${titleOf(p)}’s alhazen (${p.alhazen_version}) does not record the experimenter in `
      + 'its session folders: the workspace keeps it with the launch only. Update its alhazen '
      + 'to record it in session.json.';
  } else if (person && p.records_experimenter == null) {
    help = 'Whether this experiment’s alhazen records the experimenter is not known: open '
      + 'Project settings and save to ask it. Until then it is kept with the launch only.';
  }
  // Only a problem is said here; with nothing wrong the menus speak for themselves.
  $('identity-help').textContent = help;
  $('identity-help').hidden = !help;
  updateLaunch();
}

/** Load the open experiment's people for the Run page's menus. A registry
 *  that cannot be read leaves the typed fields to use, and says why. */
async function loadPeople(id) {
  const epoch = ++peopleEpoch;
  let answer;
  try {
    answer = await api(`/api/manage/people?project=${encodeURIComponent(id)}`);
  } catch (e) {
    answer = {error: e.message, subjects: [], experimenters: [], assigned: []};
  }
  if (epoch !== peopleEpoch || selected !== id) return;
  people = answer;
  renderIdentity();
}

/** The General page changed the people: redraw the menus from its answer. */
function peopleChanged(answer) {
  people = answer;
  renderIdentity();
}

/**
 * What a launch of the form as it stands would run: the project, mode, task,
 * Task parameters entry, rig, trial count, mode options, extra arguments,
 * measurements, calibration target and parameters. The Start button sends it
 * with who, the seed and the movie options added; the duration estimate
 * (workspace_duration.js) is asked about exactly it.
 */
function launchDraft() {
  const mode = $('mode').value;
  const isScript = project().scripts.some((s) => s.id === mode);
  const draft = {
    project: selected,
    mode,
    // The task the run is for, when the experiment declares several: the
    // one its Task parameters entry runs. A script takes none — the
    // server refuses one — so it is null there.
    task: isScript ? null : selectedTask(),
    // The Task parameters entry, by its label, for the history: the run's
    // task and folder keep the task's own name. None for a launch that
    // takes no parameters.
    parameter_set: !isScript && usesParameters() ? (selectedSet()?.label ?? null) : null,
    trials: Number($('trials').value),
    // Options are sent only for the mode that shows them: a hidden checkbox
    // keeps its state across mode changes and must not leak into a launch.
    headless: takesHeadless(mode) && $('headless').checked,
    mouse: mode === 'test' && $('mouse').checked,
    // For every mode and script alike; the server splits and checks them.
    extra_args: $('extra-args').value,
  };
  // Training: the ladder and the stage, and whether only to rehearse it. The
  // stage names its task and its parameters, so neither is sent.
  const training = trainingChoice();
  if (training) {
    draft.task = null;
    draft.parameter_set = null;
    draft.ladder = training.ladder;
    draft.stage = training.stage?.id ?? null;
    draft.rehearse = training.rehearse;
  }
  // Measure rig's ticked measurements, in run order; the server checks them.
  if (usesMeasurements()) draft.measurements = MeasureChoice.selection(measureState);
  const temporaryTarget = calibration?.project === selected && calibrationApplies()
    ? calibration.temporary : null;
  if (calibration?.project === selected && calibration.selected && calibrationApplies() && !temporaryTarget) {
    draft.calibration_preset = calibration.selected;
  }
  // The rig: this machine's, as the Rig section left it for this session
  // (its changes and event lines); the server records what differs.
  if (sessionRig) {
    if (mode !== 'measure') draft.rig_values = sessionRig.current;
    if (temporaryTarget) {
      draft.rig_values = structuredClone(sessionRig.current);
      draft.rig_values.devices.eyetracker.calibration_target = temporaryTarget.target;
    }
    draft.rig_config = sessionRig.config?.id ?? '';
  }
  if (usesParameters() && parameterValues !== null) {
    draft.parameters = parameterValues;
  }
  return draft;
}

/* The duration estimate's view of the form (workspace_duration.js): the
 * launch draft, or why there is none to ask about yet. */
function estimateDraft() {
  const p = project();
  if (!p || !p.available || !sessionRig || p.tasks_error) return null;
  if (usesParameters() && (loadingConfig || loadingSchema)) {
    return {waiting: 'Waiting for the task parameters…'};
  }
  return launchDraft();
}

/* Mounted once the page is up; null when its script did not load, and the
 * page then works as it did without it. */
let durationEstimate = null;

function updateLaunch() {
  $('launch-summary').textContent = launchSummary();
  if (durationEstimate) durationEstimate.update();
  const p = project();
  const waitingForParameters = usesParameters() && (loadingConfig || loadingSchema);
  $('task-settings').disabled = !usesParameters() || waitingForParameters || !p?.available;
  $('launch').disabled = !!state.active
    || !sessionRig
    || launching
    || waitingForParameters
    || !p?.available
    || !!p?.tasks_error
    || !!identityProblem()
    || !!trainingProblem()
    || (usesMeasurements() && !!MeasureChoice.problem(measureState));
  // The round Start at the end of the signal path holds one short word; what
  // it will do in full is its accessible name and tooltip.
  let word;
  let action;
  if (launching) [word, action] = ['Starting', 'Starting…'];
  else if (state.active) [word, action] = ['Running', 'A run is in progress'];
  else if (isTraining() && rehearsing()) [word, action] = ['Rehearse', 'Rehearse stage'];
  else [word, action] = ['Start', `Start ${label($('mode').value) || 'run'}`];
  $('launch').textContent = word;
  $('launch').title = action;
  $('launch').setAttribute('aria-label', action);
  renderSignalPath();
  renderSetupExtras();
  const mode = $('mode').value;
  const backend = p ? rigBackend[`${p.id}:${$('rig').value}`] : undefined;
  const headless = takesHeadless(mode) && $('headless').checked;
  const psychopy = psychopyWarning(p, mode, backend, headless);
  const development = developmentRigWarning(
    mode, p ? rigDevelopment[`${p.id}:${$('rig').value}`] : null,
  );
  let note;
  const noConfig = p && !rigChoices(p).length;
  const noUsable = p && !noConfig && !RigEditorOr()?.pickConfig(rigChoices(p), null);
  if (noConfig) {
    note = 'Add a rig config for this machine first, in the Rig section: every session here runs '
      + 'on one.';
  } else if (noUsable) {
    note = 'None of this machine’s rig configs loads; fix one on the Rigs page to launch.';
  } else if (p?.tasks_error) {
    // Before the active-run note: this one asks the reader to fix run.py,
    // which a finished run does not change.
    note = 'Nothing can be launched until run.py’s task table (TASKS) can be read: '
      + p.tasks_error;
  } else if (state.active) {
    note = 'One run at a time keeps the rig available to its active experiment.';
  } else if (identityProblem()) {
    note = identityProblem();
  } else if (trainingProblem()) {
    note = trainingProblem();
  } else if (usesMeasurements() && MeasureChoice.problem(measureState)) {
    note = MeasureChoice.problem(measureState);
  } else if (development) {
    // Before the PsychoPy warning: a launch refused for its rig never opens
    // a window, so the rig is the thing to change first.
    note = development;
  } else if (psychopy) {
    // Before the real-data reminder: a run that cannot open its window
    // records nothing, so the missing PsychoPy is the thing to fix first.
    note = psychopy;
  } else if (mode === 'run') {
    note = 'This mode records real subject data. Check the rig and subject ID before starting.';
  } else if (mode === 'training' && !rehearsing()) {
    note = 'Training drives the rig and pays juice on the stage’s success. Check the stage, the '
      + 'rig and the subject before starting.';
  } else {
    note = '';
  }
  $('launch-note').textContent = note;
  // Styled as a warning (workspace.css .launch-warning) only while the note
  // is the development-rig or the PsychoPy one; every other note is plain
  // help text.
  $('launch-note').classList.toggle(
    'launch-warning',
    !!note && (note === development || note === psychopy
      || noConfig || noUsable
      || note === identityProblem() || note === trainingProblem()),
  );
}

/** Whether this launch picks its measurements from a list: Measure rig, on
 *  a project whose alhazen lists them (an older one runs its fixed list). */
function usesMeasurements() {
  return $('mode').value === 'measure' && Array.isArray(project()?.measurements)
    && !!window.MeasureChoice;
}

/** Whether the project's alhazen answers Measure rig's prompts on the
 *  dashboard and takes parameters in advance (alhazen.cli.capabilities). */
function measureAnswersAvailable() {
  return (project()?.capabilities || []).includes('measure-answers');
}

/** Where Measure rig's prompts are answered and the parameters declared, per
 *  project: kept in localStorage so a reload keeps them. */
const MEASURE_OPTIONS_KEY = 'alhazen-workspace-measure-options:';
let measureOptions = null;
function measureOptionsFor(id) {
  if (!measureOptions || measureOptions.project !== id) {
    let saved = {};
    try { saved = JSON.parse(localStorage.getItem(MEASURE_OPTIONS_KEY + id) || '{}') || {}; } catch (e) { saved = {}; }
    measureOptions = {project: id, answers: saved.answers === 'dashboard' ? 'dashboard' : 'rig',
      values: saved.values && typeof saved.values === 'object' ? saved.values : {}};
  }
  return measureOptions;
}

function renderMeasureOptions() {
  const p = project();
  const box = $('measure-options');
  if (!box || !p || !usesMeasurements() || !measureState) return;
  MeasureChoice.renderOptions(box, measureState, measureOptionsFor(p.id), {
    available: measureAnswersAvailable(),
    idPrefix: 'mxo-run-',
    onChange: (next, {quiet} = {}) => {
      measureOptions = {project: p.id, answers: next.answers, values: next.values};
      localStorage.setItem(MEASURE_OPTIONS_KEY + p.id,
        JSON.stringify({answers: next.answers, values: next.values}));
      if (!quiet) renderMeasureOptions();
    },
  });
}

/** Draw the measurement list for the selected project, remembering the
 *  ticks per project (localStorage) so a reload keeps them. */
function renderMeasurements() {
  const p = project();
  if (!p || !usesMeasurements()) return;
  if (!measureState || measureState.project !== p.id) {
    // Kept as the keys joined by commas (a key never holds one); keys the
    // project no longer lists are dropped by create().
    const saved = (localStorage.getItem(MEASURE_KEY + p.id) || '').split(',').filter(Boolean);
    measureState = {project: p.id, ...MeasureChoice.create(p.measurements, saved)};
  }
  const help = p.measurements_error
    ? `A measurement provider failed to load, so its measurements are missing: ${p.measurements_error}`
    : '';
  $('measurements-help').classList.toggle('launch-warning', !!help);
  if (help) $('measurements-help').textContent = help;
  const config = sessionRig?.config || null;
  const kept = window.RigMeasure && config && measureKept?.config === config.id ? measureKept.view : null;
  MeasureChoice.renderChecklist($('measurement-list'), measureState, {
    rig: measureRig,
    note: measureNote,
    last: kept ? RigMeasure.lastFor(kept, {...config, sha256: sessionRig?.machine?.sha256},
      (s) => (s ? date(s) : '')) : {},
    onToggle: (key, on) => {
      const {state: next, note} = MeasureChoice.toggle(measureState, key, on);
      measureState = {project: p.id, ...next};
      measureNote = note;
      localStorage.setItem(MEASURE_KEY + p.id, MeasureChoice.selection(measureState).join(','));
      modeChanged();
    },
  });
  renderMeasureOptions();
  renderMeasureKept(config, kept);
  loadMeasureKept(config);
}

/** The line under the checklist: the measurements are kept with the rig
 *  config, when it was last measured, and the way to all of them on Rigs. */
function renderMeasureKept(config, kept) {
  const line = $('measurements-kept');
  if (!line) return;
  line.hidden = !config || !window.RigMeasure;
  if (line.hidden) return;
  const history = kept?.history || [];
  $('measurements-kept-text').textContent = `Kept with ${config.name}, with the measurements made on `
    + `it from the Rigs page. ${history.length ? `Last measured ${date(history[0].at)}.`
      : 'Not measured yet.'} `;
}

/** Read the chosen config's measurements once (again after 20 s), then
 *  redraw the checklist with them. */
async function loadMeasureKept(config) {
  if (!config || !window.RigMeasure) return;
  if (measureKept?.config === config.id && Date.now() - measureKept.at < 20000) return;
  measureKept = {config: config.id, view: measureKept?.config === config.id ? measureKept.view : null,
    at: Date.now()};
  try {
    const view = await api(`/api/machine-rigs/measurements?id=${encodeURIComponent(config.id)}`);
    if (measureKept?.config !== config.id) return;
    measureKept.view = view;
    renderMeasurements();
    // The Rig check and the rail light each part by its latest measurement.
    renderRigCheck();
    renderRigLamps();
  } catch (e) {
    // The checklist works without them; the Rigs page says why.
  }
}

/**
 * Show the controls that apply to the selected mode and hide the rest. A
 * hidden control is also disabled where the browser would otherwise still
 * validate it: a required field the reader cannot see would block submit.
 */
function modeChanged() {
  const mode = $('mode').value;
  const script = project()?.scripts.find((s) => s.id === mode);
  // Task parameters: not for measuring the rig, nor for a script without a
  // parameter-file flag. Disabling the fieldset takes its inputs — the file
  // menu in its heading among them — out of form validation as well as out
  // of view; the menu is also disabled by name, so no change of markup can
  // leave it choosable for a launch that sends no parameters.
  $('params-config').disabled = !usesParameters();
  $('task-parameters').hidden = !usesParameters();
  $('task-parameters').disabled = !usesParameters();
  // Measure rig's measurements, in Task parameters' place.
  $('measurements').hidden = !usesMeasurements();
  $('measurements').disabled = !usesMeasurements();
  renderMeasurements();
  // Training's ladder, in Task parameters' place too: a stage names its own.
  $('training-ladder-stage').hidden = mode !== 'training';
  $('training-ladder-stage').disabled = mode !== 'training';
  // Measuring the rig draws nothing random, so it takes no seed; nor does an
  // experiment's own script, which the launcher passes no seed to — a field
  // shown for either would promise something the launch does not do.
  const seedless = mode === 'measure' || !!script;
  $('seed-fields').hidden = seedless;
  $('seed').disabled = seedless;
  // What an empty seed field means depends on the mode, and the field says
  // so: a session draws a new seed each run and records it; demo and movie
  // use seed 0, as they do on the command line.
  if (DRAWS_SEED.includes(mode)) {
    $('seed').placeholder = 'new each run';
    $('seed-help').textContent = 'Leave the seed empty to draw a new one for every run: the '
      + 'session records the seed it drew (session.log, config_snapshot.yaml) and the history '
      + 'shows it. Type a seed only to repeat a session.';
  } else {
    $('seed').placeholder = '0';
    $('seed-help').textContent = 'Leave the seed empty for seed 0, as on the command line; '
      + 'type another for a different random draw of the stimulus.';
  }
  // Subject and session name the recorded data. A real or rehearsal session
  // must name its subject; a simulation may fall back to its own default.
  // Measure rig asks for a subject ID only when a ticked measurement is of
  // the subject in the chair (MeasureChoice.subjectNeed), and never for
  // initials or a session.
  const measureSubject = usesMeasurements() ? MeasureChoice.subjectNeed(measureState) : 'none';
  $('identity').hidden = !['run', 'test', 'simulate', 'training'].includes(mode)
    && measureSubject === 'none';
  for (const id of ['initials', 'session']) {
    const field = $(id).parentElement;
    if (field) field.hidden = mode === 'measure';
  }
  // Who runs it: for every session, and for Measure rig (who measured).
  $('experimenter-field').hidden = !['run', 'test', 'simulate', 'measure', 'training']
    .includes(mode);
  // The Subject & session stage goes with its fields: a mode that names
  // nobody (a preview, a movie) has no such stage, and the path renumbers.
  $('who-stage').hidden = $('identity').hidden && $('experimenter-field').hidden;
  // What is required follows the mode and the choice (identityChanged): a
  // typed subject and its initials for run and test, a subject ID for a
  // measurement of the subject in the chair, an experimenter with a
  // registered subject. The initials are checked again on submit, with the
  // command line's words, by checkInitials.
  identityChanged();
  // A Training rehearsal is a simulation, and takes its trial count.
  $('trials-field').hidden = !['test', 'simulate'].includes(effectiveMode());
  // Each option is shown for exactly the modes whose CLI accepts the flag.
  $('headless-field').hidden = !takesHeadless(mode);
  $('mouse-field').hidden = mode !== 'test';
  $('windowed-field').hidden = !['test', 'run', 'demo', 'measure', 'simulate', 'training']
    .includes(mode);
  $('movie-options').hidden = mode !== 'movie';
  renderLiveStreams();
  // A mode change may enable or disable the calibration preset.
  if (calibration) renderCalibration();
  // The Rig section: read again for another kind of launch or task, else
  // redrawn (Measure rig runs the machine's rig as saved, read only).
  maybeReloadRig();
  // Extra arguments are offered for every mode and script; only the words
  // change. A script's help lists the flags it declares, less the ones the
  // launcher sets itself, which are not offered for retyping. A mode's says
  // what the field is for: the runner's flags are the form's already, so
  // what goes here is a runner flag the form has no control for
  // (--curriculum) or, for an experiment that ships several tasks without
  // declaring a task table, its own --task; one with a table picks the task
  // through its Task parameters entry instead, so --task is not suggested. The placeholder
  // follows the help so it never shows a flag the help does not offer. The
  // server refuses a flag the form owns, by name (workspace.py).
  $('extra-label').textContent = script ? 'Extra script arguments' : 'Extra run.py arguments';
  if (script) {
    const managed = ['--out', '--rig', '--params', '--task-config', '--project'];
    const offered = script.flags.filter((f) => !managed.includes(f));
    $('extra-help').textContent = `Available flags: ${offered.join(', ') || 'none'}`;
    $('extra-args').placeholder = offered.length ? `e.g. ${offered[0]}` : '';
  } else if (tasks(project()).length) {
    $('extra-help').textContent = 'Passed to run.py after the launcher’s own flags: runner '
      + 'flags the form has no control for, e.g. --curriculum configs/shaping.yaml. '
      + 'The task is the one the Task parameters entry runs.';
    $('extra-args').placeholder = 'e.g. --curriculum configs/shaping.yaml';
  } else {
    $('extra-help').textContent = 'Passed to run.py after the launcher’s own flags — e.g. '
      + '--task mib-detect for an experiment that ships several tasks, or '
      + '--curriculum configs/shaping.yaml.';
    $('extra-args').placeholder = 'e.g. --task mib-detect';
  }
  updateLaunch();
}

/**
 * Switch the workspace to project `id`, on the view last used for it: name
 * it in the heading, fill the mode, task, rig and parameter-file menus, show
 * its most recent run, then load its schema, parameter file and rig in
 * parallel. Remembered in localStorage so a reload lands on the same one.
 */
async function chooseProject(id, nextView = null) {
  if (selected !== id) {
    // The people belong to the experiment being left: its menus go with
    // them until this one's are loaded (loadPeople).
    people = null;
    peopleEpoch += 1;
    fillMenu($('subject-record'), [['', 'Loading…']], '');
    fillMenu($('experimenter'), [['', 'Loading…']], '');
  }
  if (selected !== id) sessionRig = null;
  selected = id;
  localStorage.setItem('alhazen-workspace-project', id || '');
  // Every list belongs to the previous project: force each to redraw.
  projectSignature = '';
  historySignature = '';
  gallerySignature = '';
  const p = project();
  if (!p) return;
  // The heading: the experiment's title, then in small print its slug and
  // folder, and — loudly, under them — why a declared title is not shown.
  $('project-name').textContent = titleOf(p);
  $('project-slug').textContent = slugOf(p);
  $('project-path').textContent = p.path;
  $('title-error').textContent = p.title_error || '';
  $('title-error').hidden = !p.title_error;
  showView(nextView || rememberedView(id));
  // The modes and the experiment's scripts, sorted by name (byName), at the
  // owner's request (2026-10-06). The menu still opens where it did before
  // it was sorted: on the project's "Preview images" (the quickest look at
  // the stimulus) when it has one, else on Simulate.
  const preview = p.scripts.find((s) => s.label === 'Preview images');
  // Training only for an experiment that registers a ladder and whose
  // alhazen runs one (describe's `trains`).
  const offersTraining = !!p.trains && (p.ladders || []).length > 0;
  const modes = [
    ...Object.entries(MODES)
      // Measurements start on Settings → Rigs. Keep the label for past runs.
      .filter(([value]) => value !== 'measure')
      .filter(([value]) => value !== 'training' || offersTraining)
      .map(([value, [text]]) => [value, text]),
    ...p.scripts.map((s) => [s.id, s.label]),
  ].sort((a, b) => byName(a[1], b[1]));
  options($('mode'), modes, preview ? preview.id : 'simulate');
  // This machine's rig, by name (machineHeader); loadRig reads it below.
  machineHeader(p);
  // The Task parameters entries by name, each pairing a file with the task
  // it runs, opening on the default task's own file (presetMenu).
  presetMenu(p);
  // The server lists runs newest first, so the first match is the latest.
  runId = state.runs.find((r) => r.project === id)?.id || null;
  $('extra-args').value = '';
  $('parameter-search').value = '';
  if (trainingPanel) {
    trainingPanel.render(p, chosenSubject()?.code || $('subject').value.trim());
  }
  modeChanged();
  renderState();
  // Each of these checks that the project is still selected before it
  // writes; the reader may click another project while they load.
  await Promise.all([loadSchema(id), loadConfig(), loadRig(), loadPeople(id), loadTraining(id)]);
  await refreshRun();
}

/**
 * Fetch the parameter schema for project `id` — of the selected task when
 * the project declares tasks, of its one task otherwise (the server refuses
 * a task name for a project without a table, so none is sent). Dropdowns
 * need it, but a launch must not be blocked by its absence: on failure the
 * fields render from the current values alone and a notice says why. The
 * epoch drops the answer for a task that is no longer the selected one; the
 * `selected` check, the answer for a project that is not.
 */
async function loadSchema(id) {
  const epoch = ++schemaEpoch;
  parameterSchema = {};
  loadingSchema = true;
  updateLaunch();
  $('choices-notice').hidden = true;
  let query = `project=${encodeURIComponent(id)}`;
  const task = selectedTask();
  schemaTask = task;
  if (task !== null) query += `&task=${encodeURIComponent(task)}`;
  // A stale answer must not land on the current task's schema, nor end the
  // "loading" state of a newer request that is still in flight.
  const current = () => epoch === schemaEpoch && selected === id;
  try {
    const schema = await api(`/api/schema?${query}`);
    if (!current()) return;
    parameterSchema = schema;
  } catch (e) {
    if (!current()) return;
    showChoicesError(e.message);
  } finally {
    if (current()) {
      loadingSchema = false;
      updateLaunch();
    }
  }
}

/**
 * Say why the parameter choices could not be read, readably. The server's
 * message ends with the error the task's code raised, after a whole Python
 * traceback; the notice shows that last line and what it means here, and
 * keeps the full text folded in a <details> for whoever has to fix it.
 */
function showChoicesError(message) {
  const lines = message.split('\n').map((line) => line.trim()).filter(Boolean);
  const last = lines.at(-1) || 'Unknown error';
  // What still works: with a file, its values are shown without the
  // choice lists; without one there is nothing more to say.
  const rest = project()?.configs?.length
    ? ' The fields show the file’s values as they are; use the text editor for others.'
    : '';
  const sentence = node('p', '', `${last} — the dashboard cannot read this task’s parameter `
    + `choices.${rest}`);
  const notice = $('choices-notice');
  if (lines.length > 1) {
    const details = node('details');
    details.append(node('summary', '', 'Full error'), node('pre', '', message));
    notice.replaceChildren(sentence, details);
  } else {
    notice.replaceChildren(sentence);
  }
  notice.hidden = false;
}

/**
 * The reader picked another Task parameters entry: load its file, and — when
 * it runs another task than the schema on hand is for — that task's schema
 * with it, so the editor shows the new task's parameters with the new
 * task's choices. Each load drops its answer if the reader has moved on
 * again meanwhile.
 */
async function parameterSetChanged() {
  const p = project();
  describeSet(p);
  const loads = [loadConfig()];
  if (selectedTask() !== schemaTask) loads.push(loadSchema(p.id));
  await Promise.all(loads);
  // Another task: its event lines and carried settings (loadRig).
  maybeReloadRig();
}

/* The modes whose session opens a live monitor (workspace.py LIVE_STREAM_MODES). */
const LIVE_STREAM_MODES = ['run', 'test', 'simulate', 'training', 'measure'];

/** Whether this launch sends the Live monitor switches: a mode with a live
 *  monitor, a rig with it on, and an alhazen that takes the flags. */
function sendsLiveStreams() {
  const p = project();
  if (!p || !p.live_streams) return false;
  if (!LIVE_STREAM_MODES.includes($('mode').value)) return false;
  return rigMonitor[`${p.id}:${$('rig').value}`] === true;
}

function renderLiveStreams() {
  $('live-streams-field').hidden = !sendsLiveStreams();
}

/** workspace_rig.js's RigEditor, or null when that script did not load (the
 *  page then shows the rig's summary and launches it unchanged). */
function RigEditorOr() {
  return typeof RigEditor === 'undefined' ? null : RigEditor;
}

/** The task whose events and carried settings the Rig section starts from,
 *  and the kind of launch: a session, a measurement or a script. Read again
 *  only when this changes (maybeReloadRig). */
function rigKey() {
  const mode = $('mode').value;
  const p = project();
  const isScript = !!p?.scripts.some((s) => s.id === mode);
  let task = null;
  if (mode === 'training') task = trainingChoice()?.stage?.task ?? null;
  else if (!isScript && mode !== 'measure') task = selectedTask();
  const kind = mode === 'measure' ? 'measure' : (isScript ? 'script' : 'session');
  const sent = isScript ? mode : (kind === 'measure' ? 'measure' : mode);
  return {task, mode: sent, text: `${p?.id}|${kind}|${task ?? ''}`};
}

/**
 * Read the chosen rig config for the open experiment (GET /api/session-rig
 * with config=<id>): the config's settings, what a session of the chosen
 * task starts from (the event lines and settings carried from its last
 * session on this config), and the task's events. Until the machine has a
 * config, the add-a-config card stands in for the whole section. The
 * person's own changes to the settings are kept across a change of task or
 * mode (RigEditor.carryChanges), but not across a change of config: the
 * settings start over for the new one, which is said. The epoch drops a
 * stale answer.
 */
async function loadRig() {
  const epoch = ++rigEpoch;
  const p = project();
  if (!p) return;
  const editor = RigEditorOr();
  let choices = rigChoices(p);
  loadedRigSignature = rigSignature(p);
  if (!choices.length) {
    machineHeader(p, choices, null);
    sessionRig = null;
    $('rig-summary').hidden = true;
    $('rig-setup').hidden = false;
    setCalibrationRig(p, {});
    measureRig = null;
    updateLaunch();
    if (editor) {
      await editor.createForm($('rig-setup'), {
        node, api, configs: [], first: true,
        onDone: async (rigs) => {
          rigConfigChoice = rigs.created || null;
          await refresh();
          await loadRig();
        },
      });
    } else {
      $('rig-setup').replaceChildren(node('p', 'help', 'This machine has no rig config yet: add one '
        + 'on the Rigs page.'));
    }
    return;
  }
  $('rig-setup').hidden = true;
  $('rig-setup').replaceChildren();
  const chosen = editor ? editor.pickConfig(choices, rigConfigChoice)
    : (choices.find((c) => c.default && !c.problem) || choices.find((c) => !c.problem) || null);
  machineHeader(p, choices, chosen?.id ?? null);
  if (!chosen) {
    // Every config fails to load: listed, none chosen, nothing to launch.
    sessionRig = null;
    $('rig-summary').hidden = true;
    $('rig-note').textContent = 'None of this machine’s rig configs loads, so no session can '
      + 'start. Fix one on the Rigs page.';
    $('rig-note').hidden = false;
    setCalibrationRig(p, {});
    measureRig = null;
    updateLaunch();
    return;
  }
  $('rig-summary').hidden = false;
  if (!sessionRig) $('rig-summary').textContent = 'Reading the rig config…';
  const key = rigKey();
  const query = new URLSearchParams({project: p.id, mode: key.mode, config: chosen.id});
  if (key.task) query.set('task', key.task);
  const data = await api(`/api/session-rig?${query}`);
  if (epoch !== rigEpoch) return;
  const config = data.config || {id: chosen.id, name: chosen.name};
  if (Array.isArray(data.configs)) {
    choices = data.configs;
    machineHeader(p, choices, config.id);
  }
  const next = {
    project: p.id,
    key: key.text,
    config,
    machine: {...data.machine, id: config.id, name: data.machine?.name ?? config.name},
    prefill: data.values,
    current: JSON.parse(JSON.stringify(data.values)),
    events: data.events ?? null,
    taskEvents: data.task_events ?? null,
    source: data.events_source ?? null,
    dropped: data.dropped || [],
    rewardCalibration: data.reward_calibration ?? null,
    calibrationCatalog: data.calibration_presets,
  };
  let leftBehind = null;
  if (editor && sessionRig && sessionRig.project === p.id) {
    if (sessionRig.config?.id === config.id && sessionRig.machine.sha256 === next.machine.sha256) {
      editor.carryChanges(sessionRig, next);
      next.temporary = sessionRig.temporary;
    } else if (sessionRig.config?.id !== config.id) {
      const dropped = editor.settingChanges(sessionRig).length;
      if (dropped) leftBehind = {count: dropped, from: sessionRig.config?.name ?? sessionRig.machine.name};
    }
  }
  sessionRig = next;
  // The Live monitor switches start where this rig was last launched from
  // here, else at its own live_monitor settings (server: _live_stream_defaults).
  const streams = data.live_streams || { gaze_traces: true, camera: true };
  $('launch-gaze-traces').checked = streams.gaze_traces !== false;
  $('launch-eye-camera').checked = streams.camera !== false;
  // Why a remembered choice was not used (an unreadable memory): said under
  // the switches, which then start from the rig.
  $('live-streams-help').textContent = streams.problem
    ? 'Started from the rig: ' + streams.problem + '.' : '';
  $('live-streams-help').hidden = !streams.problem;
  setCalibrationRig(p, sessionRig.current, data.calibration_presets);
  measureRig = sessionRig.current;
  renderMeasurements();
  if (editor && rigSchema === null) loadRigSchema();
  renderRig();
  if (leftBehind) {
    $('rig-note').textContent = `The ${leftBehind.count} setting${leftBehind.count === 1 ? '' : 's'} `
      + `changed for this session on ${leftBehind.from} ${leftBehind.count === 1 ? 'was' : 'were'} left `
      + `behind: the settings start over from ${config.name}.`;
    $('rig-note').hidden = false;
  }
}

/** Choose another of this machine's configs for this session: remembered,
 *  put in the address (?rig=<name>, so a reload keeps it), and read. */
function chooseRigConfig() {
  const id = $('rig-config').value;
  if (!id) return;
  rigConfigChoice = id;
  if (calibration) calibration.temporary = null;
  const choice = rigChoices(project()).find((c) => c.id === id);
  const query = new URLSearchParams(location.search || '');
  query.set('rig', choice?.name || id);
  history.replaceState(null, '', `${location.pathname}?${query}`);
  return loadRig();
}

/* Why the rig settings' choices could not be read, said under them; null. */
let rigSchemaError = null;

/** RigConfig's schema, once, for the settings' choices. The fields work
 *  without it (a free-text field where a menu would be), so a failure does
 *  not stop a launch: it is said under the settings, and asked again when
 *  the Rig section is next read. */
async function loadRigSchema() {
  rigSchema = false;
  try {
    rigSchema = await api('/api/machine-rig/schema');
    rigSchemaError = null;
  } catch (e) {
    rigSchema = null;
    rigSchemaError = e.message;
  }
  if (sessionRig) renderRig();
}

/** Read the Rig section again when the task or the kind of launch changed,
 *  else only redraw it (a mode change can make it read only). */
function maybeReloadRig() {
  if (!sessionRig || sessionRig.project !== selected) return;
  if (sessionRig.key !== rigKey().text) guard(loadRig)();
  else renderRig();
}

/**
 * Draw the Rig section from `sessionRig`: the summary of the rig as this
 * session will run it, the Event lines, and the settings with what the
 * session changed. `fields` false redraws all but the settings, for an edit
 * still being typed (a redraw would take the field from under the cursor).
 */
function renderRig({fields = true} = {}) {
  const p = project();
  if (!p || !sessionRig) return;
  describeRig(p, sessionRig);
  const editor = RigEditorOr();
  $('rig-machine-edit').disabled = !editor || sessionRig.config?.id !== $('rig-config').value;
  const draft = configDraft?.kind === 'rig' ? configDraft.rig : null;
  if (!draft || !editor) return updateLaunch();
  const mode = $('mode').value;
  const measuring = mode === 'measure';
  const isScript = p.scripts.some((s) => s.id === mode);
  $('rig-events-wrap').hidden = measuring || isScript;
  if (!$('rig-events-wrap').hidden && fields) {
    editor.renderEvents($('rig-events'), draft, {node, onChange: rigChanged});
  }
  if (fields) {
    editor.renderFields($('rig-fields'), draft, {
      node, schema: rigSchema || null, query: $('rig-search').value,
      onChange: rigChanged,
    });
  }
  $('rig-reset-all').disabled = editor.same(draft.current, draft.prefill);
  $('rig-edit-help').textContent = measuring
    ? 'Measure rig uses the saved config and stores its measurements with it.'
    : 'Event lines and tracker settings shown above are specific to this run.';
  if (rigSchemaError) {
    $('rig-edit-help').textContent += ` The settings’ choices could not be read (${rigSchemaError}), `
      + 'so every value is typed.';
  }
  updateLaunch();
}

/** An edit in the Rig section: redraw it (quietly while a field is typed in). */
function rigChanged(options = {}) {
  renderRig({fields: !options.quiet});
}

/**
 * The summary under the Rig heading, of the rig as this session will run
 * it — this machine's rig with the session's changes: its screen, display,
 * live monitor, reward line, and whether it collects real data. Also kept
 * for the rest of the page: whether a live monitor is coming, the display
 * backend (the PsychoPy warning) and whether it is a development rig.
 */
function describeRig(p, rigState) {
  const rig = rigState.current;
  const value = $('rig').value;
  const m = rig.monitor || {};
  // The live monitor is opt-in (LiveMonitorConfig.enabled defaults to false),
  // so a rig without the block, or without the key, has it off. `dashboard:`
  // is the same section as alhazen spelled it before 1.9, which a project on
  // an older alhazen may still read.
  const monitorOn = rig.live_monitor?.enabled === true || rig.dashboard?.enabled === true;
  rigMonitor[`${p.id}:${value}`] = monitorOn;
  renderLiveStreams();
  // The display backend, for the launch footer's PsychoPy warning. A rig
  // that does not say gets the model's default (DisplayConfig.backend).
  rigBackend[`${p.id}:${value}`] = rig.display?.backend || 'psychopy';
  // Whether real data may be collected on it: only an explicit false makes a
  // development rig (the model's default is true).
  const development = rig.real_data === false;
  const name = `the rig config ${rigState.config?.name ?? rigState.machine.name}`;
  rigDevelopment[`${p.id}:${value}`] = development ? name : null;
  const editor = RigEditorOr();
  const changed = editor ? editor.settingChanges(rigState).length : 0;
  const origin = [rigState.machine.name, changed ? `${changed} changed for this session` : 'as saved'];
  const facts = [
    ['Screen', [`${m.width_px ?? '?'} × ${m.height_px ?? '?'} px`, `${m.refresh_rate_hz ?? '?'} Hz`]],
    ['Size', [`${m.width_cm ?? '?'} cm wide`, `${m.distance_cm ?? '?'} cm away`]],
    ['Display', [rig.display?.backend || 'default display']],
    ['Live monitor', [monitorOn ? 'on' : 'off']],
    // Shown only for a development rig: every other rig collects, and a line
    // saying so on each would be noise.
    ...(development ? [['Real data', ['refused', 'a development rig (real_data: false)']]] : []),
    ...rewardFact(rig.devices?.reward, rigState.rewardCalibration),
    ['Rig', origin],
  ];
  rigFacts(facts);
  if (rigState.machine.problem) {
    $('rig-note').textContent = `${rigState.config?.name ?? 'This rig config'} does not load: ${rigState.machine.problem}`;
    $('rig-note').hidden = false;
  }
}

/* ------------------------------------------------------------------ */
/* Calibration target                                                  */
/* ------------------------------------------------------------------ */

function setCalibrationRig(p, rig, catalog = null) {
  if (!CalibrationChoice.drawsTarget(rig)) {
    calibration = null;
  } else {
    const offer = p.calibration_targets || null;
    const presets = catalog?.presets || {};
    const previous = calibration?.project === p.id ? calibration.selected : '';
    calibration = {
      project: p.id,
      pictures: offer?.images || [],
      monitor: rig.monitor || {},
      rig: offer ? CalibrationChoice.fromRig(rig, offer.defaults) : null,
      catalog,
      presets,
      selected: Object.hasOwn(presets, previous) ? previous : '',
      temporary: calibration?.project === p.id ? calibration.temporary : null,
    };
  }
  renderCalibration();
}

/** The page clock, in seconds, for the preview's pulse. */
function pageSeconds() {
  return (typeof performance !== 'undefined' ? performance.now() : Date.now()) / 1000;
}

/** Whether the calibration choice applies to the launch the form describes:
 *  run or test, on the rig's own tracker (not Mouse as gaze). */
function calibrationApplies() {
  const mode = $('mode').value;
  return CalibrationChoice.CALIBRATING_MODES.includes(mode)
    && !(mode === 'test' && $('mouse').checked)
    && !(mode === 'training' && rehearsing());
}

function pictureUrl(p, name) {
  return `/calibration-picture?project=${encodeURIComponent(p.id)}`
    + `&name=${encodeURIComponent(name)}&token=${encodeURIComponent(token)}`;
}

function renderCalibration() {
  const section = $('calibration');
  const p = project();
  stopCalibrationPreview();
  if (!calibration || !p) {
    section.hidden = true;
    updateLaunch();
    return;
  }
  section.hidden = false;
  const help = $('calibration-help');
  const {catalog, presets, selected, rig} = calibration;
  $('calibration-controls').hidden = !rig;
  const current = calibration.temporary?.preview ?? (selected ? presets[selected].target : rig);
  const menu = $('calibration-preset');
  const options = [['', 'Use rig default'], ...Object.entries(presets)
    .map(([name, preset]) => [name, preset.label])];
  menu.replaceChildren(...options.map(([value, label]) => {
    const option = node('option', '', label);
    option.value = value;
    return option;
  }));
  menu.value = selected;
  const applies = calibrationApplies();
  menu.disabled = !applies || (options.length === 1 && !calibration.temporary);
  if (calibration.temporary) {
    const temp = node('option', '', 'Edited for this run');
    temp.value = '@temporary';
    temp.disabled = true;
    menu.append(temp);
    menu.value = temp.value;
  }
  $('calibration-settings').disabled = !applies || !catalog || !!catalog.error;
  if (current) renderCalibrationPreview(p, current);
  let text = '';
  if (!catalog) {
    text = 'To use presets, update the project’s Alhazen, then open Project settings and save.';
  } else if (catalog.error) {
    text = catalog.error;
  } else if (!applies) {
    text = $('mode').value === 'test'
      && $('mouse').checked ? 'Mouse as gaze replaces the eye tracker.'
        : 'Presets apply to runs, tests and training sessions that calibrate the rig’s tracker.';
  } else if (calibration.temporary) {
    text = 'Using edits for this run.';
  }
  help.textContent = text;
  help.hidden = !text;
  help.classList.toggle('launch-warning', !!catalog?.error);
  updateLaunch();
}

function renderCalibrationEditor(target) {
  const host = $('calibration-edit');
  host.replaceChildren();
  function field(group, settings, key, caption, schema = {}) {
    const row = node('div', 'parameter-row');
    const label = node('label', '', caption);
    label.htmlFor = `calibration-setting-${key}`;
    const input = SettingsValue.render(settings[key], schema, {
      node, label: caption, id: label.htmlFor, onInput: (value) => {
        settings[key] = value;
        showApplicableFields();
      },
    });
    row.append(label, input);
    group.append(row);
  }
  const dot = node('div', 'calibration-settings-group');
  const pictures = node('div', 'calibration-settings-group');
  const pulse = node('div', 'calibration-settings-group');
  function showApplicableFields() {
    dot.hidden = target.appearance !== 'standard';
    pictures.hidden = !dot.hidden;
    pulse.hidden = target.motion !== 'pulse';
    for (const group of [dot, pictures, pulse]) {
      for (const tag of ['input', 'select', 'textarea', 'button']) {
        for (const control of group.querySelectorAll(tag)) control.disabled = group.hidden;
      }
    }
  }
  field(host, target, 'appearance', 'Appearance', {
    enum: ['standard', 'images', 'random_images'],
  });
  field(dot, target, 'dot_size_px', 'Dot diameter (px)');
  field(dot, target, 'dot_color', 'Dot color', {pattern: '^#[0-9a-fA-F]{6}$'});
  field(pictures, target, 'images', 'Pictures', {items: {enum: calibration.pictures}});
  field(pictures, target, 'image_size_dva', 'Picture size (degrees)');
  host.append(dot, pictures);
  field(host, target, 'motion', 'Motion', {enum: ['still', 'pulse']});
  field(pulse, target.pulse, 'rate_hz', 'Pulse rate (Hz)');
  field(pulse, target.pulse, 'min_scale', 'Minimum scale');
  field(pulse, target.pulse, 'max_scale', 'Maximum scale');
  host.append(pulse);
  showApplicableFields();
}

/** Whether the browser asks for less motion: the preview then stands still
 *  (the run itself pulses as configured; it is the experiment's choice). */
function reducedMotion() {
  return typeof matchMedia === 'function'
    && matchMedia('(prefers-reduced-motion: reduce)').matches;
}

/**
 * The preview: the target on a mid-grey patch, at the rig's own pixel size
 * where it fits (scaled down, and said so, where it does not), pulsing at
 * the configured rate with the same formula the rig uses. A random choice
 * shows its pictures in turn. It shows the look and the motion, nothing
 * about how well a calibration will fit.
 */
function renderCalibrationPreview(p, current) {
  const stage = $('calibration-stage');
  const STAGE_PX = 132;
  const still = CalibrationChoice.stillPx(current, calibration.monitor);
  const largest = still === null ? null
    : still * (current.motion === 'pulse' ? current.pulse.max_scale : 1);
  const fit = largest ? Math.min(1, STAGE_PX / largest) : 1;
  const pool = current.appearance === 'standard' ? []
    : (current.images.length ? current.images : calibration.pictures);
  const target = current.appearance === 'standard'
    ? node('span', 'standard-target')
    : node('img', 'picture-target');
  if (current.appearance === 'standard') {
    target.style.backgroundImage = 'radial-gradient(circle closest-side, '
      + `transparent 0 33.3%, ${current.dot_color} 34% 100%)`;
  } else {
    target.alt = '';
    if (pool.length) target.src = pictureUrl(p, pool[0]);
  }
  stage.replaceChildren(target);
  const base = (still ?? 24) * fit;
  const size = (scale) => {
    target.style.width = `${base * scale}px`;
    target.style.height = `${base * scale}px`;
  };
  const motionNote = current.motion === 'pulse'
    ? ` · pulses ${current.pulse.min_scale}–${current.pulse.max_scale}× at ${current.pulse.rate_hz} Hz`
    : ' · still';
  const sizeNote = still === null
    ? 'size unknown: the rig gives no monitor geometry'
    : current.appearance === 'standard'
      ? `${still} px across on the rig`
      : `${current.image_size_dva}° ≈ ${Math.round(still)} px on this rig`;
  const reduced = current.motion === 'pulse' && reducedMotion();
  $('calibration-caption').textContent = `${sizeNote}${motionNote}`
    + (fit < 1 ? ` · shown at ${Math.round(fit * 100)}%` : '')
    + (reduced ? ' · preview still (reduced motion)' : '')
    + '. A preview of the look only, not of calibration accuracy.';
  size(current.motion === 'pulse' ? current.pulse.min_scale : 1);
  const animate = !reducedMotion() && typeof requestAnimationFrame === 'function'
    && (current.motion === 'pulse' || pool.length > 1);
  if (!animate) return;
  const started = pageSeconds();
  const step = () => {
    const elapsed = pageSeconds() - started;
    if (current.motion === 'pulse') size(CalibrationChoice.pulseScale(elapsed, current.pulse));
    if (pool.length > 1) {
      // A new picture each pulse cycle (or each second and a half when
      // still), as a calibration shows a new one at each target.
      const period = current.motion === 'pulse' ? 1 / current.pulse.rate_hz : 1.5;
      const name = pool[Math.floor(elapsed / period) % pool.length];
      const url = pictureUrl(p, name);
      if (target.getAttribute('src') !== url) target.src = url;
    }
    calibrationFrame = requestAnimationFrame(step);
  };
  calibrationFrame = requestAnimationFrame(step);
}

function stopCalibrationPreview() {
  if (calibrationFrame !== null && typeof cancelAnimationFrame === 'function') {
    cancelAnimationFrame(calibrationFrame);
  }
  calibrationFrame = null;
}

/**
 * Load the selected parameter file into the editor. The launch button is
 * disabled until it lands: a run started meanwhile would use the task's
 * defaults for everything not yet loaded, silently. A project with no
 * parameter file (an empty path) loads nothing and leaves `values` null.
 */
async function loadConfig() {
  const epoch = ++configEpoch;
  const path = selectedParams();
  const p = project();
  loadingConfig = true;
  updateLaunch();
  parameterValues = null;
  parameterStamp = null;
  parametersEdited = false;
  try {
    if (path) {
      const query = `project=${encodeURIComponent(p.id)}&path=${encodeURIComponent(path)}`;
      const data = await api(`/api/config?${query}`);
      if (epoch !== configEpoch) return;
      parameterValues = data.values;
      parameterStamp = data.sha256;
    }
    loadingConfig = false;
    describeSet(p);
  } finally {
    // A failed config load must not enable a launch with unintended defaults.
    if (epoch === configEpoch) updateLaunch();
  }
}

/* ------------------------------------------------------------------ */
/* The parameter editor                                                */
/* ------------------------------------------------------------------ */

/**
 * What the editor says when there are no values to edit, so a launch sends
 * no parameters: for a task of a table whose entry names no file (or one the
 * project lacks), that it runs on its code's defaults; for a project with
 * no file at all, the same; and when a file is chosen but its text was
 * emptied in the text editor, that the launch now sends nothing.
 */
function noValuesHint(p) {
  const set = selectedSet();
  if (set?.task && !set.params) {
    if (set.missing) {
      return `run.py names ${set.missing} as ${set.task}’s parameter file, but the project `
        + 'has no such file. A launch sends no parameters, and run.py will look for that '
        + 'file itself; choose another entry above, or fix run.py.';
    }
    return `${set.label} has no parameter file: ${set.task} runs on the defaults in its code, `
      + 'and launches without --params.';
  }
  if (!p?.configs?.length) {
    return 'No task parameter files in configs/ (task*.yaml or params*.yaml). The task runs on '
      + 'the defaults written in its code, and launches without --params.';
  }
  return 'The text editor was left empty, so a launch sends no parameters and the task runs '
    + 'on the defaults written in its code. Choose a file above to start from its values.';
}

/** Write one edited value into `values` at `path` (an array of keys). */
function setValue(path, value) {
  let parent = values;
  for (const key of path.slice(0, -1)) parent = parent[key];
  parent[path.at(-1)] = value;
}

/**
 * Draw the parameter editor: the two tab buttons' pressed state, which of
 * the fields list and the text area is visible, and — for the fields
 * editor — one row per leaf value in `values`, with nested mappings
 * flattened into "group / key" labels, grouped under the Stimulus, Timing,
 * Session and Other headings (ParameterSections says which; a heading with
 * no rows is left out). Within a heading, rows keep the file's order, and
 * controls are numbered in the file's order whatever heading they land
 * under. Every row writes straight into `values` on change, so a launch
 * sends exactly what is on screen.
 */
function renderEditor() {
  $('fields-tab').setAttribute('aria-pressed', String(editor === 'fields'));
  $('yaml-tab').setAttribute('aria-pressed', String(editor === 'yaml'));
  $('parameter-fields').hidden = editor !== 'fields';
  // Nothing to search while there are no values (a project without files).
  $('parameter-search').hidden = editor !== 'fields' || values === null;
  $('parameter-yaml').hidden = editor !== 'yaml';
  if (editor !== 'fields') {
    $('parameter-fields').replaceChildren();
    return;
  }
  const host = $('parameter-fields');
  host.replaceChildren();
  if (values === null) {
    // No values to edit: a task that runs without a file, a project with
    // no parameter file at all, or a text editor emptied and switched back
    // (while a file loads, loadConfig shows "Loading parameters…" instead).
    // Either way a launch now sends no parameters, and the reader is told
    // what runs instead (noValuesHint).
    host.append(node('p', 'help', noValuesHint(project())));
    return;
  }
  // Controls are numbered param-0, param-1, … in the file's order, and each
  // label points at its control by that id.
  let number = 0;
  const buckets = new Map(ParameterSections.ORDER.map((name) => [name, []]));
  function place(row, path) {
    const where = ParameterSections.of(parameterSchema, path);
    row.dataset.section = where.section;
    buckets.get(where.section).push(row);
  }
  function addFields(object, prefix = []) {
    for (const [key, value] of Object.entries(object)) {
      const path = [...prefix, key];
      // A nested mapping is a group: recurse, and its rows carry the group
      // path in small print. Arrays are values (edited as JSON), not groups.
      if (value !== null && typeof value === 'object' && !Array.isArray(value)) {
        addFields(value, path);
        continue;
      }
      const row = node('div', 'parameter-row');
      // The search box filters rows on this lower-cased dotted path.
      row.dataset.key = path.join('.').toLowerCase();
      // A Duration's one value ({ms} or {frames}) is labelled by the
      // duration it is, its unit beside: "fixation hold (ms)", not "ms"
      // under "fixation_hold".
      const unit = prefix.length && (key === 'ms' || key === 'frames');
      const named = unit ? prefix.at(-1) : key;
      const group = unit ? prefix.slice(0, -1) : prefix;
      const lab = node('label', '', named.replaceAll('_', ' ') + (unit ? ` (${key})` : ''));
      lab.htmlFor = `param-${number++}`;
      if (group.length) lab.append(node('small', '', group.join(' / ')));
      const schema = ParameterChoices.field(parameterSchema, path);
      const choice = key.endsWith('_key') && typeof value === 'string'
        ? ParameterChoices.describe(parameterSchema, path, value)?.choices : undefined;
      row.append(lab, SettingsValue.render(value, schema, {
        node, root: parameterSchema, label: lab.textContent, id: lab.htmlFor,
        choices: choice, onInput: (next) => setValue(path, next),
      }));
      place(row, path);
    }
  }
  addFields(values);
  for (const [name, rows] of buckets) {
    if (!rows.length) continue;
    const section = node('section', 'parameter-section');
    section.dataset.section = name;
    const heading = node('h4', 'parameter-section-title');
    heading.id = `parameter-section-${name}`;
    section.setAttribute('aria-labelledby', heading.id);
    heading.append(
      node('span', 'parameter-section-name', ParameterSections.LABELS[name]),
      node('span', 'parameter-section-count', String(rows.length)),
    );
    section.append(heading, ...rows);
    host.append(section);
  }
  filterParameters();
}

/** Hide the rows whose dotted path does not contain the search text, and
 *  each heading left with no row; a heading's count is its rows shown. A
 *  space in the query stands for an underscore, as the labels show them. */
function filterParameters() {
  const query = $('parameter-search').value.toLowerCase().replaceAll(' ', '_');
  for (const section of $('parameter-fields').children) {
    if (!section.dataset.section) continue;
    let shown = 0;
    for (const row of section.children) {
      if (!row.dataset.key) continue;
      row.hidden = !row.dataset.key.includes(query);
      if (!row.hidden) shown += 1;
    }
    section.hidden = shown === 0;
    const count = section.querySelector('.parameter-section-count');
    if (count) count.textContent = String(shown);
  }
}

/**
 * Move between the fields editor and the text editor. Fields → text writes
 * the current values out as JSON (which is valid YAML), after the form's
 * own validation so a half-typed number is not serialised. Text → fields
 * asks the server to parse the text, so the reader sees the same YAML
 * errors a launch would raise rather than a browser-side approximation.
 */
async function switchEditor(next) {
  if (editor === next) return;
  if (next === 'yaml') {
    if (!$('config-form').reportValidity()) return;
    $('parameter-yaml').value = values === null ? '' : JSON.stringify(values, null, 2);
  } else {
    const text = $('parameter-yaml').value;
    const draft = configDraft;
    const parsed = text.trim() ? (await api('/api/parameters', {text})).values : {};
    if (draft !== configDraft) return;
    values = parsed;
  }
  editor = next;
  renderEditor();
}

function configError(message = '') {
  const notice = $('config-save-error');
  notice.hidden = !message;
  notice.textContent = message;
}

async function openConfig(kind) {
  if (configDraft) return;
  const draft = {kind, project: selected};
  let name;
  let canUpdate;
  let canUse = true;
  if (kind === 'task') {
    const entry = selectedSet();
    draft.selected = entry?.label ?? null;
    draft.sha256 = parameterStamp;
    name = draft.selected ?? 'Task defaults';
    canUpdate = !!entry?.params;
    editor = 'fields';
    values = parameterValues !== null ? structuredClone(parameterValues) : Object.fromEntries(
      Object.entries(parameterSchema.properties ?? {}).filter(([, schema]) => Object.hasOwn(schema, 'default'))
        .map(([key, schema]) => [key, structuredClone(schema.default)]),
    );
    $('parameter-search').value = '';
    renderEditor();
  } else if (kind === 'rig') {
    if (!sessionRig) return;
    draft.rig = structuredClone(sessionRig);
    name = draft.rig.config.name;
    canUpdate = true;
    canUse = $('mode').value !== 'measure';
    if (!canUse) {
      draft.rig.prefill = draft.rig.machine.values;
      draft.rig.current = structuredClone(draft.rig.prefill);
    }
    $('rig-search').value = '';
    $('rig-events-wrap').open = false;
  } else {
    draft.selected = calibration.selected;
    draft.sha256 = calibration.catalog.sha256;
    const preset = calibration.presets[draft.selected];
    name = preset?.label ?? 'Rig default';
    canUpdate = !!preset;
    draft.calibration = structuredClone(calibration.temporary?.preview ?? preset?.target ?? calibration.rig);
    renderCalibrationEditor(draft.calibration);
  }
  configDraft = draft;
  $('config-dialog-title').textContent = {
    task: 'Task parameter settings', rig: 'Rig settings', calibration: 'Calibration settings',
  }[kind];
  $('config-dialog-selection').textContent = name;
  for (const type of ['task', 'rig', 'calibration']) {
    const panel = $(`${type}-edit`);
    panel.hidden = panel.disabled = type !== kind;
  }
  $('use-config').hidden = !canUse;
  $('update-config').hidden = !canUpdate;
  $('config-copy-fields').hidden = true;
  $('config-copy-name').value = '';
  $('copy-config').textContent = 'Save as new';
  configError();
  if (kind === 'rig') renderRig();
  const loadDefaults = kind === 'task' && !!draft.selected && parameterValues === null;
  const controls = ['config-editor-fields', 'use-config', 'copy-config'];
  for (const id of controls) $(id).disabled = loadDefaults;
  $('config-dialog').showModal();
  if (!loadDefaults) return;
  try {
    const result = await api('/api/task-settings', {
      action: 'defaults', project: draft.project, selected: draft.selected,
    });
    if (draft !== configDraft) return;
    values = result.values ?? values;
    renderEditor();
  } catch (e) {
    if (draft !== configDraft) return;
    editor = 'yaml';
    $('parameter-yaml').value = '';
    renderEditor();
    configError(e.message);
  } finally {
    if (draft === configDraft) for (const id of controls) $(id).disabled = false;
  }
}

async function saveConfig(action) {
  const draft = configDraft;
  if (!draft || draft.saving) return;
  const copy = $('config-copy-fields');
  const nameField = $('config-copy-name');
  if (action === 'copy' && copy.hidden) {
    copy.hidden = false;
    nameField.placeholder = draft.kind === 'rig' ? 'e.g. monkey-rig' : 'e.g. Short block';
    $('copy-config').textContent = 'Save copy';
    nameField.focus();
    return;
  }
  if (action === 'copy' && !nameField.value.trim()) {
    configError('Enter a name for the new configuration.');
    nameField.focus();
    return;
  }
  if (!$('config-form').reportValidity()) {
    configError('Check the highlighted settings before continuing.');
    return;
  }
  configError();
  draft.saving = true;
  const controls = ['close-config', 'cancel-config', 'use-config', 'update-config', 'copy-config',
    'config-editor-fields', 'config-copy-name'];
  for (const id of controls) $(id).disabled = true;
  try {
    const data = {
      action, project: draft.project, selected: draft.selected || null,
      sha256: draft.sha256, name: nameField.value.trim(),
    };
    if (draft.kind === 'task') {
      Object.assign(data, editor === 'yaml' ? {text: $('parameter-yaml').value} : {values});
      const result = await api('/api/task-settings', data);
      if (draft.project !== selected) throw new Error('This experiment is no longer open.');
      if (action === 'use') {
        parameterValues = result.values;
        parametersEdited = true;
        describeSet(project());
      } else {
        const index = state.projects.findIndex((p) => p.id === draft.project);
        if (index < 0 || selected !== draft.project) throw new Error('This experiment is no longer open.');
        state.projects[index] = result.project;
        presetMenu(project(), result.label);
        await parameterSetChanged();
      }
    } else if (draft.kind === 'calibration') {
      const {appearance, motion, pulse, dot_size_px, dot_color, image_size_dva, images} = draft.calibration;
      data.target = {
        appearance, motion,
        ...(appearance === 'standard' ? {dot_size_px, dot_color} : {images, image_size_dva}),
        ...(motion === 'pulse' ? {pulse} : {}),
      };
      const result = await api('/api/calibration-settings', data);
      if (draft.project !== selected || !calibration) throw new Error('Reopen the calibration settings.');
      if (action === 'use') {
        calibration.temporary = {target: result.target, preview: draft.calibration};
      } else {
        calibration.temporary = null;
        calibration.catalog = result.catalog;
        sessionRig.calibrationCatalog = result.catalog;
        calibration.presets = result.catalog.presets;
        calibration.selected = result.selected;
      }
      renderCalibration();
    } else {
      const rig = draft.rig;
      const values = rig.current;
      const id = rig.config.id;
      const sha256 = rig.machine.sha256;
      if (action === 'use') {
        await api('/api/rig-settings', {id, values, sha256});
      } else {
        const result = action === 'copy'
          ? await api('/api/machine-rigs/create', {copy_of: id, values, sha256, name: data.name})
          : await api('/api/machine-rigs/save', {id, values, sha256});
        rigConfigChoice = result.created ?? id;
        await refresh();
        if (sessionRig?.config?.id !== rigConfigChoice) await loadRig();
        const query = new URLSearchParams(location.search || '');
        query.set('rig', sessionRig.config.name);
        history.replaceState(null, '', `${location.pathname}?${query}`);
      }
      if (sessionRig?.config?.id === (action === 'copy' ? rigConfigChoice : id)) {
        sessionRig.current = values;
        sessionRig.temporary = action === 'use';
        setCalibrationRig(project(), values, sessionRig.calibrationCatalog);
      }
    }
    $('config-dialog').close();
  } catch (e) {
    configError(e.message);
  } finally {
    draft.saving = false;
    for (const id of controls) $(id).disabled = false;
    if (sessionRig) renderRig({fields: false});
    updateLaunch();
  }
}

/* ------------------------------------------------------------------ */
/* Projects, history and the run output                                */
/* ------------------------------------------------------------------ */

/**
 * Draw what depends on the server state as a whole: welcome screen or the
 * selected experiment's heading and view, the project list (only when it
 * changed), the launch button and the history list.
 */
function renderState() {
  const p = project();
  const home = !p && homePage === 'experiments';
  const rigs = !p && homePage === 'rigs';
  const servers = !p && homePage === 'servers';
  const account = !p && homePage === 'account';
  $('home-view').hidden = !home;
  $('rigs-view').hidden = !rigs;
  $('servers-view').hidden = !servers;
  $('account-view').hidden = !account;
  $('empty').hidden = !home || state.projects.length > 0;
  $('project-heading').hidden = !p;
  $('general-view').hidden = !p || view !== 'general';
  $('workspace').hidden = !p || view !== 'run';
  $('live-view').hidden = !p || view !== 'live';
  $('results-view').hidden = !p || view !== 'results';
  $('data-view').hidden = !p || view !== 'data';
  $('history-view').hidden = !p || view !== 'history';
  // The page on screen, for the arrangement's stylesheet (workspace_layout.css):
  // which pages carry the experiment's heading, which the top bar.
  document.documentElement.dataset.page = p ? view : homePage;
  $('project-count').textContent = state.projects.filter((x) => !x.archived).length;
  // The title can change under a registered experiment (its pyproject is
  // re-read on every poll), so the heading and tab follow it here too.
  if (p) nameView(p);
  else if (rigs) nameRigs();
  else if (servers) nameServers();
  else if (account) nameAccount();
  else nameHome();
  const signature = JSON.stringify([state.projects, selected, view, homePage, state.active]);
  if (signature !== projectSignature) {
    projectSignature = signature;
    renderNav();
    if (home) renderHome();
    // The library marks each experiment's place on what was just drawn.
    window.WorkspaceLibrary?.decorate?.();
  }
  updateLaunch();
  renderHistory();
  syncTopSearch();
}

/* ------------------------------------------------------------------ */
/* The top bar's search (Rams + Signal)                                */
/* ------------------------------------------------------------------ */

/* A page that can be searched (Experiments, History) hands its search field
 * to the top bar, which shows it while that page is on screen; the field
 * keeps its own listeners, so it searches exactly as it did in the page. */
let searchOwner = null;

/** Put `input` in the top bar for the page drawn in `owner`. */
function topSearch(input, owner) {
  const slot = $('topbar-search');
  if (!input) {
    slot.replaceChildren();
    searchOwner = null;
    syncTopSearch();
    return;
  }
  const field = node('label', 'topbar-search-field');
  const icon = node('span', 'topbar-search-icon');
  icon.setAttribute('aria-hidden', 'true');
  field.append(icon, input);
  slot.replaceChildren(field);
  searchOwner = owner;
  syncTopSearch();
}

/** Show the top bar's search only while the page that owns it is shown. */
function syncTopSearch() {
  const slot = $('topbar-search');
  let shown = !!searchOwner && searchOwner.isConnected !== false;
  for (let at = searchOwner; shown && at; at = at.parentNode) {
    if (at.hidden) shown = false;
  }
  slot.hidden = !shown;
}

/** The address of a screen: the Experiments page, the Rigs page (`id` null,
 *  `page` 'rigs'), or one page of one experiment. Other query parameters are
 *  kept as they are. */
function addressOf(id, page) {
  const query = new URLSearchParams(location.search || '');
  query.delete('project');
  query.delete('view');
  if (id) {
    query.set('project', id);
    query.set('view', page);
  } else {
    query.set('view', HOME_PAGES.includes(page) ? page : 'experiments');
  }
  return `${location.pathname}?${query}`;
}

/** The screen the address names: {project, view}. `?view=rigs` is the Rigs
 *  page, which belongs to no experiment ({project: null, view: 'rigs'});
 *  `?view=<page>` without a project opens the experiment used last (or the
 *  first) on that page; no view at all, or `experiments`, is the
 *  Experiments page. */
function route() {
  const query = new URLSearchParams(location.search || '');
  const page = query.get('view');
  const id = query.get('project');
  if (HOME_PAGES.includes(page)) return {project: null, view: page};
  if (id) return {project: id, view: Object.hasOwn(VIEWS, page) ? page : null};
  if (page && Object.hasOwn(VIEWS, page)) {
    const remembered = localStorage.getItem('alhazen-workspace-project');
    const usable = state.projects.filter((x) => !x.archived);
    const found = usable.find((x) => x.id === remembered) || usable[0];
    return {project: found?.id || null, view: page};
  }
  return {project: null, view: null};
}

/** Show the screen `target` names: an experiment's page (opening the
 *  experiment if another was open), the Rigs page or the Experiments page.
 *  An address naming an experiment that is not registered lands on the
 *  Experiments page and says so. Leaving a page never stops a run. */
async function applyRoute(target) {
  if (target.project && !state.projects.some((x) => x.id === target.project)) {
    leaveExperiment();
    error('That experiment is not registered in this workspace (it may have been '
      + 'unregistered). Choose one below.');
    history.replaceState(null, '', addressOf(null));
    return;
  }
  if (!target.project) {
    leaveExperiment(HOME_PAGES.includes(target.view) ? target.view : 'experiments');
    return;
  }
  // The Rigs and Servers pages are told they were left.
  if (!selected && homePage === 'rigs') window.WorkspaceManage?.hide?.();
  if (!selected && homePage === 'servers') window.UploadServers?.hide?.();
  if (!selected && homePage === 'account') window.WorkspaceAccount?.hide?.();
  if (target.project !== selected) {
    await chooseProject(target.project, target.view);
  } else {
    showView(target.view || rememberedView(target.project));
  }
}

/** Close the open experiment's pages and show one of the workspace's own:
 *  `page` 'experiments' (the default) or 'rigs', drawn anew each time. */
function leaveExperiment(page = 'experiments') {
  for (const script of [window.WorkspaceData, window.WorkspaceManage, window.UploadServers,
    window.WorkspaceAccount]) {
    script?.hide?.();
  }
  selected = null;
  people = null;
  peopleEpoch += 1;
  homePage = page;
  projectSignature = '';
  renderState();
  if (page === 'rigs') renderRigs();
  if (page === 'servers') renderServers();
  if (page === 'account') renderAccount();
}

/** The Account page (workspace_account.js): the library's account, read only.
 *  A plain message when that script is missing. */
function renderAccount() {
  const target = $('account-view');
  const page = window.WorkspaceAccount;
  if (typeof page?.show !== 'function') {
    target.replaceChildren(node('p', 'data-unavailable', 'Account information is not available'));
    return;
  }
  page.show(target, {api, node});
}

/** The Servers page (workspace_servers.js): the upload servers this machine and
 *  the account share. A plain message when that script is missing. */
function renderServers() {
  const target = $('servers-view');
  const page = window.UploadServers;
  if (typeof page?.show !== 'function') {
    target.replaceChildren(node('p', 'data-unavailable', 'Upload servers are not available'));
    return;
  }
  page.show(target, {api, node});
}

/** The Rigs page, drawn by workspace_manage.js (which says in the page why
 *  the configs could not be read); a plain message when that script is
 *  missing, so the page is never blank. A failure to draw it is a bug, and
 *  goes to the caller's guard(), which shows it. */
function renderRigs() {
  const target = $('rigs-view');
  const manage = window.WorkspaceManage;
  if (typeof manage?.showRigs !== 'function') {
    target.replaceChildren(node('p', 'data-unavailable', 'Rig configs are not available'));
    return;
  }
  manage.showRigs(target, pageHelpers());
}

/** Go to a screen: a new history entry (or the current one replaced), then
 *  the screen. Unsaved edits on a management page are asked about first
 *  (WorkspaceManage.leave), so a link never silently drops them. */
async function navigate(id, page, {replace = false} = {}) {
  const leaving = window.WorkspaceManage?.leave;
  if (typeof leaving === 'function' && !(await leaving())) return;
  const url = addressOf(id, page);
  const here = location.pathname + (location.search || '');
  if (url !== here) {
    if (replace || typeof history.pushState !== 'function') history.replaceState(null, '', url);
    else history.pushState(null, '', url);
  }
  error('');
  await applyRoute(id ? {project: id, view: page}
    : {project: null, view: HOME_PAGES.includes(page) ? page : null});
}

/** A plain left click, as opposed to one that opens a new tab or window. */
function plainClick(event) {
  return !(event.metaKey || event.ctrlKey || event.shiftKey || event.button);
}

/** A sidebar or page link: an <a> with its real address (so a middle click
 *  opens it in a new tab), whose plain click navigates in place. */
function link(className, text, id, page) {
  const a = node('a', className, text);
  a.href = addressOf(id, page);
  a.addEventListener('click', (event) => {
    if (!plainClick(event)) return;
    event.preventDefault();
    guard(() => navigate(id, page))();
  });
  return a;
}

/*
 * The rail (Rams + Signal): the open experiment's pages, then every
 * registered experiment that is not archived, each a link that opens it on
 * the page last used for it, its lamp and its version in mono; the run in
 * progress, whichever page is open. With no experiment open (the
 * workspace's own pages), the pages are the last-used experiment's, so
 * Session setup is always one click away. Every item is a link to its
 * address, so Back, Forward, reload and a new tab all land on the same
 * screen, and following one never stops a run.
 */
function renderNav() {
  const p = project();
  for (const [id, page] of [['nav-experiments', 'experiments'], ['nav-rigs', 'rigs'],
    ['nav-servers', 'servers'], ['nav-account', 'account']]) {
    const here = !p && homePage === page;
    $(id).classList.toggle('selected', here);
    $(id).setAttribute('aria-current', here ? 'page' : 'false');
  }
  const running = state.active ? state.runs.find((r) => r.id === state.active) : null;
  const owner = running ? state.projects.find((x) => x.id === running.project) : null;
  const pill = $('nav-running');
  pill.hidden = !owner;
  if (owner) {
    pill.href = addressOf(owner.id, 'live');
    pill.title = `Running · ${titleOf(owner)}`;
    pill.replaceChildren(
      node('span', 'nav-running-lamp'),
      node('span', 'nav-running-text', `Running · ${titleOf(owner)}`),
    );
  }
  const listed = state.projects.filter((x) => !x.archived);
  // The pages: the open experiment's, else the one used last (or the first).
  const remembered = localStorage.getItem('alhazen-workspace-project');
  const pagesOf = p || listed.find((x) => x.id === remembered) || listed[0] || null;
  // A redraw replaces the rail's links; the one that had keyboard focus gets
  // it back, so a poll never drops the reader's place.
  const focused = document.activeElement?.dataset?.navKey;
  $('view-nav').replaceChildren(...(pagesOf ? viewLinks(pagesOf, p, owner) : []));
  $('view-nav').hidden = !pagesOf;
  // The library's copies (workspace_library.js) share the section.
  $('nav-experiment').hidden = listed.length === 0 && !$('library-nav')?.hasChildNodes();
  $('experiment-nav').replaceChildren(...listed.map((x) => experimentLink(x, p, owner)));
  if (focused) {
    const again = [$('view-nav'), $('experiment-nav')].map((box) => box.querySelector(
      `[data-nav-key="${attributeValue(focused)}"]`)).find(Boolean);
    again?.focus();
  }
  renderMachineChip();
  renderRigLamps();
  window.WorkspaceLibrary?.redraw?.();
}

/** A value for an attribute selector: quotes and backslashes escaped. */
function attributeValue(text) {
  return String(text).replace(/["\\]/g, '\\$&');
}

/** The rail's page links for experiment `x`: one per page in VIEWS' order,
 *  the shown one marked (only while `x` is the open experiment), a hairline
 *  before the pages that are not about one session, and a lamp on Live
 *  session while `x` runs. */
function viewLinks(x, shown, owner) {
  const items = [];
  for (const [name, text] of Object.entries(VIEWS)) {
    if (name === SECONDARY_VIEWS[0]) items.push(node('span', 'nav-rule'));
    const selected = shown?.id === x.id && name === view;
    const item = link('nav-item view-button' + (selected ? ' selected' : ''), '', x.id, name);
    item.dataset.view = name;
    item.dataset.project = x.id;
    item.dataset.navKey = `${name}:${x.id}`;
    item.setAttribute('aria-current', selected ? 'page' : 'false');
    item.title = text;
    item.append(node('span', 'nav-glyph', VIEW_GLYPHS[name]), node('span', 'nav-label', text));
    if (name === 'live' && owner?.id === x.id) item.append(node('span', 'nav-lamp', ''));
    items.push(item);
  }
  return items;
}

/** One experiment in the rail's "Experiments here": a link that opens it on
 *  the page last used for it; its lamp (green while it runs, red when its
 *  environment cannot run it, orange when its task table cannot be read, a
 *  ring when idle), its title and its version in mono. Its initial, in a
 *  tile, is what the closed rail shows of it. */
function experimentLink(x, shown, owner) {
  const here = shown?.id === x.id;
  const item = link('nav-experiment-link' + (here ? ' current' : ''), '', x.id,
    rememberedView(x.id));
  item.dataset.project = x.id;
  item.dataset.navKey = `experiment:${x.id}`;
  item.setAttribute('aria-current', here ? 'true' : 'false');
  item.title = titleOf(x);
  const tile = node('span', 'nav-tile', (titleOf(x).trim()[0] || '?').toUpperCase());
  tile.setAttribute('aria-hidden', 'true');
  let lamp = 'off';
  if (owner?.id === x.id) lamp = 'live';
  else if (x.available === false) lamp = 'bad';
  else if (x.tasks_error) lamp = 'warn';
  const lampNode = node('span', `lamp nav-state ${lamp}`);
  lampNode.setAttribute('aria-hidden', 'true');
  item.append(tile, lampNode, node('span', 'nav-group-title', titleOf(x)),
    node('span', 'nav-version', x.version ? `v${x.version}` : ''));
  return item;
}

/** The Experiments page, drawn by workspace_manage.js; a plain message when
 *  that script is missing, so the page is never blank. */
function renderHome() {
  const manage = window.WorkspaceManage;
  if (typeof manage?.renderHome === 'function') {
    try {
      manage.renderHome($('home-list'), state, pageHelpers());
    } catch (e) {
      console.error(e);
      $('home-list').replaceChildren(node('p', 'data-unavailable',
        `The experiments could not be listed: ${e.message}`));
    }
  } else {
    $('home-list').replaceChildren(node('p', 'data-unavailable',
      'Experiment management is not available'));
  }
}

/** What the management script is handed: the page's request helper and
 *  token, its element helper and error banner, navigation, and callbacks
 *  for what it changes. */
function pageHelpers() {
  return {
    api, token, node, error, navigate, link, addressOf,
    titleOf, slugOf, date, label, sexLabel, demographicsText, topSearch,
    sexes: SUBJECT_SEXES,
    state: () => state,
    openSettings: () => openProject(true),
    register: () => openProject(false),
    peopleChanged,
    refresh: () => guard(refresh)(),
    /* RigConfig's JSON schema for the config editor's menus; null when it
     * cannot be read. */
    rigSchema: async () => {
      if (rigSchema === null || rigSchema === false) await loadRigSchema();
      return rigSchema || null;
    },
    viewRun: (id) => {
      runId = id;
      gallerySignature = '';
      const run = state.runs.find((r) => r.id === id);
      return navigate(selected, run && ['running', 'stopping'].includes(run.status) ? 'live' : 'results');
    },
    /* This machine's name, as the rail's chip shows it (/api/system). */
    machineName: () => systemInfo?.machine || null,
  };
}

/** The view last shown for experiment `id`, 'run' when none was; a stored
 *  value this page does not know (from a later version, or edited by hand)
 *  is reported in the console and ignored rather than shown as a blank. */
function rememberedView(id) {
  const stored = localStorage.getItem(VIEW_KEY + id);
  if (stored === null) return 'run';
  if (Object.hasOwn(VIEWS, stored)) return stored;
  console.warn(`Ignoring the unknown workspace view ${JSON.stringify(stored)} for ${id}`);
  return 'run';
}

/** Name the open experiment and its page in the breadcrumb, the heading's
 *  eyebrow and the browser tab ("Run · <title> · Alhazen"), so the
 *  browser's history list tells the pages apart. */
function nameView(p) {
  $('breadcrumb').textContent = titleOf(p);
  $('breadcrumb-view').textContent = `/ ${VIEWS[view]}`;
  $('view-eyebrow').textContent = VIEWS[view].toUpperCase();
  document.title = `${VIEWS[view]} · ${titleOf(p)} · Alhazen`;
}

/** The same for the Experiments page. */
function nameHome() {
  $('breadcrumb').textContent = 'Experiments';
  $('breadcrumb-view').textContent = '';
  document.title = 'Experiments · Alhazen';
}

/** The same for the Rigs page. */
function nameRigs() {
  $('breadcrumb').textContent = 'Rigs';
  $('breadcrumb-view').textContent = '';
  document.title = 'Rigs · Alhazen';
}

function nameServers() {
  $('breadcrumb').textContent = 'Servers';
  $('breadcrumb-view').textContent = '';
  document.title = 'Servers · Alhazen';
}

function nameAccount() {
  $('breadcrumb').textContent = 'Account';
  $('breadcrumb-view').textContent = '';
  document.title = 'Account · Alhazen';
}

/**
 * Show page `next` of the open experiment and remember it for that
 * experiment. Leaving the Data, General or History page tells its script
 * (hide) so it can stop what it is doing; entering one hands it the
 * experiment and the page's helpers (show) — every time, so switching
 * experiments while on it shows the new one's. Without the script the page
 * says so plainly instead of staying blank. Leaving the Run page stops
 * nothing: a run goes on, and its page shows it again on return.
 */
function showView(next) {
  const p = project();
  if (!p) return;
  if (!Object.hasOwn(VIEWS, next)) throw new Error(`Unknown workspace view: ${next}`);
  const data = window.WorkspaceData;
  const manage = window.WorkspaceManage;
  if (view === 'data' && next !== 'data') data?.hide?.();
  if (['general', 'history'].includes(view)) manage?.hide?.();
  if (view === 'results' && next !== 'results') window.WorkspaceLive?.hideResults?.();
  view = next;
  localStorage.setItem(VIEW_KEY + p.id, next);
  nameView(p);
  $('general-view').hidden = next !== 'general';
  $('workspace').hidden = next !== 'run';
  $('live-view').hidden = next !== 'live';
  $('results-view').hidden = next !== 'results';
  $('data-view').hidden = next !== 'data';
  $('history-view').hidden = next !== 'history';
  document.documentElement.dataset.page = next;
  // Live session and Results draw the selected run (refreshRun); entering
  // either draws it at once rather than at the next poll.
  if (next === 'live' || next === 'results') {
    gallerySignature = '';
    liveDrawn = '';
    resultsDrawn = '';
    if (runId) guard(refreshRun)();
  }
  if (next === 'data') {
    if (typeof data?.show === 'function') {
      data.show(p, {api, token, node, error, link});
    } else {
      $('data-view').replaceChildren(
        node('p', 'data-unavailable', 'Data inspection is not available'),
      );
    }
  }
  if (next === 'general' || next === 'history') {
    const target = $(`${next}-view`);
    const method = next === 'general' ? 'showGeneral' : 'showHistory';
    if (typeof manage?.[method] === 'function') {
      // A page that fails to draw says so, rather than staying on "Loading…".
      Promise.resolve()
        .then(() => manage[method](target, p, pageHelpers()))
        .catch((e) => {
          console.error(e);
          target.replaceChildren(node('p', 'data-unavailable',
            `This page could not be drawn: ${e.message}`));
        });
    } else {
      target.replaceChildren(node('p', 'data-unavailable',
        'Experiment management is not available'));
    }
  }
  // The sidebar marks the view shown: redraw it.
  projectSignature = '';
  renderState();
}

/**
 * The selected project's runs, newest first as the server lists them, with
 * the selected run highlighted. Redrawn only when the list or the selection
 * changed, so a poll does not rebuild the rows under the pointer.
 */
function renderHistory() {
  const runs = state.runs.filter((r) => r.project === selected);
  const signature = JSON.stringify([runs, runId]);
  if (signature === historySignature) return;
  historySignature = signature;
  // A Training launch that has finished wrote a session the Training panel
  // counts: read its history again.
  const trained = runs.filter((r) => r.training && r.status !== 'running').length;
  if (trained !== trainingRunsSeen) {
    trainingRunsSeen = trained;
    loadTraining(selected);
  }
  $('history-count').textContent = `${runs.length} RUN${runs.length === 1 ? '' : 'S'}`;
  $('history-all').href = addressOf(selected, 'history');
  const rows = runs.map((run) => {
    const button = node('button', 'history-row' + (run.id === runId ? ' selected' : ''));
    const text = node('span', 'history-text');
    // Who the run was for, when it names a subject: "sub-01 · HD".
    const subject = who(run) ? ` · ${who(run)}` : '';
    // And the seed it ran with, so a session can be repeated and two
    // sessions told apart: "seed 2718281828", or "seed new" while a drawn
    // one is not known yet.
    const seed = seedText(run) ? ` · ${seedText(run)}` : '';
    text.append(
      node('strong', '', title(run)),
      node(
        'small', '', `${date(run.started)} · ${runRig(run, slugOf(project()))}${subject}${seed}`,
      ),
    );
    // A movie run gets a play glyph; every other mode opens a display.
    const icon = node('span', 'history-icon', run.mode === 'movie' ? '▷' : '↗');
    button.append(icon, text, node('span', `status ${run.status}`, run.status.toUpperCase()));
    button.addEventListener('click', guard(async () => {
      runId = run.id;
      gallerySignature = '';
      renderHistory();
      await refreshRun();
    }));
    return button;
  });
  $('history').replaceChildren(...rows);
  if (!runs.length) {
    const hint = 'Your first run starts a history. Configurations, logs and media stay together.';
    $('history').append(node('p', 'history-empty', hint));
  }
}

/* A console line's tone in the display window (Rams + Signal): green for a
 * line that reports something good, orange for a warning or an error, the
 * display's own ink otherwise; a leading clock time is muted. Words, not
 * colours alone, carry the meaning: the line's text is unchanged. */
const CONSOLE_WARN = /\b(warn(ing)?|error|errors|traceback|exception|failed|failure|fatal|refused|retry|lost|abort(ed)?|interrupted)\b/i;
const CONSOLE_GOOD = /\b(ok|correct|accepted|passed|done|completed?|saved|ready|connected|calibrated|succeeded)\b/i;
const CONSOLE_CLOCK = /^(\[?\d{1,2}:\d{2}(:\d{2}(\.\d+)?)?\]?\s+)/;

/** The console's text as one span per line, each ending in its newline, so
 *  the element's text stays exactly `text`. */
function consoleLines(text) {
  const lines = String(text).split('\n');
  return lines.map((line, index) => {
    const tone = CONSOLE_WARN.test(line) ? 'c-warn' : (CONSOLE_GOOD.test(line) ? 'c-good' : '');
    const span = node('span', tone ? `c-line ${tone}` : 'c-line');
    const end = index < lines.length - 1 ? '\n' : '';
    const clock = line.match(CONSOLE_CLOCK);
    if (clock) {
      span.append(node('span', 'c-time', clock[1]), node('span', '', line.slice(clock[1].length) + end));
    } else {
      span.textContent = line + end;
    }
    return span;
  });
}

/** Bring one of the run's outputs into view — 'monitor' or 'console' (both
 *  on Live session) or 'media' (Results) — going to that page of the open
 *  experiment first. The three used to be tabs of one card on the Run page;
 *  in the Rams + Signal arrangement each has its place on a page. */
async function outputTab(tab) {
  const page = tab === 'media' ? 'results' : 'live';
  if (selected && view !== page) await navigate(selected, page);
  const target = {media: 'media-panel', console: 'console-panel', monitor: 'monitor-panel'}[tab];
  $(target)?.scrollIntoView?.({block: 'start'});
}

/** Fill the Live monitor tab's note. Strings become spans so a <code> part
 *  (a YAML key the reader should copy) can sit between them. */
function setMonitorNote(...parts) {
  const nodes = parts.map((part) => (typeof part === 'string' ? node('span', '', part) : part));
  $('monitor-note').replaceChildren(...nodes);
}

/**
 * The Live monitor tab for `run`. The session's live monitor is a separate
 * loopback server that the session process starts and that dies with it,
 * and the runner prints its URL (which carries that server's own token)
 * to the console; the launcher relays it as `run.monitor`.
 *
 * While the run is active and that URL is known, the monitor page is framed
 * at it, loaded once — a reload on every poll would restart the page under
 * the reader — and the open-in-new-tab link points at it too. In every
 * other case the frame is emptied, so a browser error page for a server
 * that no longer exists never sits in the tab, and a note says what the
 * reader is looking at instead: the saved copy, a rig with the live monitor
 * off, or a session that has not opened its monitor yet.
 */
function renderMonitor(run, active) {
  const frame = $('monitor-frame');
  const note = $('monitor-note');
  const url = run && active ? run.monitor : null;
  $('monitor').hidden = !url;
  if (url) {
    $('monitor').href = url;
    if (framedMonitor !== url) {
      frame.src = url;
      framedMonitor = url;
    }
    frame.hidden = false;
    note.hidden = true;
    // Live session came up when this run was started from this page
    // (launch); a run picked from the history keeps the page the reader is on.
    if (run.id === launchedRun && monitorShown !== run.id) monitorShown = run.id;
    return;
  }
  if (framedMonitor) {
    frame.src = 'about:blank';
    framedMonitor = '';
  }
  frame.hidden = true;
  note.hidden = false;
  if (!run) {
    setMonitorNote('Start a run to watch its live monitor here.');
  } else if (!active && run.mode === 'measure') {
    // A measurement run saves no copy of the page: it has no run folder, and
    // its numbers are in the report it wrote beside the rig file.
    setMonitorNote(
      'The live monitor closes with the measurement run. Nothing of it is saved: the '
      + 'calibration and accuracy numbers are in the report written beside the rig file.',
    );
  } else if (!active) {
    // The file is named by the alhazen the session ran, which is the
    // project's, not this page's. alhazen 2.0 renamed it; a run recorded by
    // an older alhazen keeps the old name, and the history mixes both. So
    // both are given rather than one guessed from a version.
    setMonitorNote(
      'The live monitor closes with the session. Its final state was saved in the run’s '
      + 'data directory as ',
      node('code', '', 'figures/live_monitor.html'),
      ' (',
      node('code', '', 'figures/dashboard.html'),
      ' by an alhazen before 2.0).',
    );
  } else if (rigMonitor[`${run.project}:${run.rig_source === 'machine' ? $('rig').value : run.rig}`]
      === false) {
    setMonitorNote(
      'This rig has ',
      node('code', '', 'live_monitor.enabled: false'),
      '; set it to true in the rig YAML (this machine’s rig, or the Rig section’s settings for '
        + 'a session) to watch the session here.',
    );
  } else {
    // The rig has it on, or this page has not read that rig's YAML.
    setMonitorNote('Waiting for the session to open its monitor…');
  }
}

/**
 * Beside Start: why the experiment's last launch failed — the refusal or the
 * error its console ends on, as the server reads it (`run.failure`,
 * alhazen.cli.launch_failure) — with a button to the Console for the full
 * output. Shown only while the run on screen is the newest of the selected
 * experiment, so an old failure chosen from the history never reads as the
 * verdict on the next Start; hidden for every run that did not fail, and for
 * a server too old to send `failure`.
 */
function renderFailure(run) {
  const box = $('launch-failure');
  const failure = run?.failure;
  const newest = (state?.runs || []).find((r) => r.project === run?.project);
  const shown = Boolean(failure && run.project === selected && newest?.id === run.id);
  box.hidden = !shown;
  if (!shown) return;
  box.dataset.kind = failure.kind;
  if ($('launch-failure-heading').textContent !== failure.heading) {
    $('launch-failure-heading').textContent = failure.heading;
  }
  if ($('launch-failure-reason').textContent !== failure.reason) {
    $('launch-failure-reason').textContent = failure.reason;
  }
}

/* ------------------------------------------------------------------ */
/* Session setup's panels (Rams + Signal)                              */
/* ------------------------------------------------------------------ */

/** What Session setup draws beside the form's own fields: the mode knob, the
 *  Simulate first key, the Calibration panel's notes and the Rig check. */
function renderSetupExtras() {
  renderModeKnob();
  renderSimulateFirst();
  const calibrating = !$('calibration').hidden;
  $('calibration-none').hidden = calibrating;
  $('calibration-accuracy').hidden = !calibrating;
  renderRigCheck();
  renderRigLamps();
}

/** The mode knob: the menu (#mode) shown whole as a list box, one row per
 *  mode, and the dial turned to the chosen one (decoration: the list is the
 *  control). */
function renderModeKnob() {
  const select = $('mode');
  const options = [...(select.options || select.children || [])];
  const count = options.length;
  const rows = Math.max(2, Math.min(count, 9));
  if (Number(select.getAttribute('size')) !== rows) select.setAttribute('size', String(rows));
  const index = Math.max(0, options.findIndex((o) => o.value === select.value));
  const turn = count > 1 ? -135 + (270 * index) / (count - 1) : 0;
  const dial = $('mode-dial');
  if (typeof dial.style?.setProperty === 'function') dial.style.setProperty('--turn', `${turn.toFixed(1)}deg`);
  dial.dataset.turn = turn.toFixed(1);
}

/** Simulate first: offered while another mode is chosen and the experiment
 *  has Simulate; it switches the form to Simulate and starts it, the safe
 *  first run before a person or an animal sits down. */
function renderSimulateFirst() {
  const button = $('simulate-first');
  const select = $('mode');
  const options = [...(select.options || select.children || [])].map((o) => o.value);
  const offered = !!project() && options.includes('simulate') && $('mode').value !== 'simulate';
  button.hidden = !offered;
  button.disabled = !!state.active || launching || !sessionRig || !project()?.available;
  button.title = `Start ${label('simulate')}: ${MODES.simulate[1]}`;
}

$('simulate-first').addEventListener('click', () => {
  $('mode').value = 'simulate';
  modeChanged();
  if ($('launch').disabled) return;
  const form = $('launch-form');
  if (typeof form.requestSubmit === 'function') form.requestSubmit($('launch'));
  else $('launch').click();
});

/* ------------------------------------------------------------------ */
/* Live session and Results (Rams + Signal)                            */
/* ------------------------------------------------------------------ */

/* What Live session and Results last drew, so a poll does not redraw them
 * for nothing (cleared when either page is entered, showView). */
let liveDrawn = '';
let resultsDrawn = '';

/** Hand the run to workspace_live.js (`method`: renderLive or renderResults)
 *  with the page's helpers; a plain message when that script is missing. */
async function liveModule(method, run) {
  const module = window.WorkspaceLive;
  const target = method === 'renderLive' ? $('live-side') : $('results-body');
  if (typeof module?.[method] !== 'function') {
    target.replaceChildren(node('p', 'data-unavailable', 'Live session and Results are not available'));
    return;
  }
  await module[method]({
    project: project(), run, api, token, node, link, navigate, label, title, date, error,
    rigParts: rigParts(),
  });
}

/** Live session's top bar: the run on screen as keys (its experiment, rig,
 *  subject, session and mode, from the run's own record, not the form), its
 *  state and running time in the display window, and Stop while it runs. */
function renderLiveBar(run, active) {
  const p = project();
  const keys = [];
  if (p) keys.push({key: 'Experiment', value: titleOf(p), mono: p.version ? `v${p.version}` : ''});
  if (run) {
    keys.push({key: 'Rig', value: run.rig_name || run.rig || '—', lamp: active ? 'live' : null});
    if (run.subject) {
      keys.push({key: 'Subject', value: run.session ? `${run.subject} · ses ${run.session}` : run.subject,
        monoValue: true});
    }
    keys.push({key: 'Mode', value: label(run.mode) || run.mode});
  }
  const items = [];
  keys.forEach((k, index) => {
    if (index) {
      const wire = node('li', 'sp-wire');
      wire.setAttribute('aria-hidden', 'true');
      items.push(wire);
    }
    const item = node('li', 'sp-item');
    const box = node('span', 'sp-node');
    const value = node('span', 'sp-value');
    if (k.lamp) value.append(node('span', `lamp ${k.lamp}`));
    value.append(node('span', k.monoValue ? 'sp-text mono' : 'sp-text', k.value));
    if (k.mono) value.append(node('span', 'sp-mono', k.mono));
    box.append(node('span', 'sp-key', k.key), value);
    item.append(box);
    items.push(item);
  });
  $('live-nodes').replaceChildren(...items);
  // Running time: from the start to now while it runs, to its end after.
  let elapsed = '';
  if (run?.started) {
    const start = Date.parse(run.started);
    const end = active || !run.finished ? Date.now() : Date.parse(run.finished);
    if (Number.isFinite(start) && Number.isFinite(end) && window.WorkspaceLive) {
      elapsed = WorkspaceLive.clock((end - start) / 1000);
    }
  }
  $('live-elapsed').textContent = elapsed;
  $('live-clock').classList.toggle('running', active);
}

/** The Session picker on Results: the run on screen, by its title, subject
 *  and start (the list under it is the history, renderHistory()). */
function renderRunPicker(run) {
  const text = run ? `${title(run)}${who(run) ? ` · ${who(run)}` : ''} · ${date(run.started)}`
    : 'none yet';
  if ($('run-picker-current').textContent !== text) $('run-picker-current').textContent = text;
}

/* ------------------------------------------------------------------ */
/* The rig, part by part (Rig check, the rail's lamps, Live session)    */
/* ------------------------------------------------------------------ */

/* What /api/system last said (the dashboard's alhazen, this machine's
 * name, the free space where the experiment writes), its upload servers,
 * and when and for which experiment they were read. */
let systemInfo = null;
let uploadServers = null;
let systemRead = {at: 0, project: null};
/* Below this, the disk's lamp turns orange. */
const DISK_LOW_BYTES = 10 * 1024 ** 3;

/** Read /api/system (and the upload servers) again when the experiment
 *  changed or half a minute passed. A failure is said in the Rig check row,
 *  never in the banner: these are facts beside the launch, not the launch. */
async function loadSystem() {
  const now = Date.now();
  if (systemRead.project === selected && now - systemRead.at < 30000) return;
  systemRead = {at: now, project: selected};
  try {
    systemInfo = await api(`/api/system${selected ? `?project=${encodeURIComponent(selected)}` : ''}`);
  } catch (e) {
    systemInfo = {error: e.message};
  }
  try {
    uploadServers = await api('/api/upload/servers');
  } catch (e) {
    uploadServers = {error: e.message};
  }
  $('brand-version').textContent = systemInfo?.alhazen ? systemInfo.alhazen : '';
  renderMachineChip();
  renderRigLamps();
  renderRigCheck();
}

/** Bytes as "31 GB" (one decimal under 10). */
function gigabytes(bytes) {
  const gb = bytes / 1024 ** 3;
  return `${gb < 10 ? gb.toFixed(1) : Math.round(gb)} GB`;
}

/** A measurement's lamp: green when it passed, red when it failed, a ring
 *  when it was never taken (RigMeasure's tones). */
function measuredLamp(row) {
  if (!row || !row.measured) return 'off';
  if (row.tone === 'ok') return 'live';
  if (row.tone === 'bad') return 'bad';
  return 'off';
}

/** The latest measurement of `keys` (the first measured) on the session's
 *  rig config, as RigMeasure.rows reads it; null when none was taken. */
function lastMeasured(...keys) {
  const config = sessionRig?.config || null;
  const view = window.RigMeasure && config && measureKept?.config === config.id
    ? measureKept.view : null;
  if (!view) return null;
  const rows = RigMeasure.rows(view);
  return keys.map((k) => rows.find((r) => r.key === k && r.measured)).find(Boolean) || null;
}

/**
 * The rig the open experiment would run on, part by part, each {key, name,
 * word (the rail's few words), readout (mono), lamp}: the display, eye
 * tracker, reward line and sync from the session's rig config (a simulated
 * device says so, with a ring), each lit by its latest measurement on Rigs
 * when there is one; the disk from /api/system (orange below 10 GB); the
 * experiment's alhazen against this dashboard's; the upload servers. A part
 * the config does not name is left out.
 */
function rigParts() {
  const p = project();
  const parts = [];
  const values = sessionRig?.current || null;
  const simulated = (backend) => ['simulated', 'mouse_sim', 'mouse', 'none', 'null'].includes(
    String(backend || '').toLowerCase());
  const measured = (row) => (row ? ` · ${row.word.toLowerCase()}${row.at ? ` ${date(row.at)}` : ''}`
    : ' · not measured');
  if (values) {
    const monitor = values.monitor || {};
    const display = values.display || {};
    if (monitor.refresh_rate_hz || display.backend) {
      const row = lastMeasured('monitor.refresh');
      const hz = monitor.refresh_rate_hz ? `${Number(monitor.refresh_rate_hz).toFixed(1)} Hz` : '';
      const size = monitor.width_px && monitor.height_px ? `${monitor.width_px} × ${monitor.height_px}` : '';
      parts.push({key: 'display', name: 'Display',
        word: `Display ${monitor.refresh_rate_hz ? `${Math.round(monitor.refresh_rate_hz)} Hz` : ''}`.trim(),
        readout: [hz, size, simulated(display.backend) ? 'simulated' : display.backend]
          .filter(Boolean).join(' · ') + (simulated(display.backend) ? '' : measured(row)),
        lamp: simulated(display.backend) ? 'off' : measuredLamp(row)});
    }
    const devices = values.devices || {};
    const tracker = devices.eyetracker;
    if (tracker && typeof tracker === 'object') {
      const row = lastMeasured('tracker.accuracy', 'tracker.calibration');
      const backend = String(tracker.backend || 'none');
      const limit = typeof tracker.accuracy_max_deg === 'number' ? ` · limit ${tracker.accuracy_max_deg}°` : '';
      parts.push({key: 'tracker', name: 'Eye tracker', word: simulated(backend) ? `Eye tracker: ${backend}`
        : backend.replace(/^eyelink$/i, 'EyeLink'),
      readout: simulated(backend) ? `${backend} · no hardware` : `${backend}${limit}${measured(row)}`,
      lamp: simulated(backend) ? 'off' : measuredLamp(row)});
    }
    const reward = devices.reward;
    if (reward && typeof reward === 'object') {
      const row = lastMeasured('reward.connection', 'reward.volume');
      const line = reward.device && reward.channel ? ` · ${reward.device}/${reward.channel}` : '';
      parts.push({key: 'reward', name: 'Reward line', word: 'Reward line',
        readout: simulated(reward.backend) ? 'simulated · no valve'
          : `${reward.backend}${line}${measured(row)}`,
        lamp: simulated(reward.backend) ? 'off' : measuredLamp(row)});
    }
    const sync = devices.sync;
    if (sync && typeof sync === 'object') {
      parts.push({key: 'sync', name: 'Sync lines', word: 'Sync lines',
        readout: simulated(sync.backend) ? 'simulated' : `${sync.backend}`
          + (sync.pulse_ms ? ` · ${sync.pulse_ms} ms pulses` : ''),
        lamp: 'off'});
    }
  }
  if (systemInfo?.disk) {
    const free = systemInfo.disk.free;
    parts.push({key: 'disk', name: 'Disk', word: `Disk ${gigabytes(free)} free`,
      readout: `${gigabytes(free)} free of ${gigabytes(systemInfo.disk.total)}`,
      lamp: free < DISK_LOW_BYTES ? 'warn' : 'live'});
  } else if (systemInfo?.disk_error || systemInfo?.error) {
    parts.push({key: 'disk', name: 'Disk', word: 'Disk unknown',
      readout: systemInfo.disk_error || systemInfo.error, lamp: 'warn'});
  }
  if (p && systemInfo?.alhazen) {
    const same = p.alhazen_version === systemInfo.alhazen;
    parts.push({key: 'alhazen', name: 'alhazen', word: `alhazen ${p.alhazen_version || '?'}`,
      readout: p.alhazen_version
        ? `${p.alhazen_version} · ${same ? 'matches this dashboard' : `dashboard runs ${systemInfo.alhazen}`}`
        : 'not found in its environment',
      lamp: same ? 'live' : 'warn'});
  }
  if (uploadServers && !uploadServers.error) {
    const servers = uploadServers.servers || [];
    const chosen = servers.find((s) => s.id === uploadServers.default) || servers[0];
    parts.push({key: 'uploads', name: 'Uploads', word: 'Uploads',
      readout: chosen ? `${chosen.name} · ${chosen.protocol} · not tested here`
        : 'no upload server set up',
      lamp: 'off'});
  }
  return parts;
}

/** The rail's chip: this machine's name and the open experiment's slug. */
function renderMachineChip() {
  const p = project();
  $('machine-name').textContent = systemInfo?.machine || 'This machine';
  $('machine-experiment').textContent = p ? slugOf(p) : '';
  $('machine-lamp').className = `lamp ${connectionError ? 'bad' : (state ? 'live' : 'off')}`;
}

/** The rail's Rig group: a lamp and a few words per part of the rig. */
function renderRigLamps() {
  const parts = project() ? rigParts().filter((x) => ['display', 'tracker', 'reward', 'disk']
    .includes(x.key)) : [];
  $('rail-rig').hidden = !parts.length;
  $('rig-lamps').replaceChildren(...parts.map((part) => {
    const li = node('li', 'rig-lamp');
    const lamp = node('span', `lamp ${part.lamp}`);
    lamp.setAttribute('aria-hidden', 'true');
    li.title = part.readout;
    li.append(lamp, node('span', '', part.word));
    return li;
  }));
}

/** Session setup's Rig check: one lamp row per part, and the display's
 *  measured timing in a display window when Measure rig has timed it. */
function renderRigCheck() {
  const rows = rigParts().map((part) => {
    const li = node('li', 'check-row');
    li.dataset.part = part.key;
    const lamp = node('span', `lamp ${part.lamp}`);
    lamp.setAttribute('aria-hidden', 'true');
    li.append(lamp, node('span', 'check-name', part.name), node('span', 'check-readout', part.readout));
    return li;
  });
  $('rig-check-rows').replaceChildren(...rows);
  const timing = lastMeasured('monitor.refresh');
  $('rig-timing-wrap').hidden = !timing;
  if (timing) {
    const lines = [timing.summary || timing.word, `${timing.word.toLowerCase()} ${timing.at ? date(timing.at) : ''}`
      + ` · ${timing.title}`];
    $('rig-timing').replaceChildren(...lines.filter(Boolean).map((text, i) => node('div',
      i === lines.length - 1 ? (timing.tone === 'ok' ? 'c-good' : (timing.tone === 'bad' ? 'c-warn' : ''))
        : '', text)));
  }
}

/**
 * Fetch the selected run and draw it: status badge, summary line, stop
 * button, live-monitor link, console tail, the command that started it and
 * the media gallery. Called on every poll, so the parts the reader interacts
 * with (the console's scroll position, a playing video) are touched only
 * when their content changed.
 */
async function refreshRun() {
  const key = runId;
  const run = key ? await api('/api/runs/' + key) : null;
  // The reader picked another run while this one was loading.
  if (key !== runId) return;
  // "Active": its process is alive, so its monitor may be up and its movies
  // may still be being written.
  const active = run ? ['running', 'stopping'].includes(run.status) : false;
  $('run-status').textContent = run ? run.status.toUpperCase() : 'READY';
  $('run-status').className = 'status ' + (run?.status || '');
  let info = '';
  if (run) {
    info = who(run)
      ? `${title(run)} · ${who(run)} · ${date(run.started)}`
      : `${title(run)} · ${date(run.started)}`;
    if (seedText(run)) info += ' · ' + seedText(run);
    if (run.returncode !== null) info += ' · exit ' + run.returncode;
    if (run.error) info += ' · ' + run.error;
    if (run.finalization_error) info += ' · ' + run.finalization_error;
  }
  $('run-info').textContent = info;
  // Only the active run can be stopped; while it stops, the button waits.
  $('stop').hidden = !run || run.id !== state.active;
  $('stop').disabled = run?.status === 'stopping';
  $('stop').textContent = run?.status === 'stopping' ? 'Stopping…' : 'Stop run';
  // A Measure rig run's queue, above the tabs.
  if (window.MeasureChoice) {
    MeasureChoice.renderProgress($('measure-progress'), run?.measurement || null, {
      // Only the active run's prompt can be answered (POST /api/measure/answer).
      onAnswer: run && run.id === state.active
        ? (answer) => api('/api/measure/answer', {run: run.id, ...answer}) : null,
    });
  }
  // The Live monitor tab and its open-in-new-tab link.
  renderMonitor(run, active);
  // Why it failed, beside Start, when it is the experiment's last launch.
  renderFailure(run);
  // Console: follow the tail only if the reader was already at the bottom,
  // so scrolling up to read an earlier line is not undone by the next poll.
  const consoleEl = $('console');
  const nearBottom = consoleEl.scrollHeight - consoleEl.scrollTop - consoleEl.clientHeight < 70;
  let log;
  if (run) log = run.log || run.error || 'Waiting for output…';
  else log = 'Output will appear when a run starts.';
  if (consoleEl.textContent !== log) {
    consoleEl.replaceChildren(...consoleLines(log));
    if (nearBottom) consoleEl.scrollTop = consoleEl.scrollHeight;
  }
  // The exact argument list, quoted only where a reader would need it to
  // paste the command into a shell.
  let command = '';
  if (run) {
    const quoted = run.command.map((s) => (/[\s"']/.test(s) ? JSON.stringify(s) : s));
    command = `${run.cwd}\n\n${quoted.join(' ')}\n\nSaved in ${run.directory}`;
  }
  $('command').textContent = command;
  // Live session's bar and reports, and Results, for the run on screen.
  renderLiveBar(run, active);
  renderRunPicker(run);
  if (view === 'live') await liveModule('renderLive', run);
  if (view === 'results') await liveModule('renderResults', run);
  const artifacts = run?.artifacts || [];
  $('media-count').textContent = artifacts.length;
  // Do not replace a playing video on every poll. Defer videos until the
  // encoder closes them; an unfinished MP4 has no readable index yet.
  const visible = artifacts.filter((a) => !a.type.startsWith('video/') || !active);
  // The empty state stands in for the gallery whenever nothing is shown —
  // also while every artifact so far is a deferred video — so it follows
  // `visible`, and is set on every pass, before the early return below.
  const empty = $('gallery-empty');
  empty.hidden = visible.length > 0;
  // Its wording follows the run's situation.
  let heading;
  let detail;
  if (!run) {
    heading = 'No run yet';
    detail = '';
  } else if (active) {
    heading = 'Your experiment is working';
    detail = 'Images appear as they are written; movies when recording finishes.';
  } else if (run.status === 'failed') {
    // In the words beside Start ("Run refused", ...) when the server read why.
    heading = run.failure?.heading || 'Run failed';
    detail = 'The console has the error and the command.';
  } else {
    heading = 'No media in this run';
    detail = '';
  }
  empty.querySelector('h3').textContent = heading;
  empty.querySelector('p').textContent = detail;
  const signature = JSON.stringify([key, visible]);
  if (signature === gallerySignature) return;
  gallerySignature = signature;
  const cards = visible.map((artifact) => {
    // Each path segment is encoded on its own, so '/' stays a separator and
    // a '#' or '?' inside a file name does not end the URL. The token rides
    // in the query because an <img> cannot send a header; `v` (the file's
    // mtime) defeats the cache when a file is rewritten under the same name.
    const segments = artifact.path.split('/').map(encodeURIComponent).join('/');
    const url = `/media/${key}/${segments}`
      + `?token=${encodeURIComponent(token)}&v=${artifact.modified}`;
    const video = artifact.type.startsWith('video/');
    const figure = node('figure', 'media-card');
    const media = node(video ? 'video' : 'img');
    media.src = url;
    if (video) {
      media.controls = true;
      // Metadata only — the duration and first frame — not the whole file.
      media.preload = 'metadata';
      media.playsInline = true;
    } else {
      media.alt = artifact.path;
      media.loading = 'lazy';
      // A click or Enter opens the image at full size in the image dialog.
      media.tabIndex = 0;
      const show = () => {
        $('large-image').src = url;
        $('large-image').alt = artifact.path;
        $('large-caption').textContent = artifact.path;
        $('image-dialog').showModal();
      };
      media.addEventListener('click', show);
      media.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') show();
      });
    }
    const caption = node('figcaption');
    const title = node('span', '', artifact.path);
    const size = artifact.size > 1048576
      ? `${(artifact.size / 1048576).toFixed(1)} MB`
      : `${Math.ceil(artifact.size / 1024)} KB`;
    title.append(node('small', 'media-size', size));
    const download = node('a', '', '↓ Save');
    download.href = url;
    download.download = artifact.path.split('/').pop();
    caption.append(title, download);
    figure.append(media, caption);
    return figure;
  });
  $('gallery').replaceChildren(...cards);
}

/* ------------------------------------------------------------------ */
/* Polling and the dialogs                                             */
/* ------------------------------------------------------------------ */

/**
 * One poll: fetch the state, clear an earlier connection error, and either
 * pick a project (the remembered one, else the first) when none is shown
 * yet, or redraw the current one and its run.
 */
async function refresh() {
  state = await api('/api/state');
  $('connection').textContent = 'Connected to localhost';
  if (connectionError) {
    error('');
    connectionError = false;
  }
  if (!routed) {
    // The first answer: show the screen the address names (route()), with
    // the machine's facts for the rail already read.
    routed = true;
    await loadSystem();
    await applyRoute(route());
    return;
  }
  if (selected && !project()) {
    // The open experiment was unregistered (in another tab, say).
    leaveExperiment();
    error('This experiment is no longer registered in the workspace.');
    history.replaceState(null, '', addressOf(null));
    return;
  }
  renderState();
  // The rail's and Rig check's facts of this machine (at most every 30 s).
  await loadSystem();
  // A config added, renamed, saved, deleted or made the default on another
  // page, in a terminal or by a sync: the Run page reads the section again.
  if (selected && view === 'run' && rigSignature(project()) !== loadedRigSignature) {
    await loadRig();
  }
  if (selected) await refreshRun();
}

/** The 1.5 s polling loop. A failed poll shows the error and keeps trying:
 *  the launcher may only be restarting. */
async function poll() {
  if (shutDown) return;
  try {
    await refresh();
  } catch (e) {
    if (shutDown) return;
    $('connection').textContent = 'Connection unavailable';
    connectionError = true;
    error(e.message);
  }
  setTimeout(poll, 1500);
}

/** One line of the project dialog's findings: a label and what was found,
 *  marked good, bad or plain. */
function checkLine(term, value, mark = '') {
  const dd = node('dd', mark ? `check-${mark}` : '', value);
  return [node('dt', '', term), dd];
}

/** A registered experiment's environment, as the dialog lists it. */
function showEnvironment(p) {
  const lines = [
    ...checkLine('Interpreter', p.python, 'ok'),
    ...checkLine('alhazen', p.alhazen_version || 'unknown', p.alhazen_version ? 'ok' : 'bad'),
    ...checkLine('PsychoPy', p.psychopy_version || 'not installed', p.psychopy_version ? 'ok' : 'bad'),
    ...checkLine('Protocol', p.version ? `v${p.version}` : (p.version_error || 'unknown'),
      p.version ? 'ok' : 'bad'),
  ];
  $('project-check').replaceChildren(...lines);
  $('project-check').hidden = false;
}

let folderCheck = 0;
let folderTimer = null;
/** Registering: ask what the typed folder holds (run.py, the interpreter
 *  that would be used, whether it is registered already) and say it under
 *  the fields. Save waits for a folder that can be registered. Only the
 *  latest answer is shown. */
async function checkFolder() {
  if (editProject) return;
  const mine = ++folderCheck;
  const path = $('project-folder').value.trim();
  const box = $('project-check');
  if (!path) {
    box.hidden = true;
    $('project-save').disabled = true;
    return;
  }
  let found;
  try {
    found = await api('/api/manage/folder?' + new URLSearchParams(
      {path, python: $('project-python').value.trim()}));
  } catch (e) {
    if (mine !== folderCheck) return;
    // An older server has no check: registering still says what is wrong.
    box.hidden = true;
    $('project-save').disabled = false;
    return;
  }
  if (mine !== folderCheck || editProject) return;
  const lines = [...checkLine('Folder', found.problem && !found.run_py && !found.registered
    ? found.problem : found.path, found.run_py ? 'ok' : 'bad')];
  if (found.registered) {
    const dd = node('dd', 'check-bad', `Already registered as ${found.registered.name} `);
    const open = node('button', 'linklike', 'Open it');
    open.type = 'button';
    open.addEventListener('click', guard(async () => {
      $('project-dialog').close();
      await navigate(found.registered.id, 'general');
    }));
    dd.append(open);
    lines.push(node('dt', '', 'Workspace'), dd);
  } else if (found.run_py) {
    lines.push(...checkLine('run.py', 'found', 'ok'));
  }
  for (const near of found.nearby || []) {
    const dd = node('dd');
    const use = node('button', 'linklike', near);
    use.type = 'button';
    use.addEventListener('click', () => {
      $('project-folder').value = near;
      checkFolder();
    });
    dd.append(use);
    lines.push(node('dt', '', 'Did you mean'), dd);
  }
  if (found.python) {
    const source = {given: '', venv: ' (the folder’s .venv)', dashboard: ' (this dashboard’s Python)'};
    const missing = found.python_source === 'given' && found.problem?.includes('interpreter');
    lines.push(...checkLine('Interpreter', missing ? `${found.python} does not exist`
      : found.python + (source[found.python_source] || ''), missing ? 'bad' : 'ok'));
  }
  box.replaceChildren(...lines);
  box.hidden = false;
  $('project-save').disabled = !found.ok;
}

/** Open the project dialog: to register a new experiment, or (edit) the
 *  current one's settings. The folder is fixed once registered; the
 *  interpreter is what changes. */
function openProject(edit = false) {
  editProject = edit ? project() : null;
  $('dialog-title').textContent = edit ? 'Project settings' : 'Register an experiment';
  $('project-folder').value = editProject?.path || '';
  $('project-folder').readOnly = edit;
  $('project-python').value = editProject?.python || '';
  $('project-save').textContent = edit ? 'Save' : 'Register';
  $('project-save').disabled = !edit;
  $('project-recheck').hidden = !edit;
  $('project-danger').hidden = !edit;
  $('remove-confirm').hidden = true;
  $('dialog-error').textContent = '';
  $('project-check').hidden = true;
  if (editProject) {
    showEnvironment(editProject);
    $('project-archive').textContent = editProject.archived ? 'Restore' : 'Archive';
    $('project-archive-note').textContent = editProject.archived
      ? 'Put it back in the sidebar.'
      : 'Hide it from the sidebar; everything is kept.';
  }
  $('project-dialog').showModal();
}

/** Redraw the open experiment's page with what Project settings just read.
 *  Not while the page behind the dialog holds unsaved edits (notes, a
 *  subject being typed): redrawing would discard them unasked, so the page
 *  keeps them and shows the new facts when it is next opened. */
async function redrawAfterSettings(p) {
  if (window.WorkspaceManage?.dirty?.()) return;
  await chooseProject(p.id, view);
}

/** Save the dialog: register the folder, or register the open experiment
 *  again over its record (its notes are kept), which asks its interpreter
 *  afresh for its alhazen, PsychoPy and protocol. `stay` keeps the dialog
 *  open and shows what the environment answered. */
async function saveProject(button, stay = false) {
  const label = button.textContent;
  button.disabled = true;
  button.textContent = editProject ? 'Checking…' : 'Registering…';
  $('dialog-error').textContent = '';
  try {
    const body = {path: $('project-folder').value, python: $('project-python').value};
    const p = editProject
      ? await api('/api/projects', body)
      : await api('/api/manage/register', body);
    state = await api('/api/state');
    error('');
    projectSignature = '';
    if (stay) {
      editProject = p;
      $('project-python').value = p.python;
      showEnvironment(p);
      await redrawAfterSettings(p);
      return;
    }
    $('project-dialog').close();
    if (editProject) await redrawAfterSettings(p);
    else await navigate(p.id, 'general');
  } catch (e) {
    $('dialog-error').textContent = e.message;
  } finally {
    button.textContent = label;
    button.disabled = false;
  }
}

/* ------------------------------------------------------------------ */
/* Colour theme                                                        */
/* ------------------------------------------------------------------ */

/**
 * Apply colour theme `choice` — 'system', 'light' or 'dark' — and mark its
 * button in the sidebar. 'system' removes the page's data-theme attribute,
 * so the stylesheet's prefers-color-scheme rule decides (and follows the
 * operating system when it switches); 'light' and 'dark' set it, which the
 * stylesheet obeys over the system's setting (workspace.css, tokens).
 * `remember` stores the choice in localStorage for the next visit.
 */
function setTheme(choice, remember = true) {
  if (!THEMES.includes(choice)) throw new Error(`Unknown colour theme: ${choice}`);
  const root = document.documentElement;
  if (choice === 'system') delete root.dataset.theme;
  else root.dataset.theme = choice;
  for (const name of THEMES) {
    $(`theme-${name}`).setAttribute('aria-pressed', String(name === choice));
  }
  if (remember) localStorage.setItem(THEME_KEY, choice);
}

/** The theme remembered from the last visit, 'light' when none was; a
 *  stored value this page does not know is reported in the console and
 *  replaced by the default rather than applied half-way. */
function rememberedTheme() {
  const stored = localStorage.getItem(THEME_KEY);
  if (stored === null) return 'light';
  if (THEMES.includes(stored)) return stored;
  console.warn(`Ignoring the unknown colour theme ${JSON.stringify(stored)}`);
  return 'light';
}

const SIDEBAR_KEY = 'alhazen-workspace-sidebar';
const SIDEBAR_STATES = ['open', 'closed'];

/** Open or close the sidebar (the toggle beside the logo). The reader's
 *  choice, remembered in localStorage; the window's width never changes it.
 *  Below 861 px the sidebar is a band above the page whatever this says. */
function setSidebar(choice, remember = true) {
  if (!SIDEBAR_STATES.includes(choice)) throw new Error(`Unknown sidebar state: ${choice}`);
  document.documentElement.dataset.sidebar = choice;
  const toggle = $('sidebar-toggle');
  const open = choice === 'open';
  const words = open ? 'Close the sidebar' : 'Open the sidebar';
  toggle.setAttribute('aria-expanded', String(open));
  toggle.setAttribute('aria-label', words);
  toggle.title = words;
  if (remember) localStorage.setItem(SIDEBAR_KEY, choice);
}

/** The sidebar state remembered from the last visit. With none yet: open on
 *  a window wide enough for the rail beside Session setup's panels (1200 px
 *  and up; the Rams + Signal rail is narrower than the old sidebar, which
 *  opened from 1500 px), closed otherwise; nothing is stored until the
 *  reader chooses. An unknown stored value is reported and not applied. */
function rememberedSidebar() {
  const stored = localStorage.getItem(SIDEBAR_KEY);
  if (SIDEBAR_STATES.includes(stored)) return stored;
  if (stored !== null) console.warn(`Ignoring the unknown sidebar state ${JSON.stringify(stored)}`);
  return window.matchMedia?.('(min-width: 1200px)').matches ? 'open' : 'closed';
}

/* ------------------------------------------------------------------ */
/* Wiring                                                              */
/* ------------------------------------------------------------------ */

// The remembered theme, before the first poll draws anything else.
setTheme(rememberedTheme(), false);
for (const name of THEMES) {
  $(`theme-${name}`).addEventListener('click', () => setTheme(name));
}
// The sidebar, open or closed as the reader last left it.
setSidebar(rememberedSidebar(), false);
$('sidebar-toggle').addEventListener('click', () => {
  setSidebar(document.documentElement.dataset.sidebar === 'open' ? 'closed' : 'open');
});

$('add-project').addEventListener('click', () => openProject());
$('nav-add').addEventListener('click', () => openProject());

/* The Settings menu (bottom left): opens above its button; closes on a
   choice, Escape, or a click anywhere else. The theme buttons leave it open. */
(function setUpSettingsMenu() {
  const menu = $('settings-menu');
  const button = $('settings-open');
  const set = (open) => {
    menu.hidden = !open;
    button.setAttribute('aria-expanded', String(open));
  };
  const inside = (box, target) => {
    for (let at = target; at; at = at.parentNode) if (at === box) return true;
    return false;
  };
  button.addEventListener('click', () => set(menu.hidden));
  for (const id of ['nav-experiments', 'nav-rigs', 'nav-servers', 'nav-account']) {
    $(id).addEventListener('click', () => set(false));
  }
  document.addEventListener('click', (event) => {
    if (menu.hidden || inside(menu, event.target) || inside(button, event.target)) return;
    set(false);
  });
  document.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape' || menu.hidden) return;
    set(false);
    button.focus();
  });
}());
$('empty-add').addEventListener('click', () => openProject());
$('close-dialog').addEventListener('click', () => $('project-dialog').close());
$('close-image').addEventListener('click', () => $('image-dialog').close());
$('mode').addEventListener('change', modeChanged);
// This machine's rig: the settings' search, Reset all, Save to this
// machine's rig (asked in place first), and the way to its own editor.
$('rig-search').addEventListener('input', () => renderRig());
$('rig-reset-all').addEventListener('click', () => {
  RigEditor.resetAll(configDraft.rig);
  rigChanged();
});
$('rig-config').addEventListener('change', guard(chooseRigConfig));
$('measurements-kept-open').addEventListener('click', guard(async () => {
  const id = sessionRig?.config?.id;
  if (id) window.WorkspaceManage?.focusRig?.(id, 'measure');
  await navigate(null, 'rigs');
}));
for (const [id, kind] of [
  ['task-settings', 'task'], ['rig-machine-edit', 'rig'], ['calibration-settings', 'calibration'],
]) $(id).addEventListener('click', () => openConfig(kind));
for (const [id, action] of [['use-config', 'use'], ['update-config', 'update'], ['copy-config', 'copy']]) {
  $(id).addEventListener('click', () => saveConfig(action));
}
for (const id of ['close-config', 'cancel-config']) {
  $(id).addEventListener('click', () => $('config-dialog').close());
}
$('config-dialog').addEventListener('close', () => { configDraft = null; });
$('config-dialog').addEventListener('cancel', (event) => {
  if (configDraft?.saving) event.preventDefault();
});
$('config-form').addEventListener('submit', (event) => {
  event.preventDefault();
});
$('config-copy-name').addEventListener('keydown', (event) => {
  if (event.key !== 'Enter' || event.isComposing) return;
  event.preventDefault();
  saveConfig('copy');
});
// Headless simulate opens no window, so the PsychoPy warning follows it.
$('headless').addEventListener('change', updateLaunch);
// Mouse as gaze takes the tracker away, and with it the calibration choice.
$('mouse').addEventListener('change', () => (calibration ? renderCalibration() : updateLaunch()));
$('calibration-preset').addEventListener('change', () => {
  if (!calibration || !calibrationApplies()) return;
  const selected = $('calibration-preset').value;
  calibration.temporary = null;
  calibration.selected = Object.hasOwn(calibration.presets, selected) ? selected : '';
  renderCalibration();
});
$('params-config').addEventListener('change', guard(parameterSetChanged));
// Typing a subject or session changes the launch summary, nothing else.
$('subject').addEventListener('input', () => updateLaunch());
$('session').addEventListener('input', () => updateLaunch());
$('parameter-search').addEventListener('input', filterParameters);
$('fields-tab').addEventListener('click', guard(() => switchEditor('fields')));
$('yaml-tab').addEventListener('click', guard(() => switchEditor('yaml')));
/* The signal path's height, for the sticky instrument column under it
 * (workspace_signal.css): the column starts below the path. */
if (typeof ResizeObserver === 'function') {
  new ResizeObserver(([entry]) => {
    $('workspace').style.setProperty('--signal-h', `${Math.ceil(entry.target.offsetHeight)}px`);
  }).observe($('signal-path'));
}
// The failure under Start: its full output is the console, on Live session.
$('launch-failure-console').addEventListener('click', guard(() => outputTab('console')));
$('stop').addEventListener('click', guard(async () => {
  await api('/api/stop', {id: runId});
  await refresh();
}));

/* Not guard(): a failure here belongs in the dialog, next to the fields. */
$('project-form').addEventListener('submit', (event) => {
  event.preventDefault();
  saveProject($('project-save'));
});
$('project-recheck').addEventListener('click', () => saveProject($('project-recheck'), true));
for (const id of ['project-folder', 'project-python']) {
  $(id).addEventListener('input', () => {
    if (editProject) return;
    clearTimeout(folderTimer);
    folderTimer = setTimeout(checkFolder, 250);
  });
}
/* Archiving (or restoring) from the settings: archived, the experiment
   leaves the sidebar, so the Experiments page is shown. */
$('project-archive').addEventListener('click', async () => {
  const archived = !editProject.archived;
  try {
    await api('/api/manage/archive', {project: editProject.id, archived});
    state = await api('/api/state');
    $('project-dialog').close();
    projectSignature = '';
    if (archived) await navigate(null, null);
    else await chooseProject(editProject.id, view);
  } catch (e) {
    $('dialog-error').textContent = e.message;
  }
});

/* Unregistering is confirmed in place, saying what it does not do. */
$('remove-project').addEventListener('click', () => {
  $('remove-confirm').hidden = false;
});
$('remove-cancel').addEventListener('click', () => {
  $('remove-confirm').hidden = true;
});
$('remove-confirmed').addEventListener('click', guard(async () => {
  await api('/api/projects/remove', {id: selected});
  $('project-dialog').close();
  runId = null;
  state = await api('/api/state');
  await navigate(null, null);
}));

/* Who: the Run page's menus and the typed fields' fold. */
$('subject-record').addEventListener('change', () => identityChanged());
$('experimenter').addEventListener('change', () => identityChanged());
$('typed-identity').addEventListener('toggle', () => identityChanged());
$('initials').addEventListener('input', () => updateLaunch());
options($('sex'), [['', 'Not recorded'], ...SUBJECT_SEXES], '');

/* Back and Forward: show the screen the address now names. */
window.addEventListener('popstate', () => guard(() => applyRoute(route()))());
for (const id of ['nav-experiments', 'nav-rigs', 'nav-servers', 'nav-account', 'nav-running']) {
  $(id).addEventListener('click', (event) => {
    if (!plainClick(event)) return;
    event.preventDefault();
    const target = new URLSearchParams($(id).href.split('?')[1] || '');
    guard(() => navigate(target.get('project'), target.get('view')))();
  });
}
/* Unsaved edits on a management page: the browser asks before a reload or
 * a closed tab drops them. */
window.addEventListener('beforeunload', (event) => {
  if (window.WorkspaceManage?.dirty?.()) {
    event.preventDefault();
    event.returnValue = '';
  }
});
/* Each experiment's earlier choice of who, for this tab. */
try {
  Object.assign(identityChoice,
    JSON.parse(sessionStorage.getItem('alhazen-workspace-identity') || '{}'));
} catch (e) {
  // Only an unreadable saved value is passed over (it is a convenience, kept
  // for this tab); anything else is a bug and is thrown.
  if (!(e instanceof SyntaxError)) throw e;
  console.warn('Ignoring an unreadable saved choice of subject and experimenter', e);
}

$('launch-form').addEventListener('submit', guard(async (event) => {
  event.preventDefault();
  // The button is disabled in these states, but Enter in a field submits too.
  if (launching || (usesParameters() && (loadingConfig || loadingSchema)) || state.active) return;
  if (project().tasks_error) return;
  const mode = $('mode').value;
  // Who: a registered subject and experimenter, by their record ids (the
  // server takes the subject's ID and initials from the record), or a typed
  // subject. The initials, for the modes that show them: refused here in
  // the command line's own words before anything is sent (the server checks
  // again).
  const identity = ['run', 'test', 'simulate', 'training'].includes(mode);
  // A measurement of the subject in the chair names its subject too.
  const named = identity || measureNeed() !== 'none';
  const record = named ? chosenSubject() : null;
  const runner = ['run', 'test', 'simulate', 'measure', 'training'].includes(mode)
    ? chosenExperimenter()
    : null;
  if (identityProblem()) {
    error(identityProblem());
    return;
  }
  const initials = identity && !record
    ? checkInitials($('initials').value, namesSubject(mode))
    : {value: '', problem: ''};
  if (initials.problem) {
    error(initials.problem);
    return;
  }
  // A typed subject's age and sex, both optional; a registered subject's
  // come from its record on the server.
  const age = named && !record ? checkAge($('age').value) : {value: '', problem: ''};
  if (age.problem) {
    error(age.problem);
    return;
  }
  // The seed, for the modes that take one: empty is null, and the session
  // draws its own. Measure and the experiment's scripts take none, so they
  // send none, whatever the hidden or unused field holds.
  const isScript = project().scripts.some((s) => s.id === mode);
  const seed = mode === 'measure' || isScript
    ? {value: null, problem: ''}
    : readSeed($('seed'));
  if (seed.problem) {
    error(seed.problem);
    return;
  }
  launching = true;
  updateLaunch();
  error('');
  try {
    const request = {
      // What the launch runs, the part the duration estimate is asked about
      // too (launchDraft).
      ...launchDraft(),
      subject: record ? '' : $('subject').value,
      initials: initials.value,
      session: Number($('session').value),
      // null for an empty field (Number('') was 0, so every launch used to
      // send seed 0); see readSeed.
      seed: seed.value,
      windowed: !['movie'].includes(mode) && !isScript && $('windowed').checked,
      scale: Number($('scale').value),
      sheet: $('sheet').checked,
      columns: $('columns').value ? Number($('columns').value) : null,
      clips: $('clips').value.split(',').map((s) => s.trim()).filter(Boolean),
    };
    // The records chosen, sent only when chosen: a launch without them is
    // the typed one every earlier client sent.
    if (record) request.subject_record = record.id;
    if (runner) request.experimenter = runner.id;
    // A typed subject's age and sex, sent only when given (a registered
    // subject's come from its record on the server).
    if (age.value) request.age = age.value;
    if (named && !record && $('sex').value) request.sex = $('sex').value;
    // The Live monitor switches, only where the form shows them: any other
    // launch leaves the rig's own setting.
    if (sendsLiveStreams()) {
      request.live_streams = {
        gaze_traces: $('launch-gaze-traces').checked,
        camera: $('launch-eye-camera').checked,
      };
    }
    // Measure rig: where its prompts are answered and the parameters declared in
    // advance, to a project whose alhazen takes them (measure-answers capability).
    if (usesMeasurements() && measureAnswersAvailable()) {
      const options = measureOptionsFor(project().id);
      request.measure_answers = options.answers;
      request.measure_inputs = MeasureChoice.inputsToSend(measureState, options.values);
    }
    const run = await api('/api/runs', request);
    runId = run.id;
    // The run started from this page: Live session comes up for it at once,
    // and shows its live monitor as soon as the session opens one.
    launchedRun = run.id;
    gallerySignature = '';
    await navigate(selected, 'live');
    if (request.project === selected) {
      if (calibration?.temporary && calibrationApplies()) {
        calibration.temporary = null;
        renderCalibration();
      }
      if (sessionRig?.temporary && request.rig_values) {
        sessionRig.current = structuredClone(sessionRig.prefill);
        sessionRig.temporary = false;
        setCalibrationRig(project(), sessionRig.current, sessionRig.calibrationCatalog);
        renderRig();
      }
      if (parametersEdited && usesParameters()) await loadConfig();
    }
    await refresh();
  } finally {
    launching = false;
    updateLaunch();
  }
}));

// "All in History →" in the Recent runs heading: its address opens in a new
// tab as usual; a plain click goes there in place.
$('history-all').addEventListener('click', (event) => {
  if (!plainClick(event) || !selected) return;
  event.preventDefault();
  guard(() => navigate(selected, 'history'))();
});

// The Training panel: a ladder's stages in Task parameters' place, for
// Training mode (workspace_training.js). A choice on it redraws the form.
if (window.TrainingLadder) {
  trainingPanel = TrainingLadder.mount($('training-ladder'), {node, onChange: () => modeChanged()});
}

// The duration estimate beside the Start button: asked of the project's own
// alhazen (POST /api/estimate) whenever the form changes what would run.
// Field edits do not all pass through updateLaunch, so the form's own input
// and change events ask too; the module asks nothing while the draft is the
// one it already answered.
if (window.DurationEstimate) {
  durationEstimate = DurationEstimate.mount($('duration-estimate'), {
    read: estimateDraft,
    ask: async (draft, signal) => {
      const response = await fetch('/api/estimate', {
        method: 'POST',
        headers: {'X-Alhazen-Token': token, 'Content-Type': 'application/json'},
        body: JSON.stringify(draft),
        signal,
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || `Request failed (${response.status})`);
      return data;
    },
  });
  $('launch-form').addEventListener('input', () => durationEstimate.update());
  $('launch-form').addEventListener('change', () => durationEstimate.update());
}

/* ------------------------------------------------------------------ */
/* Shut down                                                           */
/* ------------------------------------------------------------------ */

/* Set once the server has agreed to stop: polling ends and the page shows
 * #shutdown-screen instead of connection errors. */
let shutDown = false;

/** The topbar's Shut down: a confirmation in place, refused while a session
 *  runs (the server refuses too, so a stale page cannot end one). */
function setUpShutdown() {
  const button = $('shutdown');
  const panel = $('shutdown-confirm');
  const confirmButton = $('shutdown-confirmed');
  const close = (refocus = true) => {
    panel.hidden = true;
    button.setAttribute('aria-expanded', 'false');
    if (refocus) button.focus();
  };
  const describe = () => {
    const running = Boolean(state?.active);
    const library = window.WorkspaceLibrary?.connected?.();
    $('shutdown-detail').textContent = running
      ? 'A session is running. Stop it on its Run page first; shutting down never ends a session.'
      : 'The server stops and this page stops working. Experiments, data and saved sessions are not touched.'
        + (library ? ` ${library} is told that this dashboard closed and which sessions it ran.` : '');
    confirmButton.disabled = running;
  };
  button.addEventListener('click', () => {
    if (!panel.hidden) return close();
    $('shutdown-error').hidden = true;
    describe();
    panel.hidden = false;
    button.setAttribute('aria-expanded', 'true');
    $('shutdown-cancel').focus();
  });
  $('shutdown-cancel').addEventListener('click', () => close());
  panel.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') close();
  });
  confirmButton.addEventListener('click', async () => {
    confirmButton.disabled = true;
    try {
      await api('/api/shutdown', {});
      shutDown = true;
      close(false);
      $('shutdown-screen').hidden = false;
      document.title = 'Alhazen · Shut down';
    } catch (e) {
      $('shutdown-error').textContent = e.message;
      $('shutdown-error').hidden = false;
      describe();
    }
  });
}

setUpShutdown();

poll();
