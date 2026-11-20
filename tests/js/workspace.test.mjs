/* The experiment workspace page: what it draws for a run and what it sends
 * when a run is launched. workspace_parameters.test.mjs covers the parameter
 * editor; this file covers the rest of workspace.js.
 *
 * Run: node --test "tests/js/*.test.mjs"
 */

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, it } from 'node:test';

import { loadWorkspace, plain, response, settle } from './load_workspace.mjs';

/* One of a project's `rigs` as the launcher describes it (Workspace.describe):
 * an experiment rig by default, with its project-relative path. */
function rigEntry(name, overrides = {}) {
  return {
    name: name, source: 'experiment', path: `configs/rig-${name}.yaml`,
    shadowed: false, extends: null, ...overrides,
  };
}

/* A shared rig as the launcher lists it: the absolute file the project's
 * alhazen ships. */
function sharedEntry(name, overrides = {}) {
  return rigEntry(name, {
    source: 'alhazen', path: `C:/env/alhazen/rigs/rig-${name}.yaml`, ...overrides,
  });
}

/* One registered project with one rig, one parameter file and no scripts.
 * `name` is the folder the registry recorded; `title` and `slug` are what
 * its pyproject.toml says ([tool.alhazen] title, [project] name). */
const PROJECT = Object.freeze({
  id: 'p', name: 'demo-folder', title: 'Demo task', slug: 'demo', title_error: null,
  path: 'C:/projects/demo', python: 'python', available: true,
  rigs: [rigEntry('mac')], rigs_note: null, configs: ['configs/task.yaml'], scripts: [],
  /* This machine's rig (Workspace.describe's machine_rig): the mac, set up. */
  /* The Task parameters menu as Workspace.describe derives it for a run.py
   * with one task and no PARAMETERS: each file by its short name. */
  parameter_sets: [{ label: 'task', task: null, params: 'configs/task.yaml' }],
  default_parameter_set: 'task', parameter_sets_error: null,
});

/* A rig as /api/rig returns it: its name, whose it is, the shared rig it
 * extends and its settings, merged. `null` leaves the dashboard block out, as
 * a rig written before the dashboard existed would; the model's default is
 * then off. (Not `undefined`: pageWith's destructuring default would turn
 * that into true.) */
function rig(dashboardEnabled, oldKey = false, about = {}) {
  const values = {
    monitor: {
      width_px: 1920, height_px: 1080, refresh_rate_hz: 60, width_cm: 52, distance_cm: 57,
    },
  };
  /* `oldKey`: the section under its pre-1.9 name `dashboard:`, as a project
   * whose own alhazen is older than 2.0 may still spell it. */
  if (dashboardEnabled !== null) {
    values[oldKey ? 'dashboard' : 'live_monitor'] = { enabled: dashboardEnabled };
  }
  return { name: 'mac', source: 'experiment', extends: null, values: values, ...about };
}

/* A run as /api/runs/<id> returns it, running by default. */
function runDetail(overrides) {
  return {
    id: 'r1', project: 'p', name: 'Demo task', mode: 'simulate', rig: 'machine',
    rig_name: 'mac', rig_source: 'machine', rig_changes: [],
    started: '2026-09-25T10:00:00', finished: null, status: 'running', returncode: null,
    command: ['python', 'run.py', '--mode', 'simulate'], cwd: 'C:/projects/demo',
    directory: 'C:/state/runs/r1', log: 'starting\n', artifacts: [], monitor: null,
    ...overrides,
  };
}

/* The same run as /api/state lists it (no log, artifacts or monitor). */
function summary(detail) {
  const { log, artifacts, monitor, ...rest } = detail;
  return rest;
}

const ACTIVE = ['running', 'stopping'];

/**
 * A page showing `project` (PROJECT by default) with `run` selected (or no
 * run), after one refresh: the project chosen, its rig and preset loaded,
 * the run drawn. `hash` is the opening URL's fragment, which carries the
 * token; `dashboardEnabled` is the rig's setting (null: no dashboard block).
 * `configs` adds presets beyond task.yaml (by path, as /api/config answers),
 * `rigs` rigs beyond the project's mac (by menu value, as /api/rig answers)
 * and `schemas` the per-task schemas of a project with a task table.
 * `storage` is localStorage as the page finds it when it loads, `search` the
 * address's query (default: the Run page of the experiment used last) and
 * `people` the experiment's registered subjects and experimenters.
 */
async function pageWith({
  run = null, dashboardEnabled = true, oldKey = false, hash, project = PROJECT,
  configs = {}, rigs = {}, schemas = {}, storage, search, people,
} = {}) {
  const app = loadWorkspace({ hash: hash, storage: storage, search: search });
  if (people) app.server.people = people;
  app.server.state = {
    projects: [project],
    runs: run ? [summary(run)] : [],
    active: run && ACTIVE.includes(run.status) ? run.id : null,
  };
  app.server.details = run ? { [run.id]: run } : {};
  /* The run the fake server starts on POST /api/runs (id 'launched'), so the
   * page's refresh after a launch finds it as a real launcher's would. */
  app.server.details.launched = runDetail({ id: 'launched', log: '' });
  app.server.configs = {
    'configs/task.yaml': { text: 'trials: 4\n', values: { trials: 4 } },
    ...configs,
  };
  /* The rigs the test lists come first: the first is this machine's rig
   * (load_workspace.mjs sessionRigFrom); the mac follows, as before. */
  app.server.rigs = { ...rigs };
  if (!('configs/rig-mac.yaml' in app.server.rigs)) {
    app.server.rigs['configs/rig-mac.yaml'] = rig(dashboardEnabled, oldKey);
  }
  app.server.schemas = schemas;
  await app.run('refresh()');
  await settle();
  return app;
}

/** The rig summary under the Rig menu as {label: value}: a list of labels
 *  and values since the owner asked for one (it was lines of monospace
 *  text), read the way a person reads it. */
function facts(app) {
  const list = app.byId('rig-summary').children[0];
  const found = {};
  for (let i = 0; i < list.children.length; i += 2) {
    found[list.children[i].textContent] = list.children[i + 1].textContent;
  }
  return found;
}

/** Update the selected run on the fake server and redraw it. */
async function redraw(app, run) {
  app.server.details[run.id] = run;
  app.server.state.runs = [summary(run)];
  app.server.state.active = ACTIVE.includes(run.status) ? run.id : null;
  await app.run('refresh()');
  await settle();
}

/** Submit the launch form as a click on Start would. */
async function launch(app) {
  app.byId('launch-form').fire('submit', { preventDefault() {} });
  await settle();
  await settle();
}

/** The one POST /api/runs the page made, as the server received it. */
function launched(app) {
  const posts = app.server.posted.filter((p) => p.path === '/api/runs');
  assert.equal(posts.length, 1);
  return posts[0].body;
}

/** Pick a mode as the reader would, so the form shows that mode's fields. */
function chooseMode(app, mode) {
  app.byId('mode').value = mode;
  app.run('modeChanged()');
}

/** The URLs of every /api/schema request the page made, in order. */
function schemaRequests(app) {
  return app.fetches.map((f) => f.url).filter((url) => url.startsWith('/api/schema'));
}

const MONITOR_URL = 'http://127.0.0.1:41234/?token=monitor-secret';

describe('the Live monitor on Live session', () => {
  it('frames the monitor while the run is active and goes to Live session for a run launched here',
    async () => {
      const app = await pageWith();
      const frame = app.byId('monitor-frame');
      const note = app.byId('monitor-note');
      /* No run yet: nothing to frame, and the panel says so. */
      assert.equal(frame.hidden, true);
      assert.match(note.textContent, /start a run/i);

      /* The run is launched from this page; its monitor has not opened yet:
       * Live session comes up at once, waiting for it. */
      const running = runDetail({ monitor: null });
      app.server.launch = () => ({ id: running.id });
      app.server.details[running.id] = running;
      app.server.state.runs = [summary(running)];
      app.server.state.active = running.id;
      await launch(app);
      await settle();
      assert.equal(app.run('view'), 'live');
      assert.equal(app.byId('live-view').hidden, false);
      assert.equal(app.byId('workspace').hidden, true);
      assert.match(app.location.search, /view=live/);
      assert.equal(frame.hidden, true);
      assert.match(note.textContent, /waiting for the session to open its monitor/i);
      assert.equal(app.byId('monitor').hidden, true);

      /* The runner prints its URL: the frame loads it. */
      await redraw(app, runDetail({ monitor: MONITOR_URL }));
      assert.equal(frame.hidden, false);
      assert.equal(frame.src, MONITOR_URL);
      assert.equal(note.hidden, true);
      assert.equal(app.byId('monitor').hidden, false);
      assert.equal(app.byId('monitor').href, MONITOR_URL);

      /* The reader moves to Results; the next poll must neither bring Live
       * session back nor reload the frame (a reload would restart the
       * monitor page). */
      await app.run("navigate(selected, 'results')");
      await settle();
      const writes = [];
      let src = frame.src;
      Object.defineProperty(frame, 'src', {
        get: () => src,
        set: (value) => { writes.push(value); src = value; },
      });
      await redraw(app, runDetail({ monitor: MONITOR_URL, log: 'trial 1\n' }));
      assert.equal(app.run('view'), 'results');
      assert.deepEqual(writes, []);
    });

  it('empties the frame and points at the saved copy once the run has ended', async () => {
    const app = await pageWith({ run: runDetail({ monitor: MONITOR_URL }) });
    const frame = app.byId('monitor-frame');
    assert.equal(frame.src, MONITOR_URL);

    await redraw(app, runDetail({ monitor: MONITOR_URL, status: 'completed', returncode: 0 }));
    /* The monitor's server is gone with the session: the frame must not be
     * left to show a browser error page. */
    assert.equal(frame.hidden, true);
    assert.equal(frame.src, 'about:blank');
    const note = app.byId('monitor-note');
    assert.equal(note.hidden, false);
    assert.match(note.textContent, /closes with the session/i);
    /* The saved page under the name alhazen 2.0 writes, and the name a run
     * recorded by an older alhazen has: the history holds both kinds. */
    assert.match(note.textContent, /figures\/live_monitor\.html \(figures\/dashboard\.html by an alhazen before 2\.0\)/);
    /* Nor is a link to a dead server offered. */
    assert.equal(app.byId('monitor').hidden, true);
  });

  it('says a finished measurement run saved no copy of its monitor', async () => {
    /* A measurement run's monitor shows the eye tracker's camera, calibration
     * and accuracy check. It has no run folder, so there is no saved page to
     * point at: the note must not send the reader looking for one. */
    const app = await pageWith({ run: runDetail({ mode: 'measure', monitor: MONITOR_URL }) });
    assert.equal(app.byId('monitor-frame').src, MONITOR_URL);

    await redraw(app, runDetail({
      mode: 'measure', monitor: MONITOR_URL, status: 'completed', returncode: 0,
    }));
    const note = app.byId('monitor-note');
    assert.equal(app.byId('monitor-frame').src, 'about:blank');
    assert.equal(note.hidden, false);
    assert.match(note.textContent, /closes with the measurement run/i);
    assert.match(note.textContent, /report written beside the rig file/);
    assert.doesNotMatch(note.textContent, /figures\//);
  });

  it('is where the console and the monitor go; the media are on Results', async () => {
    const app = await pageWith();
    await app.run("outputTab('monitor')");
    await settle();
    assert.equal(app.run('view'), 'live');
    assert.equal(app.byId('live-view').hidden, false);
    await app.run("outputTab('media')");
    await settle();
    assert.equal(app.run('view'), 'results');
    assert.equal(app.byId('results-view').hidden, false);
    assert.equal(app.byId('live-view').hidden, true);
  });

  it('does not go to Live session by itself for a run picked from the history', async () => {
    const app = await pageWith({ run: runDetail({ monitor: MONITOR_URL }) });
    assert.equal(app.byId('monitor-frame').src, MONITOR_URL);
    assert.equal(app.run('view'), 'run');
    assert.equal(app.byId('live-view').hidden, true);
  });

  it('says the rig has the dashboard off while an active run shows no monitor', async () => {
    const app = await pageWith({ run: runDetail({ monitor: null }), dashboardEnabled: false });
    const note = app.byId('monitor-note');
    assert.equal(app.byId('monitor-frame').hidden, true);
    assert.match(note.textContent, /live_monitor\.enabled: false/);
    assert.match(note.textContent, /rig YAML/);
    assert.equal(facts(app)['Live monitor'], 'off');
  });

  it('treats a rig without a dashboard block as off, the model default', async () => {
    const app = await pageWith({ run: runDetail({ monitor: null }), dashboardEnabled: null });
    assert.match(app.byId('monitor-note').textContent, /live_monitor\.enabled: false/);
    assert.equal(facts(app)['Live monitor'], 'off');
  });

  it('waits for the monitor while the rig has the dashboard on', async () => {
    const app = await pageWith({ run: runDetail({ monitor: null }), dashboardEnabled: true });
    assert.match(app.byId('monitor-note').textContent, /waiting for the session/i);
    assert.equal(facts(app)['Live monitor'], 'on');
  });

  it('reads the pre-1.9 `dashboard:` rig section as the monitor setting', async () => {
    /* A project still on alhazen 1.x (1.8 knows only this spelling; 1.9 and
     * 1.10 read either): its session will bring a monitor, so the page must
     * wait for it rather than declare the rig has it off. alhazen 2.0 refuses
     * the section, but the rig is read by the project's alhazen, not the
     * workspace's, so this stays for as long as such projects are launched. */
    const on = await pageWith({ run: runDetail({ monitor: null }), dashboardEnabled: true, oldKey: true });
    assert.match(on.byId('monitor-note').textContent, /waiting for the session/i);
    assert.equal(facts(on)['Live monitor'], 'on');
    const off = await pageWith({ run: runDetail({ monitor: null }), dashboardEnabled: false, oldKey: true });
    assert.equal(facts(off)['Live monitor'], 'off');
  });
});

describe('the media gallery', () => {
  it('builds media URLs that carry the token and encode each path segment', async () => {
    const image = { path: 'sub dir/im age#1.png', size: 2048, modified: 123, type: 'image/png' };
    const app = await pageWith({
      run: runDetail({ status: 'completed', returncode: 0, artifacts: [image] }),
      /* A token with a '/' in it, decoded from the fragment as 'tok/en'. */
      hash: '#token=tok%2Fen',
    });
    const cards = app.byId('gallery').children;
    assert.equal(cards.length, 1);
    const [media, caption] = cards[0].children;
    assert.equal(media.localName, 'img');
    /* The '/' between segments stays a separator; the space and '#' inside a
     * name are escaped, and so is the token — its '/' would otherwise begin
     * a new path segment and the server would look for another run. */
    assert.equal(media.src, '/media/r1/sub%20dir/im%20age%231.png?token=tok%2Fen&v=123');
    assert.equal(media.alt, image.path);
    const download = caption.querySelector('a');
    assert.equal(download.href, media.src);
    assert.equal(download.download, 'im age#1.png');
    assert.match(caption.textContent, /2 KB/);
    assert.equal(app.byId('media-count').textContent, '1');
    assert.equal(app.byId('gallery-empty').hidden, true);
  });

  it('defers a video while the run is active and shows it once the run has ended', async () => {
    const image = { path: 'frame.png', size: 10, modified: 1, type: 'image/png' };
    const video = { path: 'clip.mp4', size: 5 * 1048576, modified: 2, type: 'video/mp4' };
    const app = await pageWith({ run: runDetail({ artifacts: [image, video] }) });
    const gallery = app.byId('gallery');
    const shown = () => gallery.children.map((card) => card.children[0].localName);
    assert.deepEqual(shown(), ['img']);
    /* The count still says what the run has produced so far. */
    assert.equal(app.byId('media-count').textContent, '2');

    await redraw(app, runDetail({ status: 'completed', returncode: 0, artifacts: [image, video] }));
    assert.deepEqual(shown(), ['img', 'video']);
    const player = gallery.children[1].children[0];
    assert.equal(player.src, '/media/r1/clip.mp4?token=test-token&v=2');
    assert.equal(player.controls, true);
    assert.equal(player.preload, 'metadata');
    assert.match(gallery.children[1].textContent, /5\.0 MB/);
  });

  it('keeps the empty state visible while the only artifact is a deferred video', async () => {
    const video = { path: 'clip.mp4', size: 5, modified: 2, type: 'video/mp4' };
    const app = await pageWith({ run: runDetail({ artifacts: [video] }) });
    const empty = app.byId('gallery-empty');
    assert.equal(app.byId('gallery').children.length, 0);
    assert.equal(empty.hidden, false);
    assert.match(empty.textContent, /your experiment is working/i);
    /* And still on the next poll, when nothing in the gallery has changed. */
    await redraw(app, runDetail({ artifacts: [video], log: 'more output\n' }));
    assert.equal(empty.hidden, false);
  });
});

describe('the run history', () => {
  const older = runDetail({
    id: 'r1', mode: 'movie', status: 'completed', returncode: 0, started: '2026-09-25T09:00:00',
  });
  const newer = runDetail({
    id: 'r2', mode: 'simulate', status: 'failed', returncode: 1, started: '2026-09-25T10:00:00',
  });

  /** PROJECT with two finished runs, listed newest first as the server does. */
  async function historyPage() {
    const app = loadWorkspace();
    app.server.state = {
      projects: [PROJECT], runs: [summary(newer), summary(older)], active: null,
    };
    app.server.details = { r1: older, r2: newer };
    app.server.configs = {
      'configs/task.yaml': { text: 'trials: 4\n', values: { trials: 4 } },
    };
    app.server.rigs = { 'configs/rig-mac.yaml': rig(true) };
    await app.run('refresh()');
    await settle();
    return app;
  }

  it('lists the runs with the selected one marked and a status badge on each', async () => {
    const app = await historyPage();
    const rows = app.byId('history').children;
    assert.equal(app.byId('history-count').textContent, '2 RUNS');
    assert.equal(rows.length, 2);
    /* The newest run is the one shown on arrival, so its row is selected. */
    assert.equal(rows[0].classList.contains('selected'), true);
    assert.equal(rows[1].classList.contains('selected'), false);
    const badge = (row) => row.querySelector('.status');
    assert.equal(badge(rows[0]).textContent, 'FAILED');
    assert.equal(badge(rows[0]).className, 'status failed');
    assert.equal(badge(rows[1]).textContent, 'COMPLETED');
    assert.equal(badge(rows[1]).className, 'status completed');
    assert.equal(rows[0].querySelector('strong').textContent, 'Simulate');
    assert.equal(rows[1].querySelector('strong').textContent, 'Record movies');
    /* A session on this machine's rig: the machine's name, never a file. */
    assert.match(rows[1].textContent, / · mac/);
    assert.doesNotMatch(rows[1].textContent, /rig-mac|\.yaml/);
    assert.equal(app.byId('run-status').textContent, 'FAILED');
    assert.equal(app.byId('run-status').className, 'status failed');
    assert.match(app.byId('run-info').textContent, /exit 1/);
  });

  it('selects the clicked run and redraws its output', async () => {
    const app = await historyPage();
    app.byId('history').children[1].fire('click');
    await settle();
    assert.equal(app.run('runId'), 'r1');
    const rows = app.byId('history').children;
    assert.equal(rows[0].classList.contains('selected'), false);
    assert.equal(rows[1].classList.contains('selected'), true);
    assert.ok(app.fetches.some((f) => f.url === '/api/runs/r1'));
    assert.equal(app.byId('run-status').textContent, 'COMPLETED');
    assert.match(app.byId('run-info').textContent, /Record movies/);
    assert.match(app.byId('run-info').textContent, /exit 0/);
  });
});

describe('launching a run', () => {
  it('sends a simulate run: identity, seed, trials, its own flags and the edited parameters',
    async () => {
      const app = await pageWith();
      chooseMode(app, 'simulate');
      app.byId('subject').value = 's01';
      app.byId('session').value = '2';
      app.byId('seed').value = '7';
      app.byId('trials').value = '3';
      app.byId('scale').value = '0.5';
      /* Hidden for simulate: whatever it holds must not reach the server. */
      app.byId('mouse').checked = true;
      await launch(app);
      assert.deepEqual(launched(app), {
        /* task is null: this project's run.py declares one task the old way. */
        project: 'p', mode: 'simulate', task: null, subject: 's01',
        /* Initials are optional in simulate; left blank, they are sent blank. */
        initials: '',
        session: 2, seed: 7, trials: 3,
        /* headless and windowed start checked in the markup. */
        headless: true, mouse: false, windowed: true,
        scale: 0.5, sheet: false, columns: null, clips: [], extra_args: '',
        /* The Task parameters entry it was launched from, for the history. */
        parameter_set: 'task',
        parameters: { trials: 4 },
        /* The chosen rig config (the default) as the Rig section holds it:
         * unchanged here. */
        rig_config: 'c-mac',
        rig_values: rig(true).values,
      });
      /* The token travels in a header, as JSON, and the page moved on to the
       * new run. */
      const post = app.fetches.find((f) => f.url === '/api/runs');
      assert.equal(post.init.method, 'POST');
      assert.equal(post.init.headers['X-Alhazen-Token'], 'test-token');
      assert.equal(post.init.headers['Content-Type'], 'application/json');
      assert.equal(app.run('runId'), 'launched');
    });

  it('sends a movie run with its scale, contact-sheet, column and clip options', async () => {
    const app = await pageWith();
    chooseMode(app, 'movie');
    app.byId('scale').value = '0.25';
    app.byId('sheet').checked = true;
    app.byId('columns').value = '3';
    app.byId('clips').value = ' fixation, target ,, ';
    await launch(app);
    const body = launched(app);
    assert.equal(body.mode, 'movie');
    assert.equal(body.scale, 0.25);
    assert.equal(body.sheet, true);
    assert.equal(body.columns, 3);
    assert.deepEqual(body.clips, ['fixation', 'target']);
    /* headless is simulate's, and a movie renders without a display. */
    assert.equal(body.headless, false);
    assert.equal(body.windowed, false);
    assert.deepEqual(body.parameters, { trials: 4 });
  });

  it('sends a discovered script its arguments, and no task parameters when it takes none',
    async () => {
      const script = {
        id: 'preview', label: 'Preview images', flags: ['--out', '--sheet'], params_flag: null,
      };
      const app = await pageWith({ project: { ...PROJECT, scripts: [script] } });
      chooseMode(app, 'preview');
      /* The field is the script's here, not run.py's, and says so. */
      assert.equal(app.byId('extra-label').textContent, 'Extra script arguments');
      /* --out is the launcher's own flag and is not offered for retyping. */
      assert.equal(app.byId('extra-help').textContent, 'Available flags: --sheet');
      assert.equal(app.byId('task-parameters').hidden, true);
      app.byId('extra-args').value = '--sheet';
      await launch(app);
      const body = launched(app);
      assert.equal(body.mode, 'preview');
      assert.equal(body.extra_args, '--sheet');
      assert.equal(body.windowed, false);
      assert.equal('parameters' in body, false);
      assert.equal('parameters_yaml' in body, false);
    });

  it('offers extra run.py arguments for a mode too, and sends what was typed', async () => {
    /* An experiment that ships several tasks needs its own --task before
     * run_experiment sees the rest; the field used to be a script's alone. */
    const app = await pageWith();
    chooseMode(app, 'simulate');
    assert.equal(app.byId('extra-label').textContent, 'Extra run.py arguments');
    const help = app.byId('extra-help').textContent;
    assert.match(help, /after the launcher’s own flags/);
    assert.match(help, /--task mib-detect/);
    assert.match(help, /--curriculum configs\/shaping\.yaml/);
    app.byId('subject').value = 's01';
    app.byId('extra-args').value = '--task mib-detect';
    await launch(app);
    const body = launched(app);
    assert.equal(body.mode, 'simulate');
    assert.equal(body.extra_args, '--task mib-detect');
    /* Switching to another project starts the field empty again: the
     * arguments were that experiment's. */
    app.run("$('extra-args').value = '--task other'");
    await app.run("chooseProject('p')");
    await settle();
    assert.equal(app.byId('extra-args').value, '');
  });
});

describe('choosing a Task parameters entry', () => {
  /* An experiment whose run.py declares two tasks and names its Task
   * parameters menu (PARAMETERS): each entry is a file AND the task it runs,
   * so there is no Task menu (the owner's request, 2026-10-06). Listed out
   * of order, as run.py may; the menu sorts them by name. */
  const TASKED = Object.freeze({
    ...PROJECT,
    tasks: [
      { name: 'mt-tuning', params: 'configs/task-tuning.yaml' },
      { name: 'mib-search', params: 'configs/task-search-rdk.yaml' },
    ],
    default_task: 'mib-search',
    configs: ['configs/task.yaml', 'configs/task-tuning.yaml', 'configs/task-search-rdk.yaml'],
    parameter_sets: [
      { label: 'Tuning', task: 'mt-tuning', params: 'configs/task-tuning.yaml' },
      { label: 'Search (RDK)', task: 'mib-search', params: 'configs/task-search-rdk.yaml' },
      { label: 'Search (base)', task: 'mib-search', params: 'configs/task.yaml' },
    ],
    default_parameter_set: 'Search (RDK)',
  });
  /* Each file and each task's model. The files hold one string each and the
   * schemas give that string a choice list, so the fields editor shows a
   * dropdown whose options say which task's model it was drawn from. */
  const CONFIGS = {
    'configs/task-tuning.yaml': { text: 'speed: fast\n', values: { speed: 'fast' } },
    'configs/task-search-rdk.yaml': { text: 'motion: moving\n', values: { motion: 'moving' } },
    'configs/task.yaml': { text: 'motion: static\n', values: { motion: 'static' } },
  };
  const SCHEMAS = {
    'mt-tuning': { properties: { speed: { enum: ['slow', 'fast'], default: 'slow' } } },
    'mib-search': { properties: { motion: { enum: ['static', 'moving'], default: 'static' } } },
  };

  /** A page on TASKED, its files and schemas served. */
  function taskedPage(options = {}) {
    return pageWith({ project: TASKED, configs: CONFIGS, schemas: SCHEMAS, ...options });
  }

  /** Choose a Task parameters entry as the reader would; let the loads finish. */
  async function chooseSet(app, label) {
    app.byId('params-config').value = label;
    app.byId('params-config').fire('change');
    await settle();
  }

  it('has no Task menu, and asks for the one schema of a project without a task table',
    async () => {
      const app = await pageWith();
      assert.equal(app.byId('task'), null);
      assert.equal(app.byId('task-field'), null);
      /* No `task` in the query: the server refuses one for such a project. */
      assert.deepEqual(schemaRequests(app), ['/api/schema?project=p']);
      assert.equal(app.byId('params-config').value, 'task');
      /* No task to name under the menu. */
      assert.equal(app.byId('parameter-set-help').hidden, true);
    });

  it('lists the entries by name, opens on the default task’s own file and asks that task’s '
    + 'schema', async () => {
    const app = await taskedPage();
    const select = app.byId('params-config');
    assert.deepEqual(select.children.map((o) => o.value),
      ['Search (base)', 'Search (RDK)', 'Tuning']);
    assert.deepEqual(select.children.map((o) => o.textContent),
      ['Search (base)', 'Search (RDK)', 'Tuning']);
    assert.equal(select.value, 'Search (RDK)');
    assert.equal(app.byId('parameter-set-help').textContent,
      'Runs the task mib-search with configs/task-search-rdk.yaml.');
    assert.deepEqual(schemaRequests(app), ['/api/schema?project=p&task=mib-search']);
    /* The editor shows that file's values with that model's choices. */
    assert.equal(app.byId('config-dialog').open, false);
    app.byId('task-settings').fire('click');
    const field = app.byId('param-0');
    assert.equal(field.localName, 'select');
    assert.deepEqual(field.children.map((o) => o.value), ['static', 'moving']);
    assert.equal(field.value, 'moving');
    assert.equal(app.byId('launch').disabled, false);
  });

  it('reloads the file, schema and fields when an entry for another task is chosen',
    async () => {
      const app = await taskedPage();
      await chooseSet(app, 'Tuning');
      assert.deepEqual(schemaRequests(app), [
        '/api/schema?project=p&task=mib-search',
        '/api/schema?project=p&task=mt-tuning',
      ]);
      /* The fields are the new task's: its file's value, its model's choices. */
      app.byId('task-settings').fire('click');
      const field = app.byId('param-0');
      assert.equal(field.localName, 'select');
      assert.deepEqual(field.children.map((o) => o.value), ['slow', 'fast']);
      assert.equal(field.value, 'fast');
      assert.deepEqual(plain(app.run('values')), { speed: 'fast' });
      assert.equal(app.byId('parameter-set-help').textContent,
        'Runs the task mt-tuning with configs/task-tuning.yaml.');
      assert.equal(app.byId('launch').disabled, false);
    });

  it('reloads only the file when another entry for the same task is chosen', async () => {
    const app = await taskedPage();
    await chooseSet(app, 'Search (base)');
    assert.deepEqual(schemaRequests(app), ['/api/schema?project=p&task=mib-search']);
    assert.deepEqual(plain(app.run('parameterValues')), { motion: 'static' });
  });

  it('runs an entry with no file on its task’s defaults, and one naming a missing file says so',
    async () => {
      const project = {
        ...TASKED,
        parameter_sets: [
          { label: 'Check', task: 'mt-tuning', params: null },
          { label: 'Search (RDK)', task: 'mib-search', params: null, missing: 'configs/gone.yaml' },
        ],
        default_parameter_set: 'Search (RDK)',
      };
      const app = await taskedPage({ project: project });
      assert.equal(app.run('parameterValues'), null);
      assert.match(app.byId('parameter-set-help').textContent, /configs\/gone\.yaml/);
      await chooseSet(app, 'Check');
      assert.equal(app.run('parameterValues'), null);
      assert.equal(
        app.byId('parameter-set-help').textContent,
        'Runs the task mt-tuning on the defaults in its code.',
      );
      assert.equal(app.fetches.filter((f) => f.url.startsWith('/api/config')).length, 0);
      chooseMode(app, 'movie');
      await launch(app);
      assert.equal(launched(app).task, 'mt-tuning');
      assert.equal('parameters' in launched(app), false);
    });

  it('sends the chosen entry’s task and label with a built-in mode, and neither with a script',
    async () => {
      const script = {
        id: 'preview', label: 'Preview images', flags: ['--out', '--sheet'], params_flag: null,
      };
      const app = await taskedPage({ project: { ...TASKED, scripts: [script] } });
      await chooseSet(app, 'Tuning');
      chooseMode(app, 'simulate');
      /* The help does not suggest --task: the entry names the task. */
      const help = app.byId('extra-help').textContent;
      assert.doesNotMatch(help, /--task/);
      assert.match(help, /--curriculum configs\/shaping\.yaml/);
      assert.match(help, /Task parameters entry/);
      assert.doesNotMatch(app.byId('extra-args').placeholder, /--task/);
      app.byId('subject').value = 's01';
      await launch(app);
      const body = launched(app);
      assert.equal(body.mode, 'simulate');
      assert.equal(body.task, 'mt-tuning');
      assert.equal(body.parameter_set, 'Tuning');
      assert.deepEqual(body.parameters, { speed: 'fast' });

      /* A script launch: the server refuses a task on a script, so none is
       * sent, and no entry either. */
      app.server.posted.length = 0;
      chooseMode(app, 'preview');
      await launch(app);
      assert.equal(launched(app).mode, 'preview');
      assert.equal(launched(app).task, null);
      assert.equal(launched(app).parameter_set, null);
    });

  it('takes the declared stimuli out of the task’s hands: no parameters, no task', async () => {
    /* What the server describes for an experiment that declares its stimuli
     * ([tool.alhazen] stimuli): alhazen's own Preview images. */
    const declared = {
      id: 'alhazen.preview', label: 'Preview images', module: 'alhazen',
      flags: ['--out', '--project', '--rig'], params_flag: null, rig_flag: true,
      task_free: true, error: null,
    };
    const app = await taskedPage({ project: { ...TASKED, scripts: [declared] } });
    /* The menu is sorted by name now, and still opens on Preview images. */
    assert.equal(app.byId('mode').value, 'alhazen.preview');
    chooseMode(app, 'alhazen.preview');
    assert.equal(app.byId('task-parameters').hidden, true);
    /* The flags the launcher sets are not offered for retyping. */
    assert.equal(app.byId('extra-help').textContent, 'Available flags: none');
    await launch(app);
    const body = launched(app);
    assert.equal(body.mode, 'alhazen.preview');
    assert.equal(body.task, null);
    assert.equal(body.parameters ?? null, null);
    assert.equal(body.parameters_yaml ?? null, null);
    /* Back on a mode that runs a task, its parameters are offered again. */
    chooseMode(app, 'simulate');
    assert.equal(app.byId('task-parameters').hidden, false);
  });

  it('names the entry after the mode in the history, and the task for an older record',
    async () => {
      const run = runDetail({
        task: 'mt-tuning', parameter_set: 'Tuning', status: 'completed', returncode: 0,
      });
      const app = await taskedPage({ run: run });
      const row = app.byId('history').children[0];
      assert.equal(row.querySelector('strong').textContent, 'Simulate · Tuning');
      assert.match(app.byId('run-info').textContent, /^Simulate · Tuning · /);
      /* A run recorded before entries had labels keeps its task's name. */
      const older = runDetail({ task: 'mt-tuning', status: 'completed', returncode: 0 });
      const before = await taskedPage({ run: older });
      assert.equal(before.byId('history').children[0].querySelector('strong').textContent,
        'Simulate · mt-tuning');
    });

  it('shows why the task table could not be read and offers no launch', async () => {
    const message = 'TASKS in run.py is not a dict literal';
    const broken = { ...PROJECT, tasks: [], default_task: null, tasks_error: message };
    const app = await pageWith({ project: broken });
    assert.equal(app.byId('parameter-set-help').hidden, false);
    assert.equal(app.byId('parameter-set-help').textContent, message);
    assert.equal(app.byId('launch').disabled, true);
    assert.match(app.byId('launch-note').textContent, /run\.py/);
    assert.match(app.byId('launch-note').textContent, new RegExp(message));
    /* No task table, so no task in the schema request either. */
    assert.deepEqual(schemaRequests(app), ['/api/schema?project=p']);
    /* Enter in a field submits past the disabled button; nothing is posted. */
    chooseMode(app, 'simulate');
    assert.equal(app.byId('launch').disabled, true);
    await launch(app);
    assert.equal(app.server.posted.filter((p) => p.path === '/api/runs').length, 0);
  });

  it('says when run.py’s PARAMETERS could not be read, and still offers the derived entries',
    async () => {
      const project = {
        ...TASKED,
        parameter_sets_error: "run.py's PARAMETERS['Main'] names a task that is not one of TASKS",
      };
      const app = await taskedPage({ project: project });
      assert.match(app.byId('parameter-set-help').textContent,
        /PARAMETERS could not be read.*names a task that is not one of TASKS/);
      assert.equal(app.byId('launch').disabled, false);
    });
});

describe('the parameter text editor', () => {
  it('is labelled for what it shows: the values as JSON, which is also YAML', async () => {
    const app = await pageWith();
    assert.equal(app.byId('yaml-tab').textContent.trim(), 'Text (YAML or JSON)');
    /* Fields → text writes the edited values out as JSON. */
    app.byId('task-settings').fire('click');
    app.byId('yaml-tab').fire('click');
    await settle();
    assert.equal(app.run('editor'), 'yaml');
    assert.equal(app.byId('parameter-yaml').hidden, false);
    assert.equal(app.byId('parameter-fields').hidden, true);
    assert.equal(app.byId('parameter-yaml').value, JSON.stringify({ trials: 4 }, null, 2));
    assert.equal(app.byId('yaml-tab').getAttribute('aria-pressed'), 'true');
  });

  it('validates YAML and applies it only to the next run',
    async () => {
      const app = await pageWith();
      app.byId('mode').value = 'simulate';
      app.run('modeChanged()');
      app.byId('task-settings').fire('click');
      app.byId('yaml-tab').fire('click');
      await settle();
      /* The reader types YAML that is not JSON; the page does not parse it. */
      app.byId('parameter-yaml').value = 'trials: 9\n';
      assert.deepEqual(plain(app.run('launchDraft().parameters')), { trials: 4 });
      app.server.reject = (url) => url === '/api/task-settings'
        ? response({ values: { trials: 9 } }) : undefined;
      app.byId('use-config').fire('click');
      await settle();
      await launch(app);
      const body = app.server.posted.find((p) => p.path === '/api/runs').body;
      assert.deepEqual(body.parameters, { trials: 9 });
      assert.deepEqual(plain(app.run('launchDraft().parameters')), { trials: 4 });
      app.byId('task-settings').fire('click');
      app.byId('yaml-tab').fire('click');
      /* Text → fields asks the server, whose YAML errors are the ones a launch
       * would raise (the fake accepts JSON, a subset of YAML). */
      app.byId('parameter-yaml').value = '{"trials": 12}';
      app.byId('fields-tab').fire('click');
      await settle();
      const parsed = app.server.posted.find((p) => p.path === '/api/parameters');
      assert.equal(parsed.body.text, '{"trials": 12}');
      assert.deepEqual(plain(app.run('values')), { trials: 12 });
      assert.equal(app.run('editor'), 'fields');
    });
});

describe('the subject’s initials', () => {
  it('are required where the subject is: run and test, not simulate', async () => {
    const app = await pageWith();
    for (const [mode, required] of [['run', true], ['test', true], ['simulate', false]]) {
      chooseMode(app, mode);
      assert.equal(app.byId('initials').required, required, mode);
      assert.equal(app.byId('identity').hidden, false, mode);
    }
    /* A mode that names no subject hides the whole row. */
    chooseMode(app, 'movie');
    assert.equal(app.byId('identity').hidden, true);
    assert.equal(app.byId('initials').required, false);
  });

  it('are sent trimmed and uppercase, as run.py records them', async () => {
    const app = await pageWith();
    chooseMode(app, 'run');
    app.byId('subject').value = 's01';
    app.byId('initials').value = ' hd ';
    await launch(app);
    assert.equal(launched(app).mode, 'run');
    assert.equal(launched(app).initials, 'HD');
  });

  it('that break the rule are refused in the command line’s words, and nothing is sent',
    async () => {
      const app = await pageWith();
      chooseMode(app, 'test');
      app.byId('subject').value = 's01';
      app.byId('initials').value = 'H1';
      await launch(app);
      assert.equal(app.server.posted.filter((p) => p.path === '/api/runs').length, 0);
      assert.equal(app.byId('error').hidden, false);
      assert.equal(
        app.byId('error').textContent, "initials must be 1 to 5 letters, such as HD; got 'H1'",
      );
      /* The reader can fix the field and try again. */
      assert.equal(app.run('launching'), false);
      assert.equal(app.byId('launch').disabled, false);
    });

  it('left out of a run are asked for, and nothing is sent', async () => {
    const app = await pageWith();
    chooseMode(app, 'run');
    app.byId('subject').value = 's01';
    await launch(app);
    assert.equal(app.server.posted.filter((p) => p.path === '/api/runs').length, 0);
    assert.equal(
      app.byId('error').textContent, 'Subject initials are required for run and test modes',
    );
  });

  it('are not checked or sent for a mode that names no subject', async () => {
    const app = await pageWith();
    chooseMode(app, 'run');
    app.byId('initials').value = '12345';  /* left over from another mode */
    chooseMode(app, 'movie');
    await launch(app);
    assert.equal(launched(app).mode, 'movie');
    assert.equal(launched(app).initials, '');
  });

  it('show who a run was for in the history and the run summary', async () => {
    const run = runDetail({
      mode: 'run', subject: 's01', session: 1, initials: 'HD', status: 'completed',
      returncode: 0,
    });
    const app = await pageWith({ run: run });
    const row = app.byId('history').children[0];
    /* The seed follows who (2.3.0: the history shows the seed each session
     * ran with; this run passed none, and its console has not said which it
     * drew). */
    assert.match(
      row.querySelector('small').textContent, / · mac · sub-s01 · HD · seed new$/,
    );
    assert.match(app.byId('run-info').textContent, /^Run experiment · sub-s01 · HD · /);
  });

  it('are left out of a run that names no subject', async () => {
    const app = await pageWith({ run: runDetail({ status: 'completed', returncode: 0 }) });
    assert.doesNotMatch(app.byId('history').children[0].textContent, /sub-/);
    assert.doesNotMatch(app.byId('run-info').textContent, /sub-/);
  });
});

describe('the random seed', () => {
  /* The field used to start at 0 and every launch sent --seed 0, so every
   * session started from the workspace drew the same trial order, jitters
   * and block order. The command line draws a fresh seed when given none;
   * the workspace now does what it does. */

  it('starts empty, says a new seed is drawn each run, and sends none', async () => {
    const app = await pageWith();
    chooseMode(app, 'simulate');
    assert.equal(app.byId('seed').value, '');
    assert.equal(app.byId('seed').placeholder, 'new each run');
    assert.match(app.byId('seed-help').textContent, /draw a new one for every run/);
    assert.match(app.byId('seed-help').textContent, /records the seed it drew/);
    await launch(app);
    assert.equal(launched(app).seed, null);
  });

  it('sends a typed seed, to repeat a session', async () => {
    const app = await pageWith();
    chooseMode(app, 'run');
    app.byId('subject').value = 's01';
    app.byId('initials').value = 'HD';
    app.byId('seed').value = ' 2718281828 ';
    await launch(app);
    assert.equal(launched(app).seed, 2718281828);
  });

  it('refuses anything but a whole number of 0 or more, and sends nothing', async () => {
    for (const typed of ['1.5', '-3', '1e3', '99999999999999999999']) {
      const app = await pageWith();
      chooseMode(app, 'simulate');
      app.byId('seed').value = typed;
      await launch(app);
      assert.equal(app.server.posted.filter((p) => p.path === '/api/runs').length, 0, typed);
      assert.equal(
        app.byId('error').textContent,
        'The random seed must be a whole number of 0 or more, or empty for a new one; '
          + `got '${typed}'`,
        typed,
      );
      assert.equal(app.run('launching'), false);
    }
  });

  it('refuses what a browser could not read as a number, rather than drawing a new seed',
    async () => {
      /* A number field holding text it cannot read reports '' and flags it;
       * read as empty, it would launch a new seed nobody asked for. */
      const app = await pageWith();
      chooseMode(app, 'simulate');
      app.byId('seed').value = '';
      app.byId('seed').validity = { badInput: true };
      await launch(app);
      assert.equal(app.server.posted.filter((p) => p.path === '/api/runs').length, 0);
      assert.equal(
        app.byId('error').textContent,
        'The random seed must be a whole number of 0 or more, or empty for a new one',
      );
    });

  it('says demo and movie use seed 0 when it is empty', async () => {
    const app = await pageWith();
    for (const mode of ['demo', 'movie']) {
      chooseMode(app, mode);
      assert.equal(app.byId('seed-fields').hidden, false, mode);
      assert.equal(app.byId('seed').placeholder, '0', mode);
      assert.match(app.byId('seed-help').textContent, /empty for seed 0/, mode);
    }
    await launch(app);
    assert.equal(launched(app).seed, null);
  });

  it('is hidden and sent as none for measure and for a script', async () => {
    const script = {
      id: 'preview', label: 'Preview images', flags: ['--out'], params_flag: null,
    };
    for (const mode of ['measure', 'preview']) {
      const app = await pageWith({ project: { ...PROJECT, scripts: [script] } });
      chooseMode(app, 'simulate');
      app.byId('seed').value = '5';  /* typed for another mode, then left */
      chooseMode(app, mode);
      assert.equal(app.byId('seed-fields').hidden, true, mode);
      assert.equal(app.byId('seed').disabled, true, mode);
      await launch(app);
      assert.equal(launched(app).seed, null, mode);
    }
  });

  it('is shown in the history and the run summary, or "new" until a session says it',
    async () => {
      const drawn = runDetail({ id: 'r3', seed: 2718281828, started: '2026-09-25T11:00:00' });
      const waiting = runDetail({ id: 'r2', seed: null, started: '2026-09-25T10:30:00' });
      /* A movie on its default seed: nothing drawn, nothing to show. */
      const movie = runDetail({
        id: 'r1', mode: 'movie', seed: null, status: 'completed', returncode: 0,
        started: '2026-09-25T10:00:00',
      });
      const app = loadWorkspace();
      app.server.state = {
        projects: [PROJECT], runs: [drawn, waiting, movie].map(summary), active: 'r3',
      };
      app.server.details = { r1: movie, r2: waiting, r3: drawn };
      app.server.configs = { 'configs/task.yaml': { text: 'trials: 4\n', values: { trials: 4 } } };
      app.server.rigs = { 'configs/rig-mac.yaml': rig(true) };
      await app.run('refresh()');
      await settle();
      const rows = app.byId('history').children.map((row) => row.querySelector('small'));
      assert.match(rows[0].textContent, / · seed 2718281828$/);
      assert.match(rows[1].textContent, / · seed new$/);
      assert.doesNotMatch(rows[2].textContent, /seed/);
      assert.match(app.byId('run-info').textContent, /^Simulate · .* · seed 2718281828$/);
    });
});

describe('a request the launcher refuses', () => {
  it('shows the server’s message in the banner and gives the launch button back', async () => {
    const app = await pageWith();
    app.byId('mode').value = 'simulate';
    app.run('modeChanged()');
    app.server.reject = (url, init) =>
      (url === '/api/runs' && init.method === 'POST'
        ? response({ error: 'Rig file is missing' }, 400)
        : undefined);
    await launch(app);
    const banner = app.byId('error');
    assert.equal(banner.hidden, false);
    assert.equal(banner.textContent, 'Rig file is missing');
    assert.equal(app.run('launching'), false);
    assert.equal(app.byId('launch').disabled, false);
    assert.equal(app.run('runId'), null);
    /* A refusal without a message still says what happened. */
    app.server.reject = (url) => (url === '/api/runs' ? response({}, 503) : undefined);
    await launch(app);
    assert.equal(banner.textContent, 'Request failed (503)');
  });

  it('reports a failed poll, keeps polling, and clears the banner once the server is back',
    async () => {
      const app = await pageWith();
      app.server.reject = (url) =>
        (url === '/api/state' ? response({ error: 'gone' }, 500) : undefined);
      await app.run('poll()');
      await settle();
      assert.equal(app.byId('connection').textContent, 'Connection unavailable');
      assert.equal(app.byId('error').hidden, false);
      assert.equal(app.byId('error').textContent, 'gone');
      assert.deepEqual(plain(app.timers.map((timer) => timer.ms)), [1500]);

      app.server.reject = () => undefined;
      await app.run('poll()');
      await settle();
      assert.equal(app.byId('error').hidden, true);
      assert.equal(app.byId('connection').textContent, 'Connected to localhost');
    });
});

describe('this machine’s rig configs in the Rig section', () => {
  /* Every session runs on one of this machine's rig configs
   * (docs/design/machine-rig-configs.md), chosen from a menu of this
   * machine's configs only, the default first chosen. The section
   * summarises the config as this session will run it, assigns the task's
   * events to lines and lets the settings be changed for this session only,
   * each change marked. */
  const LAB = {
    monitor: { width_px: 1920, height_px: 1080, refresh_rate_hz: 120, width_cm: 52, distance_cm: 57 },
    display: { backend: 'psychopy', photodiode: { corner: 'br', size_px: 60 } },
    live_monitor: { enabled: true },
    devices: { eyetracker: { backend: 'eyelink', host_ip: '100.1.1.1' }, sync: { backend: 'nidaq' } },
    data_root: 'data',
    real_data: true,
  };
  function labRig(overrides = {}) {
    const values = JSON.parse(JSON.stringify(LAB));
    const prefill = JSON.parse(JSON.stringify(LAB));
    prefill.devices.sync.event_lines = { FIX_ON: 'Dev1/port0/line0' };
    return {
      machine: { name: 'lab', file: 'C:/state/machine-rig/rig-lab.yaml', sha256: 'sha-lab', values, problem: null },
      values: prefill,
      events: ['FIX_ON', 'PAUSED', 'TRIAL_END', 'TRIAL_START'],
      task_events: ['FIX_ON', 'TRIAL_END'],
      events_source: { kind: 'last-session', label: 'as in the last session of this task on this machine (2026-10-18, test)' },
      dropped: [],
      reward_calibration: null,
      live_streams: { gaze_traces: true, camera: true },
      ...overrides,
    };
  }
  /* Three configs: lab (the default), bench, and broken, which does not load. */
  const CHOICES = [
    { id: 'c-lab', name: 'lab', default: true, problem: null },
    { id: 'c-bench', name: 'bench', default: false, problem: null },
    { id: 'c-broken', name: 'broken', default: false, problem: 'monitor.width_px: must be positive' },
  ];
  async function labPage(overrides = {}, options = {}) {
    const project = { ...PROJECT,
      machine_rig: { id: 'c-lab', name: 'lab', file: 'C:/state/machine-rig/rig-lab.yaml', sha256: 'sha-lab', data_root: 'data' },
      machine_rigs: { default: 'c-lab', configs: CHOICES } };
    const app = loadWorkspace(options);
    app.server.state = { projects: [project], runs: [], active: null };
    app.server.details = { launched: runDetail({ id: 'launched', log: '' }) };
    app.server.configs = { 'configs/task.yaml': { text: 'trials: 4\n', values: { trials: 4 } } };
    app.server.sessionRig = labRig(overrides);
    await app.run('refresh()');
    await settle();
    return app;
  }
  const rowsOf = (app) => app.byId('rig-events').querySelectorAll('tr')
    .filter((r) => r.children[0].localName === 'td')
    .map((r) => [r.children[0].textContent, r.children[1].querySelector('input').value,
      r.children[2].querySelector('input').checked]);
  async function useRigDraft(app) {
    app.server.reject = (url) => url === '/api/rig-settings' ? response({ ok: true }) : undefined;
    app.byId('use-config').fire('click');
    await settle();
  }

  it('lists this machine’s configs, the default chosen, and summarises it as the session will run it', async () => {
    const app = await labPage();
    assert.equal(app.byId('rig-machine-edit').disabled, false);
    assert.equal(app.byId('rig').localName, 'input');
    const options = app.byId('rig-config').children;
    assert.deepEqual(options.map((o) => [o.value, o.textContent, o.disabled]), [
      ['c-lab', 'lab (default)', false],
      ['c-bench', 'bench', false],
      ['c-broken', 'broken — does not load', true],
    ]);
    assert.equal(app.byId('rig-config').value, 'c-lab');
    assert.match(app.byId('rig-config-help').textContent, /broken cannot be chosen until it loads: monitor\.width_px/);
    assert.equal(facts(app).Rig, 'lab · as saved');
    assert.equal(facts(app).Screen, '1920 × 1080 px · 120 Hz');
    assert.ok(app.server.sessionRigQueries.some((q) => q.project === 'p' && q.mode === 'simulate'
      && q.config === 'c-lab'));
  });

  it('opens on the config the address names, by name or id', async () => {
    const app = await labPage({}, { search: '?view=run&rig=bench' });
    assert.equal(app.byId('rig-config').value, 'c-bench');
    assert.equal(app.server.sessionRigQueries.at(-1).config, 'c-bench');
    /* One that does not load is never chosen: the default stands in. */
    const broken = await labPage({}, { search: '?view=run&rig=c-broken' });
    assert.equal(broken.byId('rig-config').value, 'c-lab');
  });

  it('reads another config when chosen, saying the session’s changes were left behind', async () => {
    const app = await labPage();
    app.byId('rig-machine-edit').fire('click');
    const input = app.byId('rig-fields').querySelectorAll('.parameter-row')
      .find((r) => r.dataset.key === 'monitor.distance_cm').querySelector('input');
    input.value = '61';
    input.fire('input');
    input.fire('change');
    await useRigDraft(app);
    app.server.sessionRig = labRig({ config: { id: 'c-bench', name: 'bench' },
      machine: { name: 'bench', file: 'C:/state/machine-rig/configs/bench/rig-bench.yaml', sha256: 'sha-bench',
        values: JSON.parse(JSON.stringify(LAB)), problem: null } });
    app.byId('rig-config').value = 'c-bench';
    app.byId('rig-config').fire('change');
    await settle();
    assert.equal(app.server.sessionRigQueries.at(-1).config, 'c-bench');
    assert.equal(app.run('sessionRig.config.id'), 'c-bench');
    assert.equal(app.run('sessionRig.current.monitor.distance_cm'), 57);
    assert.match(app.byId('rig-note').textContent, /The 1 setting changed for this session on lab was left behind: the settings start over from bench\./);
    assert.match(app.location.search, /rig=bench/);
    app.byId('rig-machine-edit').fire('click');
    assert.equal(app.byId('config-dialog-selection').textContent, 'bench');
    app.byId('close-config').fire('click');
    chooseMode(app, 'simulate');
    await launch(app);
    assert.equal(launched(app).rig_config, 'c-bench');
  });

  it('lists the task’s own events first, with the lines carried from its last session', async () => {
    const app = await labPage();
    app.byId('rig-machine-edit').fire('click');
    assert.equal(app.byId('rig-events-wrap').hidden, false);
    assert.deepEqual(rowsOf(app).slice(0, 2), [['FIX_ON', 'Dev1/port0/line0', false], ['TRIAL_END', '', false]]);
    assert.match(app.byId('rig-events').textContent, /1 event go out on a line|1 event goes|1 event go/);
    assert.match(app.byId('rig-events').textContent, /Started as in the last session of this task/);
    /* The ones every task has are folded away, unassigned. */
    assert.match(app.byId('rig-events').textContent, /Events every task has \(2\)/);
  });

  it('sends the session’s rig, event lines and changes included, and marks each change', async () => {
    const app = await labPage();
    app.byId('rig-machine-edit').fire('click');
    const line = app.byId('rig-events').querySelectorAll('tr')
      .find((r) => r.children[0].textContent === 'TRIAL_END').children[1].querySelector('input');
    line.value = 'Dev1/port0/line3';
    line.fire('change');
    const distance = app.byId('rig-fields').querySelectorAll('.parameter-row')
      .find((r) => r.dataset.key === 'monitor.distance_cm');
    const input = distance.querySelector('input');
    input.value = '60';
    input.fire('input');
    input.fire('change');
    const marked = app.byId('rig-fields').querySelectorAll('.parameter-row.changed');
    assert.deepEqual(marked.map((r) => r.dataset.key), ['monitor.distance_cm']);
    assert.equal(facts(app).Rig, 'lab · as saved');
    await useRigDraft(app);
    assert.equal(facts(app).Rig, 'lab · 1 changed for this session');
    chooseMode(app, 'simulate');
    await launch(app);
    const sent = launched(app);
    assert.equal(sent.rig, undefined);
    assert.equal(sent.rig_values.monitor.distance_cm, 60);
    assert.deepEqual(sent.rig_values.devices.sync.event_lines,
      { FIX_ON: 'Dev1/port0/line0', TRIAL_END: 'Dev1/port0/line3' });
    assert.equal(app.run('sessionRig.current.monitor.distance_cm'), 57);
  });

  it('resets one change, and all of them', async () => {
    const app = await labPage();
    app.byId('rig-machine-edit').fire('click');
    const row = () => app.byId('rig-fields').querySelectorAll('.parameter-row')
      .find((r) => r.dataset.key === 'monitor.distance_cm');
    const input = row().querySelector('input');
    input.value = '70';
    input.fire('input');
    input.fire('change');
    row().querySelector('.rig-reset').fire('click');
    assert.equal(app.run('configDraft.rig.current.monitor.distance_cm'), 57);
    assert.equal(app.byId('rig-reset-all').disabled, true);
    const again = row().querySelector('input');
    again.value = '71';
    again.fire('input');
    again.fire('change');
    app.byId('rig-reset-all').fire('click');
    assert.equal(app.run('configDraft.rig.current.monitor.distance_cm'), 57);
    /* The event lines go back to where the session started. */
    assert.deepEqual(plain(app.run('configDraft.rig.current.devices.sync.event_lines')), { FIX_ON: 'Dev1/port0/line0' });
  });

  it('updates the selected rig with the revision opened by Settings', async () => {
    const app = await labPage();
    app.byId('rig-machine-edit').fire('click');
    const input = app.byId('rig-fields').querySelectorAll('.parameter-row')
      .find((r) => r.dataset.key === 'monitor.distance_cm').querySelector('input');
    input.value = '58';
    input.fire('input');
    input.fire('change');
    app.server.rigWrites = (path, body) => {
      if (path !== '/api/machine-rigs/save') return undefined;
      const saved = JSON.parse(JSON.stringify(body.values));
      delete saved.devices.sync.event_lines;
      const configs = CHOICES.map((c) => c.id === 'c-lab' ? { ...c, sha256: 'sha-2' } : c);
      app.server.state.projects[0].machine_rigs = { default: 'c-lab', configs };
      const rig = labRig();
      rig.machine.values = saved;
      rig.machine.sha256 = 'sha-2';
      rig.configs = configs;
      rig.values.monitor.distance_cm = saved.monitor.distance_cm;
      app.server.sessionRig = rig;
      return { configs };
    };
    app.byId('update-config').fire('click');
    await settle();
    const post = app.server.posted.find((p) => p.path === '/api/machine-rigs/save');
    assert.equal(post.body.id, 'c-lab');
    assert.equal(post.body.sha256, 'sha-lab');
    assert.equal(app.run('sessionRig.machine.sha256'), 'sha-2');
    assert.equal(facts(app).Rig, 'lab · as saved');
    assert.deepEqual(plain(app.run('sessionRig.current.devices.sync.event_lines')), { FIX_ON: 'Dev1/port0/line0' });
  });

  it('says plainly when the config changed since it was read, and saves nothing', async () => {
    const app = await labPage();
    app.byId('rig-machine-edit').fire('click');
    const input = app.byId('rig-fields').querySelectorAll('.parameter-row')
      .find((r) => r.dataset.key === 'monitor.distance_cm').querySelector('input');
    input.value = '58';
    input.fire('input');
    input.fire('change');
    app.server.rigWrites = () => ({ status: 409, json: { error: 'rig-lab.yaml changed since it was read' } });
    app.byId('update-config').fire('click');
    await settle();
    assert.match(app.byId('config-save-error').textContent, /rig-lab.yaml changed since it was read/);
    assert.equal(app.run('sessionRig.machine.sha256'), 'sha-lab');
    assert.equal(app.byId('config-dialog').open, true);
  });

  it('opens the saved config in Measure rig and offers persistent edits', async () => {
    const app = await labPage();
    app.byId('rig-machine-edit').fire('click');
    const input = app.byId('rig-fields').querySelectorAll('.parameter-row')
      .find((r) => r.dataset.key === 'monitor.distance_cm').querySelector('input');
    input.value = '59';
    input.fire('input');
    input.fire('change');
    await useRigDraft(app);
    chooseMode(app, 'measure');
    await settle();
    assert.equal(app.run('sessionRig.current.monitor.distance_cm'), 59);
    assert.equal(app.run("'rig_values' in launchDraft()"), false);
    app.byId('rig-machine-edit').fire('click');
    assert.equal(app.byId('rig-events-wrap').hidden, true);
    assert.equal(app.byId('use-config').hidden, true);
    assert.equal(app.byId('update-config').hidden, false);
    assert.match(app.byId('rig-edit-help').textContent, /Measure rig uses the saved config/);
    assert.equal(app.server.sessionRigQueries.at(-1).config, 'c-lab');
    assert.equal(app.server.sessionRigQueries.at(-1).mode, 'measure');
  });

  it('cannot launch when none of the configs loads, and says where to fix one', async () => {
    const app = loadWorkspace({});
    app.server.state = { projects: [{ ...PROJECT, machine_rig: null, machine_rigs: { default: 'c-broken',
      configs: [{ id: 'c-broken', name: 'broken', default: true, problem: 'bad monitor' }] } }], runs: [], active: null };
    app.server.configs = { 'configs/task.yaml': { text: 'trials: 4\n', values: { trials: 4 } } };
    await app.run('refresh()');
    await settle();
    assert.equal(app.byId('rig-config').children[0].disabled, true);
    assert.equal(app.byId('launch').disabled, true);
    assert.match(app.byId('launch-note').textContent, /None of this machine’s rig configs loads/);
    assert.equal(app.server.sessionRigQueries, undefined);
  });

  it('shows the add-a-config card, and no launch, until this machine has a config', async () => {
    const app = loadWorkspace({});
    app.server.state = { projects: [{ ...PROJECT, machine_rig: null }], runs: [], active: null };
    app.server.configs = { 'configs/task.yaml': { text: 'trials: 4\n', values: { trials: 4 } } };
    app.server.templates = {
      suggested: 'alhazen/mac',
      templates: [
        { id: 'alhazen/lab', label: 'alhazen/lab', kind: 'shared', name: 'lab', summary: '1920 × 1080 px · 120 Hz · eyelink', real_data: true, events: [], error: null },
        { id: 'alhazen/mac', label: 'alhazen/mac', kind: 'shared', name: 'mac', summary: '3024 × 1964 px · 120 Hz · no eye tracker', real_data: false, events: [], error: null },
      ],
    };
    await app.run('refresh()');
    await settle();
    assert.equal(app.byId('rig-config-field').hidden, true);
    assert.equal(app.byId('rig-setup').hidden, false);
    assert.match(app.byId('rig-setup').textContent, /Add this machine’s first rig config/);
    assert.equal(app.byId('launch').disabled, true);
    assert.match(app.byId('launch-note').textContent, /Add a rig config for this machine first/);
    const from = app.byId('rig-setup').querySelector('select');
    assert.equal(from.value, 'template:alhazen/mac');
    assert.match(app.byId('rig-setup').textContent, /development rig \(run mode refused\)/);
    /* Adding it reads the page again and runs on the new config. */
    app.server.rigWrites = (path, body) => {
      if (path !== '/api/machine-rigs/create') return undefined;
      app.server.state = { projects: [{ ...PROJECT, machine_rig: { id: 'c-new', name: body.name, sha256: 'sha-mac', data_root: 'data' },
        machine_rigs: { default: 'c-new', configs: [{ id: 'c-new', name: body.name, default: true, problem: null }] } }], runs: [], active: null };
      return { created: 'c-new', configs: [{ id: 'c-new', name: body.name }] };
    };
    app.server.sessionRig = labRig({ config: { id: 'c-new', name: 'mac' } });
    app.byId('rig-setup').querySelector('form').fire('submit', { preventDefault() {} });
    await settle();
    await settle();
    assert.deepEqual(plain(app.server.posted.find((p) => p.path === '/api/machine-rigs/create').body),
      { name: 'mac', template: 'alhazen/mac' });
    assert.equal(app.byId('rig-setup').hidden, true);
    assert.equal(app.byId('rig-config').value, 'c-new');
  });
});


/** Experiment `id`'s link in the rail's Experiments here (renderNav in
 *  workspace.js). */
function navGroup(app, id) {
  return app.byId('experiment-nav').children.find((g) => g.dataset.project === id);
}

/** The rail's page links for experiment `id`: the pages it shows are the open
 *  experiment's (or the last one's), so another experiment has none. */
function pageLinks(app, id) {
  return app.byId('view-nav').children.filter((a) => a.dataset.view && a.dataset.project === id);
}

/** The title of the sidebar group marked as the open experiment's. */
function sidebarTitle(app) {
  return app.byId('experiment-nav').querySelector('.current')
    .querySelector('.nav-group-title').textContent;
}

describe('the experiment’s name', () => {
  it('shows the title in the sidebar, the heading, the breadcrumb and the browser tab',
    async () => {
      const app = await pageWith();
      /* The sidebar names the open experiment above its pages. */
      assert.equal(sidebarTitle(app), 'Demo task');
      assert.equal(app.byId('project-name').textContent, 'Demo task');
      assert.equal(app.byId('breadcrumb').textContent, 'Demo task');
      /* The tab names the page too, so Back's list tells pages apart. */
      assert.equal(app.document.title, 'Session setup · Demo task · Alhazen');
      /* The slug stays visible in small print, beside the folder. */
      assert.equal(app.byId('project-slug').textContent, 'demo');
      assert.equal(app.byId('project-path').textContent, 'C:/projects/demo');
      assert.equal(app.byId('title-error').hidden, true);
      assert.equal(app.byId('project-heading').hidden, false);
    });

  it('says loudly why a declared title is not shown, and carries on under the slug',
    async () => {
      const message = 'pyproject.toml: [tool.alhazen] title must be a non-empty string';
      const app = await pageWith({
        project: { ...PROJECT, title: 'demo', title_error: message },
      });
      assert.equal(app.byId('project-name').textContent, 'demo');
      assert.equal(app.byId('title-error').hidden, false);
      assert.equal(app.byId('title-error').textContent, message);
      assert.equal(app.byId('launch').disabled, false);
    });

  it('falls back to the registered folder name from a server that sends no title', async () => {
    const { title, slug, title_error: error, ...old } = PROJECT;
    assert.ok(title && slug && error === null);
    const app = await pageWith({ project: old });
    assert.equal(app.byId('project-name').textContent, 'demo-folder');
    assert.equal(app.document.title, 'Session setup · demo-folder · Alhazen');
  });

  it('follows a title changed while the page is open', async () => {
    const app = await pageWith();
    app.server.state.projects = [{ ...PROJECT, title: 'Renamed' }];
    await app.run('refresh()');
    await settle();
    assert.equal(app.byId('breadcrumb').textContent, 'Renamed');
    assert.equal(app.document.title, 'Session setup · Renamed · Alhazen');
    assert.match(sidebarTitle(app), /Renamed/);
  });
});

describe('the launch form', () => {
  it('is laid out as Session setup: Rig check, Calibration and Session, then More options', () => {
    /* The markup itself: the ids workspace.js finds are flat in the fake
     * page, so their nesting and order are read from the file. */
    const html = readFileSync(
      new URL('../../src/alhazen/cli/assets/workspace.html', import.meta.url), 'utf8',
    );
    const at = (text) => {
      const index = html.indexOf(text);
      assert.notEqual(index, -1, text);
      return index;
    };
    assert.doesNotMatch(html, /01 — SETUP/);
    /* The signal path with Simulate first and Start, then the three panels
     * left to right, then the folded options, then the dialogs. */
    const order = [
      'id="signal-path"', 'id="simulate-first"', 'id="launch"', 'id="launch-form"',
      'id="rig-section"', 'id="rig"', 'id="rig-config"', 'id="rig-note"', 'id="rig-check-rows"',
      'id="calibration-panel"', 'id="calibration-preset"',
      'id="identity"', 'id="mode"', 'id="seed-fields"',
      'id="task-parameters"', 'id="params-config"', 'id="task-settings"', 'id="parameter-set-help"',
      'class="launch-footer"', 'id="more-options"', 'id="session"', 'id="experimenter"',
      'id="movie-options"', 'id="extra-args"', 'id="rig-summary"',
      'id="config-dialog"', 'id="fields-tab"', 'id="parameter-search"', 'id="parameter-fields"',
    ].map(at);
    assert.deepEqual(order, [...order].sort((a, b) => a - b));
    /* Every field of the launch is inside the one form. */
    const form = html.slice(at('id="launch-form"'), html.indexOf('</form>'));
    for (const id of ['mode', 'subject-record', 'session', 'seed', 'trials', 'headless', 'mouse',
      'windowed', 'extra-args', 'rig-config', 'calibration-preset', 'params-config']) {
      assert.match(form, new RegExp(`id="${id}"`), id);
    }
    /* The file menu is inside the Task parameters fieldset, so hiding or
     * disabling the fieldset takes it along; its heading is its label. */
    const fieldset = html.slice(at('id="task-parameters"'), html.indexOf('</fieldset>'));
    assert.match(fieldset, /<label for="params-config">Task parameters<\/label>/);
    assert.match(fieldset, /id="params-config"/);
    assert.doesNotMatch(html, /Parameter preset/);
    /* No Task menu: the Task parameters entry names the task (2026-10-06). */
    assert.doesNotMatch(html, /id="task"|id="task-field"/);
    /* Live session and Results follow Session setup, then the Data view's slot. */
    assert.match(html, /<div id="data-view" hidden><\/div>/);
    assert.ok(at('id="live-view"') > at('id="workspace"'));
    assert.ok(at('id="results-view"') > at('id="live-view"'));
    assert.ok(at('id="data-view"') > at('id="results-view"'));
  });
});

describe('the launch summary', () => {
  it('says in one line what the button will start, and follows the form', async () => {
    const app = await pageWith();
    chooseMode(app, 'simulate');
    assert.equal(app.byId('launch-summary').textContent, 'Simulate · task · mac · ses 1');
    app.byId('subject').value = 's01';
    app.byId('subject').fire('input');
    app.byId('session').value = '2';
    app.byId('session').fire('input');
    assert.equal(app.byId('launch-summary').textContent,
      'Simulate · task · mac · sub-s01 · ses 2');
  });
});

describe('the Mode menu', () => {
  it('lists the modes and the experiment’s scripts by name, opening on Simulate', async () => {
    const script = { id: 'movie_script', label: 'Contact sheet', flags: [], params_flag: null };
    const app = await pageWith({ project: { ...PROJECT, scripts: [script] } });
    const texts = app.byId('mode').children.map((o) => o.textContent);
    assert.deepEqual(plain(texts), [
      'Contact sheet', 'Demo', 'Record movies', 'Run experiment', 'Simulate',
      'Test session',
    ]);
    /* Where the menu opened before it was sorted: Simulate, with no preview. */
    assert.equal(app.byId('mode').value, 'simulate');
  });

  it('omits Measure rig even for a project with measurements, but still labels historical runs', async () => {
    const app = await pageWith({ project: { ...PROJECT, measurements: [{ key: 'monitor.refresh' }] } });
    assert.ok(!app.byId('mode').children.some((option) => option.value === 'measure'));
    assert.equal(app.run("title({mode: 'measure'})"), 'Measure rig');
  });
});

describe('the Task parameters menu', () => {
  /** The menu's entries as [value, text]. */
  function entries(app) {
    return app.byId('params-config').children.map((o) => [o.value, o.textContent]);
  }

  /* A run.py with one task and four files, as the server derives its menu
   * (each file by its short name; workspace.project_parameter_sets, whose
   * Python tests cover the names). */
  const FOUR = Object.freeze({
    ...PROJECT,
    configs: [
      'configs/presets/task-x.yaml', 'configs/params-fast.yml', 'configs/task-pilot.yaml',
      'configs/task.yaml',
    ],
    parameter_sets: [
      { label: 'presets/x', task: null, params: 'configs/presets/task-x.yaml' },
      { label: 'task', task: null, params: 'configs/task.yaml' },
      { label: 'fast', task: null, params: 'configs/params-fast.yml' },
      { label: 'Pilot 10', task: null, params: 'configs/task-pilot.yaml' },
    ],
    default_parameter_set: 'task',
  });

  it('lists the server’s entries sorted by name, ignoring case', async () => {
    const app = await pageWith({ project: FOUR });
    assert.deepEqual(plain(entries(app)), [
      ['fast', 'fast'],
      ['Pilot 10', 'Pilot 10'],
      ['presets/x', 'presets/x'],
      ['task', 'task'],
    ]);
    assert.equal(app.byId('config-dialog').open, false);
    assert.equal(app.byId('task-settings').disabled, false);
  });

  it('sorts numbers in number order: Block 2 before Block 10', async () => {
    const app = await pageWith({
      project: {
        ...PROJECT,
        parameter_sets: [
          { label: 'Block 10', task: null, params: 'configs/task.yaml' },
          { label: 'Block 2', task: null, params: 'configs/task.yaml' },
        ],
        default_parameter_set: 'Block 10',
      },
    });
    assert.deepEqual(plain(entries(app)).map(([value]) => value), ['Block 2', 'Block 10']);
    assert.equal(app.byId('params-config').value, 'Block 10');
  });

  it('opens on the server’s default entry, and sends its file’s parameters', async () => {
    const pilot = { text: 'trials: 2\n', values: { trials: 2 } };
    const withTask = await pageWith({ project: FOUR, configs: { 'configs/task-pilot.yaml': pilot } });
    assert.equal(withTask.byId('params-config').value, 'task');
    const without = await pageWith({
      project: {
        ...PROJECT,
        configs: ['configs/task-pilot.yaml'],
        parameter_sets: [{ label: 'pilot', task: null, params: 'configs/task-pilot.yaml' }],
        default_parameter_set: 'pilot',
      },
      configs: { 'configs/task-pilot.yaml': pilot },
    });
    assert.equal(without.byId('params-config').value, 'pilot');
    assert.deepEqual(plain(without.run('parameterValues')), { trials: 2 });
    chooseMode(without, 'movie');
    await launch(without);
    assert.deepEqual(launched(without).parameters, { trials: 2 });
    assert.equal(launched(without).parameter_set, 'pilot');
  });

  it('discards changes when the task settings dialog is cancelled',
    async () => {
      const app = await pageWith();
      app.byId('task-settings').fire('click');
      app.byId('yaml-tab').fire('click');
      await settle();
      app.byId('parameter-yaml').value = '  ';
      app.byId('cancel-config').fire('click');
      chooseMode(app, 'movie');
      await launch(app);
      assert.deepEqual(launched(app).parameters, { trials: 4 });
    });

  it('loads a task’s effective defaults only when opening Settings and preserves unedited values',
    async () => {
      const app = await pageWith({
        project: {
          ...PROJECT, configs: [], default_parameter_set: 'Task defaults',
          parameter_sets: [{label: 'Task defaults', task: null, params: null}],
        },
      });
      assert.equal(app.server.posted.some((p) => p.path === '/api/task-settings'), false);
      app.server.reject = (path, init) => {
        if (path !== '/api/task-settings') return undefined;
        const body = JSON.parse(init.body);
        return response({values: body.action === 'defaults' ? {speed: 7, contrast: 0.4} : body.values});
      };
      app.byId('task-settings').fire('click');
      await settle();
      const field = app.byId('param-0');
      field.value = '9';
      field.fire('input');
      app.byId('use-config').fire('click');
      await settle();
      assert.deepEqual(plain(app.run('parameterValues')), {speed: 9, contrast: 0.4});
    });

  it('says a project without parameter files runs on its code’s defaults, and sends none',
    async () => {
      const app = await pageWith({
        project: { ...PROJECT, configs: [], parameter_sets: [], default_parameter_set: null },
      });
      assert.deepEqual(entries(app), [['', 'Task defaults']]);
      assert.equal(app.fetches.some((f) => f.url.startsWith('/api/config')), false);
      assert.match(app.byId('parameter-set-help').textContent, /Using the task defaults/);
      app.byId('task-settings').fire('click');
      assert.equal(app.byId('update-config').hidden, true);
      app.byId('cancel-config').fire('click');
      assert.equal(app.byId('launch').disabled, false);
      chooseMode(app, 'movie');
      await launch(app);
      const body = launched(app);
      assert.equal('parameters' in body, false);
      assert.equal('parameters_yaml' in body, false);
    });
});

describe('the sidebar: Experiments, and the open experiment’s pages', () => {
  const OTHER = Object.freeze({ ...PROJECT, id: 'q', title: 'Other task', slug: 'other' });

  /** A fake workspace_data.js: records every call it gets. */
  function fakeData(app) {
    app.run(`window.WorkspaceData = {
      calls: [],
      show(project, helpers) {
        this.calls.push(['show', project.id, Object.keys(helpers).sort().join(',')]);
      },
      hide() { this.calls.push(['hide']); },
    }`);
    return () => plain(app.run('window.WorkspaceData.calls'));
  }

  /** Experiment `id`'s pages in the sidebar as [view, text, current]. */
  function pages(app, id = 'p') {
    return pageLinks(app, id).map((a) => [
      a.dataset.view, a.querySelector('.nav-label').textContent, a.getAttribute('aria-current'),
    ]);
  }

  /** Click experiment `id`'s sidebar link for page `name`, as a plain left
   *  click. */
  async function clickView(app, name, id = 'p') {
    pageLinks(app, id).find((a) => a.dataset.view === name)
      .fire('click', { preventDefault() {}, button: 0 });
    await settle();
    await settle();
  }

  it('lists the open experiment’s pages, Session setup shown, each a real address', async () => {
    const app = await pageWith();
    assert.deepEqual(plain(pages(app)), [
      ['run', 'Session setup', 'page'], ['live', 'Live session', 'false'],
      ['history', 'Sessions', 'false'], ['results', 'Results', 'false'],
      ['general', 'General', 'false'], ['data', 'Data', 'false'],
    ]);
    const links = pageLinks(app, 'p').map((a) => a.href);
    assert.deepEqual(plain(links), [
      '/?project=p&view=run', '/?project=p&view=live', '/?project=p&view=history',
      '/?project=p&view=results', '/?project=p&view=general', '/?project=p&view=data',
    ]);
    /* General and Data are set apart under a hairline. */
    const kids = app.byId('view-nav').children;
    assert.equal(kids.findIndex((a) => a.className === 'nav-rule'),
      kids.findIndex((a) => a.dataset.view === 'general') - 1);
    assert.equal(app.byId('nav-experiment').hidden, false);
    assert.equal(app.byId('nav-experiments').getAttribute('aria-current'), 'false');
    assert.equal(app.byId('workspace').hidden, false);
    assert.equal(app.byId('breadcrumb-view').textContent, '/ Session setup');
  });

  it('goes to Data and Back again, telling workspace_data.js each time', async () => {
    const app = await pageWith();
    const calls = fakeData(app);
    await clickView(app, 'data');
    assert.equal(app.location.search, '?project=p&view=data');
    assert.equal(app.byId('workspace').hidden, true);
    assert.equal(app.byId('data-view').hidden, false);
    assert.equal(app.byId('project-heading').hidden, false);
    assert.equal(app.byId('breadcrumb-view').textContent, '/ Data');
    assert.equal(app.byId('view-eyebrow').textContent, 'DATA');
    assert.deepEqual(plain(pages(app)).map(([, , current]) => current),
      ['false', 'false', 'false', 'false', 'false', 'page']);
    assert.deepEqual(calls(), [['show', 'p', 'api,error,link,node,token']]);
    /* A poll keeps the view as it is and does not show it again. */
    await app.run('refresh()');
    await settle();
    assert.equal(calls().length, 1);
    /* The browser's Back: the address changes, then the page follows it. */
    app.back();
    await settle();
    await settle();
    assert.equal(app.byId('workspace').hidden, false);
    assert.equal(app.byId('data-view').hidden, true);
    assert.equal(app.byId('view-eyebrow').textContent, 'SESSION SETUP');
    assert.deepEqual(calls(), [['show', 'p', 'api,error,link,node,token'], ['hide']]);
  });

  it('says plainly when the data view’s script is not loaded', async () => {
    const app = await pageWith();
    await clickView(app, 'data');
    assert.equal(app.byId('data-view').hidden, false);
    assert.equal(app.byId('data-view').textContent, 'Data inspection is not available');
  });

  it('hands General and History to workspace_manage.js', async () => {
    const app = await pageWith();
    app.run(`window.WorkspaceManage = {
      calls: [],
      showGeneral(target, project) { this.calls.push(['general', target.id, project.id]); },
      showHistory(target, project) { this.calls.push(['history', target.id, project.id]); },
      hide() { this.calls.push(['hide']); },
      leave: async () => true,
    }`);
    await clickView(app, 'general');
    assert.equal(app.byId('general-view').hidden, false);
    assert.equal(app.byId('workspace').hidden, true);
    await clickView(app, 'history');
    assert.equal(app.byId('history-view').hidden, false);
    assert.equal(app.byId('general-view').hidden, true);
    assert.deepEqual(plain(app.run('window.WorkspaceManage.calls')), [
      ['general', 'general-view', 'p'], ['hide'], ['history', 'history-view', 'p'],
    ]);
  });

  it('stays put when unsaved edits are kept', async () => {
    const app = await pageWith();
    app.run('window.WorkspaceManage = { leave: async () => false, hide() {} }');
    await clickView(app, 'data');
    assert.equal(app.location.search, '?view=run');
    assert.equal(app.byId('workspace').hidden, false);
  });

  it('opens the page an address names, and the remembered one when it names none',
    async () => {
      const data = await pageWith({ search: '?project=p&view=data' });
      assert.equal(data.byId('data-view').hidden, false);
      assert.equal(data.byId('workspace').hidden, true);
      const remembered = await pageWith({
        search: '?project=p', storage: { 'alhazen-workspace-view:p': 'data' },
      });
      assert.equal(remembered.byId('data-view').hidden, false);
      const unknown = await pageWith({
        search: '?project=p', storage: { 'alhazen-workspace-view:p': 'charts' },
      });
      assert.equal(unknown.byId('workspace').hidden, false);
    });

  it('keeps each experiment’s page when switching experiments', async () => {
    const app = await pageWith();
    app.server.state.projects = [PROJECT, OTHER];
    await app.run('refresh()');
    await settle();
    const calls = fakeData(app);
    await clickView(app, 'data');
    assert.equal(app.run("localStorage.getItem('alhazen-workspace-view:p')"), 'data');
    await app.run("navigate('q', 'run')");
    await settle();
    assert.equal(sidebarTitle(app), 'Other task');
    assert.equal(app.byId('workspace').hidden, false);
    assert.deepEqual(calls(), [['show', 'p', 'api,error,link,node,token'], ['hide']]);
    app.back();
    await settle();
    await settle();
    assert.equal(sidebarTitle(app), 'Demo task');
    assert.equal(app.byId('data-view').hidden, false);
  });
});

describe('the rail: Experiments here, and the pages above them', () => {
  const OTHER = Object.freeze({ ...PROJECT, id: 'q', title: 'Other task', slug: 'other' });
  const SHELVED = Object.freeze({ ...PROJECT, id: 'r', title: 'Shelved', archived: true });

  /** A page on `search` with PROJECT, OTHER and SHELVED registered. */
  async function threeExperiments(options = {}) {
    const app = await pageWith({ search: '?project=p&view=run', ...options });
    app.server.state.projects = [PROJECT, OTHER, SHELVED];
    await app.run('refresh()');
    await settle();
    return app;
  }

  /** The page links marked as the page shown, as [experiment, view]. */
  const marked = (app) => app.byId('view-nav').children
    .filter((a) => a.getAttribute && a.getAttribute('aria-current') === 'page')
    .map((a) => [a.dataset.project, a.dataset.view]);

  it('lists every experiment that is not archived, each with its version, the open one marked',
    async () => {
      const app = await threeExperiments();
      const items = app.byId('experiment-nav').children;
      assert.deepEqual(plain(items.map((g) => g.dataset.project)), ['p', 'q']);
      assert.deepEqual(plain(items.map((g) => g.querySelector('.nav-group-title').textContent)),
        ['Demo task', 'Other task']);
      assert.equal(navGroup(app, 'p').classList.contains('current'), true);
      assert.equal(navGroup(app, 'q').classList.contains('current'), false);
      assert.deepEqual(plain(marked(app)), [['p', 'run']]);
      /* Each opens its experiment on the page last used for it. */
      assert.equal(navGroup(app, 'q').href, '/?project=q&view=run');
      assert.equal(navGroup(app, 'p').querySelector('.nav-version').textContent,
        PROJECT.version ? `v${PROJECT.version}` : '');
    });

  it('lights the running experiment and its Live session, without stopping it', async () => {
    const app = await threeExperiments({ run: runDetail({ status: 'running' }) });
    assert.match(navGroup(app, 'p').querySelector('.nav-state').className, /\blive\b/);
    assert.doesNotMatch(navGroup(app, 'q').querySelector('.nav-state').className, /\blive\b/);
    assert.ok(pageLinks(app, 'p').find((a) => a.dataset.view === 'live').querySelector('.nav-lamp'));
    assert.equal(app.server.posted.length, 0);
  });

  it('opens the experiment a link goes to, and its pages follow Back and Forward',
    async () => {
      const app = await threeExperiments({ storage: { 'alhazen-workspace-view:q': 'data' } });
      assert.equal(navGroup(app, 'q').href, '/?project=q&view=data');
      navGroup(app, 'q').fire('click', { preventDefault() {}, button: 0 });
      await settle();
      await settle();
      assert.equal(app.location.search, '?project=q&view=data');
      assert.deepEqual(plain(marked(app)), [['q', 'data']]);
      assert.equal(navGroup(app, 'q').classList.contains('current'), true);
      app.back();
      await settle();
      await settle();
      assert.deepEqual(plain(marked(app)), [['p', 'run']]);
      app.forward();
      await settle();
      await settle();
      assert.equal(app.location.search, '?project=q&view=data');
      assert.deepEqual(plain(marked(app)), [['q', 'data']]);
    });

  it('shows the last experiment’s pages on the workspace’s own pages, none marked', async () => {
    const app = await threeExperiments();
    await app.run("navigate(null, 'rigs')");
    await settle();
    assert.deepEqual(plain(pageLinks(app, 'p').map((a) => a.dataset.view)),
      ['run', 'live', 'history', 'results', 'general', 'data']);
    assert.deepEqual(plain(marked(app)), []);
    assert.equal(app.byId('experiment-nav').querySelector('.current'), null);
  });

  it('adds a newly registered experiment and leaves out one archived', async () => {
    const app = await threeExperiments();
    const NEW = { ...PROJECT, id: 'n', title: 'New task' };
    app.server.state.projects = [PROJECT, OTHER, SHELVED, NEW];
    await app.run('refresh()');
    await settle();
    assert.deepEqual(plain(app.byId('experiment-nav').children.map((g) => g.dataset.project)),
      ['p', 'q', 'n']);
    app.server.state.projects = [PROJECT, { ...OTHER, archived: true }, SHELVED, NEW];
    await app.run('refresh()');
    await settle();
    assert.deepEqual(plain(app.byId('experiment-nav').children.map((g) => g.dataset.project)),
      ['p', 'n']);
  });

  it('gives keyboard focus back to the rail control a redraw replaced', async () => {
    const app = await threeExperiments();
    navGroup(app, 'q').focus();
    app.server.state.projects = [PROJECT, { ...OTHER, title: 'Renamed' }, SHELVED];
    await app.run('refresh()');
    await settle();
    assert.equal(app.document.activeElement, navGroup(app, 'q'));
    assert.match(app.document.activeElement.textContent, /Renamed/);
  });
});

describe('History: Open brings the details into view', () => {
  const HISTORY = {
    missing: [], problems: [],
    sessions: [{
      id: 'sub-01_ses-01_run-01', root: 'data', root_kind: 'data', subject: '01',
      initials: 'AB', session: '01', run: '01', date: '2026-10-01', task: 'main',
      rig: 'mac', mode: 'run', trials: 576, trials_counted: 'rows',
      experimenter: { recorded: true, name: 'Sharif' }, launch: 'l1',
    }],
    launches: [{
      id: 'l1', mode: 'simulate', parameter_set: 'Main', task: 'main', subject: '01',
      initials: 'AB', experimenter: null, rig: 'mac', started: '2026-10-01T10:00:00',
      finished: '2026-10-01T10:30:00', status: 'completed', active: false, seed: 7,
      files: [], session_folder: { root: 'data', run: 'sub-01_ses-01_run-01' },
    }],
  };
  const RUN = { path: 'data/sub-01_ses-01_run-01', problems: [], page: null, texts: [],
    files: [], files_capped: false };

  /** The History page of PROJECT, with the session's details answered by
   *  `runAnswer` (a response, or a promise of one). */
  async function historyPage(runAnswer = response(RUN)) {
    const app = await pageWith({ search: '?project=p&view=history' });
    app.server.reject = (url) => {
      if (url.startsWith('/api/manage/history')) return response(HISTORY);
      if (url.startsWith('/api/data/run')) return runAnswer;
      return undefined;
    };
    await app.run("navigate('p', 'history', {replace: true})");
    await settle();
    await settle();
    return app;
  }

  const detail = (app) => app.byId('history-view').querySelector('.m-detail');
  /** The Open button of the sessions (0) or launches (1) table. */
  const open = (app, table) => app.byId('history-view')
    .querySelectorAll('table')[table].querySelector('button');
  const scrolls = (app) => app.document.scrolledIntoView;

  it('scrolls the page to a session’s details once, and focuses them', async () => {
    const app = await historyPage();
    assert.equal(scrolls(app).length, 0);
    open(app, 0).fire('click');
    await settle();
    assert.equal(scrolls(app).length, 1);
    assert.equal(scrolls(app)[0].element, detail(app));
    assert.deepEqual(plain(scrolls(app)[0].options), { block: 'start', behavior: 'auto' });
    assert.match(detail(app).textContent, /SESSION/);
    assert.equal(app.document.activeElement, detail(app));
    assert.deepEqual(plain(app.document.focused.at(-1).options), { preventScroll: true });
    /* A poll and the filter redraw nothing that moves the page. */
    await app.run('refresh()');
    await settle();
    /* The page's filter sits in the top bar (Rams + Signal), still the page's own. */
    const search = app.byId('topbar-search').querySelector('input');
    assert.equal(app.byId('topbar-search').hidden, false);
    search.value = 'sub';
    search.fire('input');
    assert.equal(scrolls(app).length, 1);
  });

  it('scrolls to a launch’s details once, and again for each Open', async () => {
    const app = await historyPage();
    open(app, 1).fire('click');
    assert.equal(scrolls(app).length, 1);
    assert.equal(scrolls(app)[0].element, detail(app));
    assert.match(detail(app).textContent, /LAUNCH/);
    assert.equal(app.document.activeElement, detail(app));
    open(app, 1).fire('click');
    assert.equal(scrolls(app).length, 2);
  });

  it('shows a session that cannot be read as an error, in view', async () => {
    const app = await historyPage(response({ error: 'No such folder' }, 404));
    open(app, 0).fire('click');
    await settle();
    assert.equal(scrolls(app).length, 1);
    assert.match(detail(app).textContent, /No such folder/);
    assert.equal(app.document.activeElement, detail(app));
  });

  it('keeps the latest Open when an earlier session answers late', async () => {
    let answer;
    const late = new Promise((resolve) => { answer = resolve; });
    const app = await historyPage(late);
    open(app, 0).fire('click');
    await settle();
    assert.match(detail(app).textContent, /Opening the session/);
    open(app, 1).fire('click');
    answer(response(RUN));
    await settle();
    await settle();
    assert.match(detail(app).textContent, /LAUNCH/);
    assert.equal(scrolls(app).length, 2);
  });
});

describe('who: the Run page’s Subject and Experimenter', () => {
  const SUBJECT = { id: 's_1', experiment_id: 'p', code: '007', initials: 'HD', notes: null,
    extra: [], status: 'active', position: 1, revision: 1, sources: [], used: false };
  const ARCHIVED = { ...SUBJECT, id: 's_2', code: '008', status: 'archived' };
  const PERSON = { id: 'e_1a2b', name: '<img src=x onerror=alert(1)>', initials: 'ZL',
    notes: null, status: 'active', revision: 1 };
  const PEOPLE = {
    error: null, subjects: [SUBJECT, ARCHIVED], experimenters: [PERSON],
    assigned: [{ ...PERSON, assignment_status: 'active', assigned: '2026-10-07' }],
    export: null, files: null,
  };

  const texts = (select) => select.children.map((o) => o.textContent);

  it('offers the active registered subjects and assigned experimenters, as text', async () => {
    const app = await pageWith({ people: PEOPLE });
    chooseMode(app, 'run');
    assert.deepEqual(plain(texts(app.byId('subject-record'))),
      ['Choose a subject…', 'sub-007 · HD']);
    assert.deepEqual(plain(texts(app.byId('experimenter'))),
      ['Choose who runs it…', '<img src=x onerror=alert(1)> (ZL)']);
    /* A name is text: no element was made from it (the one <img> is the
     * page's own image dialog). */
    assert.deepEqual(plain(app.document.querySelectorAll('img').map((i) => i.id)),
      ['large-image']);
    assert.equal(app.byId('typed-identity').open, false);
  });

  it('asks for the subject, then the experimenter, before a run can start', async () => {
    const app = await pageWith({ people: PEOPLE });
    chooseMode(app, 'run');
    assert.equal(app.byId('launch').disabled, true);
    assert.match(app.byId('launch-note').textContent, /Choose the subject/);
    app.byId('subject-record').value = 's_1';
    app.byId('subject-record').fire('change');
    assert.equal(app.byId('launch').disabled, true);
    assert.match(app.byId('launch-note').textContent, /Choose the experimenter/);
    assert.equal(app.byId('subject').disabled, true);
    app.byId('experimenter').value = 'e_1a2b';
    app.byId('experimenter').fire('change');
    assert.equal(app.byId('launch').disabled, false);
    assert.match(app.byId('launch-summary').textContent, /sub-007 · ses 1 · by <img/);
    await launch(app);
    const body = launched(app);
    assert.equal(body.subject_record, 's_1');
    assert.equal(body.experimenter, 'e_1a2b');
    assert.equal(body.subject, '');
    assert.equal(body.initials, '');
  });

  it('still takes a typed subject, with an optional experimenter', async () => {
    const app = await pageWith({ people: PEOPLE });
    chooseMode(app, 'test');
    app.byId('typed-identity').open = true;
    app.byId('typed-identity').fire('toggle');
    app.byId('subject').value = 's99';
    app.byId('initials').value = 'ab';
    await launch(app);
    const body = launched(app);
    assert.equal(body.subject, 's99');
    assert.equal(body.initials, 'AB');
    assert.equal('subject_record' in body, false);
    assert.equal('experimenter' in body, false);
  });

  it('sends no one for a mode that names no one', async () => {
    const app = await pageWith({ people: PEOPLE });
    chooseMode(app, 'run');
    app.byId('subject-record').value = 's_1';
    app.byId('subject-record').fire('change');
    app.byId('experimenter').value = 'e_1a2b';
    app.byId('experimenter').fire('change');
    chooseMode(app, 'movie');
    assert.equal(app.byId('experimenter-field').hidden, true);
    await launch(app);
    const body = launched(app);
    assert.equal('subject_record' in body, false);
    assert.equal('experimenter' in body, false);
  });

  it('keeps each experiment’s choice apart', async () => {
    const OTHER = { ...PROJECT, id: 'q', title: 'Other task' };
    const app = await pageWith({ people: PEOPLE });
    app.server.state.projects = [PROJECT, OTHER];
    await app.run('refresh()');
    await settle();
    chooseMode(app, 'run');
    app.byId('subject-record').value = 's_1';
    app.byId('subject-record').fire('change');
    app.server.people = { ...PEOPLE, subjects: [], assigned: [] };
    await app.run("navigate('q', 'run')");
    await settle();
    await settle();
    assert.equal(app.byId('subject-record').value, '');
    app.server.people = PEOPLE;
    await app.run("navigate('p', 'run')");
    await settle();
    await settle();
    assert.equal(app.byId('subject-record').value, 's_1');
  });

  it('names a subject’s age and sex in the menu and under it', async () => {
    const OLD = new Date(Date.now() - 400 * 86400000).toISOString().slice(0, 10);
    const app = await pageWith({
      people: { ...PEOPLE, subjects: [
        { ...SUBJECT, age: '27', sex: 'prefer_not_to_say', age_recorded: OLD }, ARCHIVED] },
      project: { ...PROJECT, records_demographics: true },
    });
    chooseMode(app, 'run');
    assert.deepEqual(plain(texts(app.byId('subject-record'))),
      ['Choose a subject…', 'sub-007 · HD · 27 y · Prefer not to say']);
    assert.equal(app.byId('subject-facts').hidden, true);
    app.byId('subject-record').value = 's_1';
    app.byId('subject-record').fire('change');
    const facts = app.byId('subject-facts').textContent;
    assert.equal(app.byId('subject-facts').hidden, false);
    assert.match(facts, /Age 27/);
    assert.match(facts, new RegExp(`entered ${OLD}, over a year ago: check it`));
    assert.match(facts, /Sex Prefer not to say/);
    /* A registered subject's come from its record: none are sent. */
    app.byId('experimenter').value = 'e_1a2b';
    app.byId('experimenter').fire('change');
    await launch(app);
    const body = launched(app);
    assert.equal('age' in body || 'sex' in body, false);
  });

  it('says what is missing, and where an older alhazen keeps them', async () => {
    const app = await pageWith({
      people: PEOPLE,
      project: { ...PROJECT, records_demographics: false, alhazen_version: '2.11.0' },
    });
    chooseMode(app, 'test');
    app.byId('subject-record').value = 's_1';
    app.byId('subject-record').fire('change');
    assert.match(app.byId('subject-facts').textContent,
      /Age —\s*not recorded.*Sex —\s*not recorded.*Add them on the General page/);
    const both = await pageWith({
      people: { ...PEOPLE, subjects: [{ ...SUBJECT, age: '30', sex: 'male', age_recorded: null }] },
      project: { ...PROJECT, records_demographics: false, alhazen_version: '2.11.0' },
    });
    chooseMode(both, 'test');
    both.byId('subject-record').value = 's_1';
    both.byId('subject-record').fire('change');
    assert.match(both.byId('subject-facts').textContent,
      /date entered not known.*\(2\.11\.0\) does not write age and sex/);
  });

  it('sends a typed subject’s age and sex, and refuses a bad age before sending', async () => {
    const app = await pageWith({ people: PEOPLE });
    chooseMode(app, 'test');
    app.byId('typed-identity').open = true;
    app.byId('typed-identity').fire('toggle');
    app.byId('subject').value = 's99';
    app.byId('initials').value = 'ab';
    app.byId('age').value = '7.5';
    app.byId('sex').value = 'other';
    await launch(app);
    const body = launched(app);
    assert.equal(body.age, '7.5');
    assert.equal(body.sex, 'other');
    const bad = await pageWith({ people: PEOPLE });
    chooseMode(bad, 'test');
    bad.byId('typed-identity').open = true;
    bad.byId('typed-identity').fire('toggle');
    bad.byId('subject').value = 's99';
    bad.byId('initials').value = 'ab';
    bad.byId('age').value = '7.55';
    await launch(bad);
    assert.match(bad.byId('error').textContent, /Age must be a number of years/);
  });

  it('says when the experiment’s alhazen will not record the experimenter', async () => {
    const app = await pageWith({
      people: PEOPLE,
      project: { ...PROJECT, records_experimenter: false, alhazen_version: '2.10.0' },
    });
    chooseMode(app, 'test');
    app.byId('experimenter').value = 'e_1a2b';
    app.byId('experimenter').fire('change');
    assert.match(app.byId('identity-help').textContent,
      /\(2\.10\.0\) does not record the experimenter/);
  });
});

describe('the Settings menu and the project dialog', () => {
  it('keeps the workspace pages in a menu that opens from the bottom of the sidebar', async () => {
    const app = await pageWith();
    const menu = app.byId('settings-menu');
    const button = app.byId('settings-open');
    assert.equal(menu.hidden, true);
    button.fire('click');
    assert.equal(menu.hidden, false);
    assert.equal(button.getAttribute('aria-expanded'), 'true');
    // A click inside leaves it open; one elsewhere, or Escape, closes it.
    app.document.fire('click', { target: menu });
    assert.equal(menu.hidden, false);
    app.document.fire('click', { target: app.byId('launch') });
    assert.equal(menu.hidden, true);
    button.fire('click');
    app.document.fire('keydown', { key: 'Escape' });
    assert.equal(menu.hidden, true);
    assert.equal(button.getAttribute('aria-expanded'), 'false');
  });

  it('marks the open experiment in Experiments here, so the pages above read as its own', async () => {
    const app = await pageWith();
    const item = app.byId('experiment-nav').children.find((a) => a.dataset.project === PROJECT.id);
    assert.equal(item.classList.contains('current'), true);
    assert.equal(item.getAttribute('aria-current'), 'true');
    assert.equal(item.querySelector('.nav-tile').textContent.length, 1);
    assert.ok(app.byId('view-nav').children.filter((a) => a.dataset.view)
      .every((a) => a.dataset.project === PROJECT.id));
  });

  it('checks the folder as it is typed, and registers only one that can be', async () => {
    const app = await pageWith({ search: '' });
    app.server.folder = (path) => (path === '~/good'
      ? { path: '/home/u/good', run_py: true, registered: null, python: '/home/u/good/.venv/bin/python',
        python_source: 'venv', nearby: [], problem: null, ok: true }
      : { path: '/home/u', run_py: false, registered: null, python: null, python_source: null,
        nearby: ['/home/u/good'], problem: 'No run.py in this folder', ok: false });
    app.byId('nav-add').fire('click');
    assert.equal(app.byId('dialog-title').textContent, 'Register an experiment');
    assert.equal(app.byId('project-save').disabled, true);
    assert.equal(app.byId('project-danger').hidden, true);
    app.byId('project-folder').value = '~';
    await app.run('checkFolder()');
    const check = app.byId('project-check');
    assert.match(check.textContent, /No run\.py in this folder/);
    assert.match(check.textContent, /Did you mean/);
    assert.equal(app.byId('project-save').disabled, true);
    // The suggestion fills the folder in and is checked in turn.
    check.querySelector('.linklike').fire('click');
    await settle();
    assert.equal(app.byId('project-folder').value, '/home/u/good');
    app.byId('project-folder').value = '~/good';
    await app.run('checkFolder()');
    assert.match(check.textContent, /run\.py.*found/);
    assert.match(check.textContent, /\.venv\/bin\/python \(the folder’s \.venv\)/);
    assert.equal(app.byId('project-save').disabled, false);
  });

  it('opens an experiment’s settings with its environment, re-check, archive and unregister', async () => {
    const app = await pageWith();
    await app.run('openProject(true)');
    assert.equal(app.byId('dialog-title').textContent, 'Project settings');
    assert.equal(app.byId('project-folder').readOnly, true);
    assert.equal(app.byId('project-save').textContent, 'Save');
    assert.equal(app.byId('project-save').disabled, false);
    assert.equal(app.byId('project-recheck').hidden, false);
    assert.equal(app.byId('project-danger').hidden, false);
    assert.match(app.byId('project-check').textContent, /Interpreter/);
    assert.match(app.byId('project-check').textContent, /PsychoPy/);
  });

  it('re-checks the environment without discarding unsaved edits on the page behind', async () => {
    const app = await pageWith({ search: '?project=' + PROJECT.id + '&view=general' });
    const before = app.byId('general-view').children[0];
    await app.run('openProject(true)');
    app.run('window.WorkspaceManage.dirty = () => true');
    app.byId('project-recheck').fire('click');
    await settle();
    assert.equal(app.byId('project-dialog').open, true);
    assert.equal(app.byId('general-view').children[0], before);
    // With nothing unsaved, the page is redrawn with what the check found.
    app.run('window.WorkspaceManage.dirty = () => false');
    app.byId('project-recheck').fire('click');
    await settle();
    assert.notEqual(app.byId('general-view').children[0], before);
  });
});

describe('the Experiments page', () => {
  const OTHER = Object.freeze({
    ...PROJECT, id: 'q', title: 'Other task', slug: 'other', path: 'C:/projects/other',
    archived: true,
  });

  it('is where an address without an experiment lands', async () => {
    const app = await pageWith({ search: '' });
    assert.equal(app.byId('home-view').hidden, false);
    assert.equal(app.byId('project-heading').hidden, true);
    assert.equal(app.byId('workspace').hidden, true);
    /* The experiments stay in the sidebar, none of their pages marked. */
    assert.equal(app.byId('nav-experiment').hidden, false);
    assert.equal(app.byId('experiment-nav').querySelector('.current'), null);
    assert.equal(app.byId('experiment-nav').querySelectorAll('a[aria-current="page"]').length, 0);
    assert.equal(app.byId('nav-experiments').getAttribute('aria-current'), 'page');
    assert.equal(app.document.title, 'Experiments · Alhazen');
    /* Drawn by workspace_manage.js: one row per registered experiment. */
    const rows = app.byId('home-list').querySelectorAll('.m-exp');
    assert.equal(rows.length, 1);
    assert.match(rows[0].textContent, /Demo task/);
    assert.match(rows[0].textContent, /C:\/projects\/demo/);
  });

  it('lists archived experiments apart and leaves them out of the count', async () => {
    const app = await pageWith({ search: '' });
    app.server.state.projects = [PROJECT, OTHER];
    await app.run('refresh()');
    await settle();
    const archive = app.byId('home-list').querySelector('.m-archive');
    assert.equal(archive.hidden, false);
    assert.match(archive.textContent, /Other task/);
    assert.equal(app.byId('project-count').textContent, '1');
  });

  it('opens an experiment from its row, as a new address', async () => {
    const app = await pageWith({ search: '' });
    const run = app.byId('home-list').querySelector('a.m-action-primary');
    assert.equal(run.href, '/?project=p&view=run');
    run.fire('click', { preventDefault() {}, button: 0 });
    await settle();
    await settle();
    assert.equal(app.location.search, '?project=p&view=run');
    assert.equal(app.byId('workspace').hidden, false);
    assert.equal(app.byId('home-view').hidden, true);
  });

  it('says so when an address names an experiment that is not registered', async () => {
    const app = await pageWith({ search: '?project=gone&view=run' });
    assert.equal(app.byId('home-view').hidden, false);
    assert.match(app.byId('error').textContent, /not registered/);
    assert.equal(app.location.search, '?view=experiments');
  });

  it('shows a run in progress from every page, with a way back to it', async () => {
    const run = runDetail({ status: 'running' });
    const app = await pageWith({ run: run, search: '' });
    assert.equal(app.byId('nav-running').hidden, false);
    assert.match(app.byId('nav-running').textContent, /Running · Demo task/);
    assert.equal(app.byId('nav-running').href, '/?project=p&view=live');
    /* Leaving the Run page stopped nothing: no POST was made. */
    assert.equal(app.server.posted.length, 0);
  });
});

describe('the sidebar, open or closed', () => {
  const state = (app) => app.document.documentElement.getAttribute('data-sidebar');
  const toggle = (app) => app.byId('sidebar-toggle');

  it('opens and closes only from its toggle, and remembers the choice', async () => {
    const app = await pageWith({ storage: { 'alhazen-workspace-sidebar': 'open' } });
    assert.equal(state(app), 'open');
    assert.equal(toggle(app).getAttribute('aria-expanded'), 'true');
    assert.equal(toggle(app).getAttribute('aria-label'), 'Close the sidebar');
    toggle(app).fire('click');
    assert.equal(state(app), 'closed');
    assert.equal(toggle(app).getAttribute('aria-expanded'), 'false');
    assert.equal(toggle(app).getAttribute('aria-label'), 'Open the sidebar');
    assert.equal(app.run("localStorage.getItem('alhazen-workspace-sidebar')"), 'closed');
    toggle(app).fire('click');
    assert.equal(state(app), 'open');
    assert.equal(app.run("localStorage.getItem('alhazen-workspace-sidebar')"), 'open');
  });

  it('applies a remembered closed sidebar when the page loads', async () => {
    const app = await pageWith({ storage: { 'alhazen-workspace-sidebar': 'closed' } });
    assert.equal(state(app), 'closed');
  });

  it('starts from the window width only while nothing is remembered, and stores nothing', async () => {
    const app = await pageWith({ storage: { 'alhazen-workspace-sidebar': 'half' } });
    assert.ok(['open', 'closed'].includes(state(app)));
    assert.equal(app.run("localStorage.getItem('alhazen-workspace-sidebar')"), 'half');
  });

  it('no longer opens on hover or by the window width in its stylesheet', () => {
    const css = readFileSync(new URL('../../src/alhazen/cli/assets/workspace_split.css', import.meta.url), 'utf8');
    assert.ok(!css.includes(':not(:hover)'), 'the rail must not open on hover');
    assert.ok(!/min-width:\s*1500px/.test(css), 'the window width must not open the rail');
    assert.ok(css.includes('html[data-sidebar=closed] .nav-label'));
  });
});

describe('the colour theme', () => {
  /** The page's data-theme attribute: null means "follow the system". */
  const theme = (app) => app.document.documentElement.getAttribute('data-theme');
  const pressed = (app) => ['system', 'light', 'dark'].map(
    (name) => app.byId(`theme-${name}`).getAttribute('aria-pressed'),
  );

  it('starts light until the reader chooses, and remembers the choice', async () => {
    const app = await pageWith();
    assert.equal(theme(app), 'light');
    assert.deepEqual(pressed(app), ['false', 'true', 'false']);
    app.byId('theme-dark').fire('click');
    assert.equal(theme(app), 'dark');
    assert.deepEqual(pressed(app), ['false', 'false', 'true']);
    assert.equal(app.run("localStorage.getItem('alhazen-workspace-theme')"), 'dark');
    app.byId('theme-light').fire('click');
    assert.equal(theme(app), 'light');
    app.byId('theme-system').fire('click');
    assert.equal(theme(app), null);
    assert.equal(app.run("localStorage.getItem('alhazen-workspace-theme')"), 'system');
  });

  it('applies the remembered theme when the page loads', async () => {
    const app = await pageWith({ storage: { 'alhazen-workspace-theme': 'dark' } });
    assert.equal(theme(app), 'dark');
    assert.deepEqual(pressed(app), ['false', 'false', 'true']);
  });

  it('draws the three choices as icons that still name themselves', () => {
    const html = readFileSync(new URL('../../src/alhazen/cli/assets/workspace.html', import.meta.url), 'utf8');
    const labels = { system: 'Follow the system theme', light: 'Light theme', dark: 'Dark theme' };
    for (const [name, label] of Object.entries(labels)) {
      const button = html.match(new RegExp(`<button[^>]*id="theme-${name}"[^>]*>([\\s\\S]*?)</button>`));
      assert.ok(button, `the ${name} button is in the page`);
      assert.match(button[0], new RegExp(`aria-label="${label}"`));
      assert.match(button[0], new RegExp(`title="${label}"`));
      assert.match(button[1], /<svg[^>]*aria-hidden="true"/);
      assert.equal(button[1].replace(/<svg[\s\S]*<\/svg>/, '').trim(), '', `the ${name} button shows no text`);
    }
  });

  it('ignores a remembered theme it does not know', async () => {
    const app = await pageWith({ storage: { 'alhazen-workspace-theme': 'sepia' } });
    assert.equal(theme(app), 'light');
    assert.deepEqual(pressed(app), ['false', 'true', 'false']);
  });

  it('keeps the two copies of the dark palette in the stylesheet identical', () => {
    /* The dark colours are written twice — for "Auto" when the system is
     * dark, and for an explicit Dark — because CSS cannot share one block
     * between a media query and a plain selector. A colour changed in one
     * copy only would make Auto and Dark differ; this catches it. */
    const css = readFileSync(
      new URL('../../src/alhazen/cli/assets/workspace.css', import.meta.url), 'utf8',
    );
    const block = (marker) => {
      const start = css.indexOf(marker);
      assert.notEqual(start, -1, marker);
      const open = css.indexOf('{', start + marker.length);
      return css.slice(open + 1, css.indexOf('}', open)).trim();
    };
    const system = block(':root:not([data-theme=light])');
    const chosen = block(':root[data-theme=dark]');
    assert.match(system, /--paper:/);
    assert.equal(system, chosen);
  });

  it('keeps every text and control colour readable in both palettes', () => {
    /* WCAG AA: text needs a contrast ratio of 4.5:1 against what it is drawn
     * on; a control's edge (a field's border, the focus ring) 3:1. Both
     * palettes are Rams + Signal's (docs/design/rams-signal.md, 2026-11-19):
     * matte warm greys and one orange in light, a flat near-black in dark.
     * Orange as text is --accent-ink; the label on the orange fill is dark
     * (--on-accent), since white on that orange fails AA. Each pair below is
     * one the stylesheets really draw (text token on background token). */
    const css = readFileSync(
      new URL('../../src/alhazen/cli/assets/workspace.css', import.meta.url), 'utf8',
    );
    /** The tokens of the block that starts at `marker`, as {name: '#rrggbb'}. */
    const palette = (marker) => {
      const start = css.indexOf(marker);
      assert.notEqual(start, -1, marker);
      // The block's own brace: the search starts at the marker, which may end in it.
      const open = css.indexOf('{', start);
      const text = css.slice(open + 1, css.indexOf('}', open));
      return Object.fromEntries(
        [...text.matchAll(/--([\w-]+):\s*(#[0-9a-fA-F]{6})\b/g)].map((m) => [m[1], m[2]]),
      );
    };
    /** Relative luminance of an sRGB colour (WCAG 2 definition). */
    const luminance = (hex) => {
      const [r, g, b] = [1, 3, 5].map((i) => {
        const c = parseInt(hex.slice(i, i + 2), 16) / 255;
        return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
      });
      return 0.2126 * r + 0.7152 * g + 0.0722 * b;
    };
    const ratio = (a, b) => {
      const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
      return (hi + 0.05) / (lo + 0.05);
    };
    const TEXT = [
      ['ink', ['paper', 'surface', 'surface-2', 'surface-3', 'field', 'hover-bg', 'key']],
      ['ink-2', ['paper', 'surface', 'surface-2', 'key', 'track', 'field']],
      ['muted', ['paper', 'surface', 'surface-2', 'surface-3', 'field', 'key']],
      ['accent-ink', ['paper', 'surface', 'surface-2', 'accent-soft', 'key', 'field']],
      ['on-accent', ['accent', 'accent-hover']],
      ['selected-ink', ['selected-bg']],
      ['run-ink', ['run-bg']],
      ['ok-ink', ['ok-bg', 'surface']],
      ['live-ink', ['paper', 'surface']],
      ['bad-ink', ['bad-bg', 'surface', 'paper', 'key']],
      /* Display windows: the console, the live monitor, readouts. */
      ['console-ink', ['console-bg']],
      ['display-ink', ['display']],
      ['display-muted', ['display']],
      ['display-live', ['display']],
      ['display-warn', ['display']],
      /* The rail: its own text on its own grounds, and the form's step
       * numbers on their keys. */
      ['rail-ink', ['rail', 'rail-2', 'rail-3']],
      ['rail-muted', ['rail', 'rail-2']],
      ['node-ink', ['node']],
      /* The Run page's instrument panel: its text on its grounds, and the
       * accent, status and selection inks drawn on it. */
      ['instrument-ink', ['instrument', 'instrument-2']],
      ['instrument-muted', ['instrument', 'instrument-2']],
      ['ink', ['instrument', 'instrument-2']],
      ['muted', ['instrument', 'instrument-2']],
      ['accent-ink', ['instrument', 'instrument-2', 'selected-bg', 'rail', 'rail-2']],
      ['selected-ink', ['rail']],
      ['run-ink', ['instrument']],
      ['ok-ink', ['instrument']],
      ['bad-ink', ['instrument']],
    ];
    const EDGES = [
      ['field-border', ['field', 'surface', 'paper', 'surface-2']],
      ['focus', ['paper', 'surface', 'instrument']],
      ['field-border', ['instrument']],
    ];
    const light = palette(':root {');
    const dark = palette(':root[data-theme=dark]');
    // Rams + Signal: the warm grey page and one orange; dark is near-black.
    assert.equal(light.paper.toLowerCase(), '#e6e4df');
    assert.equal(light.field.toLowerCase(), '#ffffff');
    assert.equal(light.accent.toLowerCase(), '#f06c1e');
    assert.equal(dark.paper.toLowerCase(), '#0c0c0e');
    const low = [];
    for (const [name, colours] of [['light', light], ['dark', dark]]) {
      for (const [pairs, need] of [[TEXT, 4.5], [EDGES, 3]]) {
        for (const [fg, backgrounds] of pairs) {
          for (const bg of backgrounds) {
            // A token missing from a palette is a failure, not a skip.
            assert.ok(colours[fg] && colours[bg], `${name}: --${fg} or --${bg} is not a #rrggbb token`);
            const r = ratio(colours[fg], colours[bg]);
            if (r < need) low.push(`${name} --${fg} on --${bg}: ${r.toFixed(2)} < ${need}`);
          }
        }
      }
    }
    assert.deepEqual(low, []);
  });
});

describe('the logo', () => {
  it('is the same drawing in the sidebar and in the favicon', () => {
    /* The sidebar draws the Penrose mark inline (so it follows the page's
     * theme) and the browser tab loads favicon.svg (an image, which cannot
     * read the page's CSS): two copies of one drawing, which must not drift
     * apart. */
    const read = (name) => readFileSync(
      new URL(`../../src/alhazen/cli/assets/${name}`, import.meta.url), 'utf8',
    );
    const drawing = (text) => {
      const start = text.indexOf('<!-- LOGO-START');
      const end = text.indexOf('<!-- LOGO-END -->');
      assert.ok(start !== -1 && end > start);
      return text.slice(start, end).replace(/\s+/g, ' ');
    };
    const inline = drawing(read('workspace.html'));
    assert.equal(drawing(read('favicon.svg')), inline);
    assert.match(read('workspace.html'), /<link rel="icon" href="\/favicon.svg" type="image\/svg\+xml">/);
  });

  it('is the Penrose mark: its ink faces and its accent face', () => {
    /* The chosen mark, the Penrose "impossible A" (the same two paths the
     * Experiment Hub draws): ink faces in the text colour, then the face in
     * the accent. Pinned here so a redraw is a deliberate change. */
    const PENROSE = [
      'M7.83 56.61L11.81 49.72L11.98 49.52L12.21 49.35L12.38 49.28L12.64 49.24L20.6 49.24L16.62 42.35L16.55 42.2L16.51 42.01L16.5 41.82L16.53 41.64L16.62 41.39L26.31 24.61L26.49 24.39L26.73 24.23L26.92 24.16L27.12 24.13L27.41 24.16L27.6 24.23L27.77 24.33L27.92 24.47L28.02 24.61L37.41 40.87L44.77 40.87L27.17 10.39L4.15 50.24ZM55.59 57.61L59.27 51.24L13.24 51.24L9.57 57.61ZM26.59 40.87L30.85 33.5L27.17 27.13L19.23 40.87Z',
      'M22.91 49.24L59.27 49.24L36.26 9.39L28.9 9.39L47.38 41.39L47.45 41.55L47.49 41.75L47.5 41.95L47.46 42.14L47.34 42.41L47.14 42.64L46.89 42.79L46.7 42.85L46.52 42.87L19.23 42.87Z',
    ];
    const read = (path) => readFileSync(new URL(path, import.meta.url), 'utf8');
    const html = read('../../src/alhazen/cli/assets/workspace.html');
    const logo = html.slice(html.indexOf('<!-- LOGO-START'), html.indexOf('<!-- LOGO-END -->'));
    const markup = logo.replace(/<!--[\s\S]*?-->/g, '');
    const ours = [...markup.matchAll(/<path class="(mark-ink|mark-face)" d="([^"]+)"\/>/g)];
    assert.deepEqual(ours.map((m) => m[1]), ['mark-ink', 'mark-face']);
    assert.deepEqual(ours.map((m) => m[2]), PENROSE);
    assert.doesNotMatch(markup, /<text/);
  });
});

describe('a task table with a task that has no parameter file', () => {
  /* kde-vergence's menu (its run.py's PARAMETERS): the check task runs on no
   * file, the other two on their own files, each with a shorter twin. */
  const KDE = Object.freeze({
    ...PROJECT,
    tasks: [
      { name: 'kde-vergence-check', params: null },
      { name: 'kde-vergence-pursuit', params: 'configs/task-pursuit.yaml' },
      { name: 'kde-vergence-report', params: 'configs/task-report.yaml' },
    ],
    default_task: 'kde-vergence-check',
    configs: [
      'configs/task-pursuit-pilot.yaml', 'configs/task-pursuit.yaml',
      'configs/task-report-pilot.yaml', 'configs/task-report.yaml',
    ],
    parameter_sets: [
      { label: 'Vergence check', task: 'kde-vergence-check', params: null },
      { label: 'Pursuit', task: 'kde-vergence-pursuit', params: 'configs/task-pursuit.yaml' },
      {
        label: 'Pursuit (less trials)', task: 'kde-vergence-pursuit',
        params: 'configs/task-pursuit-pilot.yaml',
      },
      { label: 'Report', task: 'kde-vergence-report', params: 'configs/task-report.yaml' },
      {
        label: 'Report (less trials)', task: 'kde-vergence-report',
        params: 'configs/task-report-pilot.yaml',
      },
    ],
    default_parameter_set: 'Vergence check',
  });
  const CONFIGS = {
    'configs/task-pursuit-pilot.yaml': { text: 'speed: 1\n', values: { speed: 1 } },
    'configs/task-pursuit.yaml': { text: 'speed: 2\n', values: { speed: 2 } },
    'configs/task-report-pilot.yaml': { text: 'gap: 3\n', values: { gap: 3 } },
    'configs/task-report.yaml': { text: 'gap: 4\n', values: { gap: 4 } },
  };
  const SCHEMAS = {
    'kde-vergence-check': {}, 'kde-vergence-pursuit': {}, 'kde-vergence-report': {},
  };

  async function kdePage() {
    const app = await pageWith({ project: KDE, configs: CONFIGS, schemas: SCHEMAS });
    chooseMode(app, 'movie');
    return app;
  }

  async function chooseSet(app, label) {
    app.byId('params-config').value = label;
    app.byId('params-config').fire('change');
    await settle();
  }

  /** Launch, and return what was posted; clears earlier posts first. */
  async function launchBody(app) {
    app.server.posted.length = 0;
    await launch(app);
    return launched(app);
  }

  it('opens on the check, with no file, and launches it without parameters', async () => {
    const app = await kdePage();
    const menu = app.byId('params-config');
    assert.equal(menu.value, 'Vergence check');
    assert.deepEqual(plain(menu.children.map((o) => o.value)), [
      'Pursuit', 'Pursuit (less trials)', 'Report', 'Report (less trials)', 'Vergence check',
    ]);
    assert.match(app.byId('parameter-set-help').textContent,
      /^Runs the task kde-vergence-check on the defaults/);
    const body = await launchBody(app);
    assert.equal(body.task, 'kde-vergence-check');
    assert.equal(body.parameter_set, 'Vergence check');
    assert.equal('parameters' in body, false);
    assert.equal('parameters_yaml' in body, false);
  });

  it('pairs every entry with its own task, back and forth, so no file reaches another task',
    async () => {
      const app = await kdePage();
      await chooseSet(app, 'Pursuit');
      assert.deepEqual(plain(app.run('parameterValues')), { speed: 2 });
      let body = await launchBody(app);
      assert.equal(body.task, 'kde-vergence-pursuit');
      assert.deepEqual(body.parameters, { speed: 2 });

      await chooseSet(app, 'Vergence check');
      assert.equal(app.run('parameterValues'), null);
      body = await launchBody(app);
      assert.equal(body.task, 'kde-vergence-check');
      assert.equal('parameters' in body, false);

      await chooseSet(app, 'Report (less trials)');
      body = await launchBody(app);
      assert.equal(body.task, 'kde-vergence-report');
      assert.deepEqual(body.parameters, { gap: 3 });

      await chooseSet(app, 'Pursuit (less trials)');
      body = await launchBody(app);
      assert.equal(body.task, 'kde-vergence-pursuit');
      assert.deepEqual(body.parameters, { speed: 1 });
    });
});

describe('a task whose parameter choices cannot be read', () => {
  const TRACEBACK = 'Cannot read task parameter choices: Traceback (most recent call last):\n'
    + '  File "workspace_schema.py", line 86, in task_schema\n'
    + '    cls = _value(keywords["task_class"], namespace, "task_class")\n'
    + "ValueError: run.py's task_class=task_class is not a module-level name\n";

  it('says so in one sentence and folds the traceback away', async () => {
    const app = loadWorkspace();
    app.server.state = { projects: [PROJECT], runs: [], active: null };
    app.server.configs = { 'configs/task.yaml': { text: 'trials: 4\n', values: { trials: 4 } } };
    app.server.rigs = { 'configs/rig-mac.yaml': rig(true) };
    app.server.reject = (url) => (
      url.startsWith('/api/schema') ? response({ error: TRACEBACK }, 400) : undefined);
    await app.run('refresh()');
    await settle();
    const notice = app.byId('choices-notice');
    assert.equal(notice.hidden, false);
    const [sentence, details] = notice.children;
    assert.equal(
      sentence.textContent,
      "ValueError: run.py's task_class=task_class is not a module-level name — the dashboard "
      + 'cannot read this task’s parameter choices. The fields show the file’s values as they '
      + 'are; use the text editor for others.',
    );
    assert.doesNotMatch(sentence.textContent, /Traceback/);
    assert.equal(details.localName, 'details');
    assert.equal(details.open, false);
    assert.equal(details.querySelector('pre').textContent, TRACEBACK);
    /* Not a reason to block a launch: the file's values are still there. */
    assert.deepEqual(plain(app.run('parameterValues')), { trials: 4 });
    assert.equal(app.byId('launch').disabled, false);
    /* A later read that works clears it. */
    app.server.reject = () => undefined;
    await app.run("loadSchema('p')");
    await settle();
    assert.equal(notice.hidden, true);
  });

  it('shows a one-line error as it is, with nothing to fold', async () => {
    const app = await pageWith();
    app.run("showChoicesError('Reading the task’s parameter choices timed out')");
    const notice = app.byId('choices-notice');
    assert.equal(notice.children.length, 1);
    assert.match(notice.textContent, /^Reading the task’s parameter choices timed out — /);
  });

  it('does not speak of a file’s values when the project has no file', async () => {
    const app = await pageWith({ project: { ...PROJECT, configs: [] } });
    app.run("showChoicesError('ValueError: bad')");
    assert.equal(
      app.byId('choices-notice').textContent,
      'ValueError: bad — the dashboard cannot read this task’s parameter choices.',
    );
  });
});

describe('the PsychoPy warning in the launch footer', () => {
  /* The owner's first Demo from the dashboard ran with an interpreter that
   * had alhazen but no PsychoPy and ended in a traceback. The page now says
   * so before the launch, from what the interpreter probe recorded. It warns
   * and never blocks: which launches need PsychoPy is inferred. */
  const WITHOUT = { ...PROJECT, python: 'C:/envs/plain/python.exe', psychopy_version: null };
  const WITH = { ...PROJECT, psychopy_version: '2026.2.4' };
  const SIMULATED_RIG = rig(true, false);
  SIMULATED_RIG.values.display = { backend: 'simulated' };

  function note(app) {
    return app.byId('launch-note');
  }

  it('names the interpreter and the fix for a demo it cannot open', async () => {
    const app = await pageWith({ project: WITHOUT });
    chooseMode(app, 'demo');
    const text = note(app).textContent;
    assert.match(text, /^Demo opens a PsychoPy window/);
    assert.match(text, /C:\/envs\/plain\/python\.exe/);
    /* PsychoPy comes with alhazen since 3.8.15: the fix is updating alhazen
     * there, never an extra that no longer adds anything. */
    assert.match(text, /PsychoPy comes with alhazen from 3\.8\.15/);
    assert.match(text, /uv sync --locked/);
    assert.match(text, /pip install --upgrade "alhazen-vision"/);
    assert.doesNotMatch(text, /\[psychopy\]/);
    assert.match(text, /Project settings/);
    assert.equal(note(app).classList.contains('launch-warning'), true);
    /* A warning, not a refusal. */
    assert.equal(app.byId('launch').disabled, false);
  });

  it('names the alhazen the interpreter has, when the probe recorded it', async () => {
    const app = await pageWith({ project: { ...WITHOUT, alhazen_version: '3.8.14' } });
    chooseMode(app, 'demo');
    assert.match(note(app).textContent, /python\.exe with alhazen 3\.8\.14\) has no PsychoPy/);
  });

  it('says nothing when the interpreter has PsychoPy', async () => {
    const app = await pageWith({ project: WITH });
    for (const mode of ['demo', 'measure', 'test', 'run', 'simulate']) {
      chooseMode(app, mode);
      assert.doesNotMatch(note(app).textContent, /PsychoPy/, mode);
      assert.equal(note(app).classList.contains('launch-warning'), false, mode);
    }
  });

  it('asks for a re-registration when the record predates the check', async () => {
    /* PROJECT has no psychopy_version: registered before the probe asked,
     * which is unknown, not "not installed". */
    const app = await pageWith();
    chooseMode(app, 'measure');
    const text = note(app).textContent;
    assert.match(text, /^Measure rig opens a PsychoPy window/);
    assert.match(text, /unknown/);
    assert.match(text, /Re-register to check/);
    assert.doesNotMatch(text, /has no PsychoPy/);
  });

  it('follows the rig’s display backend for sessions', async () => {
    const app = await pageWith({ project: WITHOUT });
    /* A simulation with a window; headless is the next test's. */
    app.byId('headless').checked = false;
    /* The mac rig says no backend: the model's default, psychopy. */
    for (const mode of ['test', 'run', 'simulate']) {
      chooseMode(app, mode);
      assert.match(note(app).textContent, /opens a PsychoPy window/, mode);
    }
    const simulated = await pageWith({
      project: WITHOUT, rigs: { 'configs/rig-mac.yaml': SIMULATED_RIG },
    });
    simulated.byId('headless').checked = false;
    for (const mode of ['test', 'run', 'simulate']) {
      chooseMode(simulated, mode);
      assert.doesNotMatch(note(simulated).textContent, /PsychoPy/, mode);
    }
    /* Demo draws through PsychoPy whatever the rig's backend says. */
    chooseMode(simulated, 'demo');
    assert.match(note(simulated).textContent, /opens a PsychoPy window/);
  });

  it('drops the warning for a headless simulation, and for movies', async () => {
    const app = await pageWith({ project: WITHOUT });
    chooseMode(app, 'simulate');
    /* Headless is the form's default for simulate: no window, no warning. */
    assert.equal(app.byId('headless').checked, true);
    assert.doesNotMatch(note(app).textContent, /PsychoPy/);
    app.byId('headless').checked = false;
    app.byId('headless').fire('change');
    assert.match(note(app).textContent, /PsychoPy/);
    app.byId('headless').checked = true;
    app.byId('headless').fire('change');
    assert.doesNotMatch(note(app).textContent, /PsychoPy/);
    assert.equal(note(app).classList.contains('launch-warning'), false);
    chooseMode(app, 'movie');
    assert.doesNotMatch(note(app).textContent, /PsychoPy/);
  });

  it('gives way to an active run’s note, which is about what can launch at all', async () => {
    const run = runDetail({ status: 'running' });
    const app = await pageWith({ project: WITHOUT, run: run });
    chooseMode(app, 'demo');
    assert.match(note(app).textContent, /One run at a time/);
    assert.equal(note(app).classList.contains('launch-warning'), false);
  });
});

describe('a development rig in the launch form', () => {
  /* docs/rigs.md §5: run mode refuses a rig whose settings say
   * real_data: false. On a development machine that is this machine's rig
   * itself, and a session cannot change it. The page says so under the rig
   * and above the launch, and shows the server's refusal when a launch is
   * sent anyway; it warns and never blocks, because the server makes the
   * check. PsychoPy is present, so its warning stays out of it. */
  const LAPTOP = Object.freeze({ ...PROJECT, psychopy_version: '2026.2.4' });
  const DEVELOPMENT = rig(true, false, { name: 'laptop', source: 'alhazen' });
  DEVELOPMENT.values.real_data = false;
  const COLLECTING = rig(true, false, { name: 'lab', source: 'alhazen' });

  function note(app) {
    return app.byId('launch-note');
  }

  it('says under the rig that real data is refused there, and only for such a rig', async () => {
    const app = await pageWith({ project: LAPTOP, rigs: { laptop: DEVELOPMENT } });
    assert.equal(app.byId('rig-config').value, 'c-laptop');
    assert.equal(facts(app)['Real data'], 'refused · a development rig (real_data: false)');
    const lab = await pageWith({ project: LAPTOP, rigs: { lab: COLLECTING } });
    assert.equal('Real data' in facts(lab), false);
  });

  it('shows real_data as the config’s, never as a setting a session can change', async () => {
    const app = await pageWith({ project: LAPTOP, rigs: { laptop: DEVELOPMENT } });
    app.byId('rig-machine-edit').fire('click');
    const row = app.byId('rig-fields').querySelectorAll('.parameter-row')
      .find((r) => r.dataset.key === 'real_data');
    assert.equal(row.querySelector('input'), null);
    assert.match(row.textContent, /false \(this config’s\)/);
  });

  it('warns in Run mode before the launch, names the rig and the way on, and still launches',
    async () => {
      const app = await pageWith({ project: LAPTOP, rigs: { laptop: DEVELOPMENT } });
      chooseMode(app, 'run');
      assert.equal(
        note(app).textContent,
        'Run experiment records real data, and the rig config laptop is a development '
          + 'rig (real_data: false): this launch will be refused before anything is written. '
          + 'Use Test session or Simulate to try the session on this machine, or choose a '
          + 'config that collects (or set real_data: true in this one on the Rigs page) if '
          + 'subjects are recorded here.',
      );
      assert.equal(note(app).classList.contains('launch-warning'), true);
      assert.equal(app.byId('launch').disabled, false);
    });

  it('says nothing of it in the modes that run there', async () => {
    const app = await pageWith({ project: LAPTOP, rigs: { laptop: DEVELOPMENT } });
    for (const mode of ['test', 'simulate', 'demo', 'movie', 'measure']) {
      chooseMode(app, mode);
      assert.doesNotMatch(note(app).textContent, /development rig/, mode);
      assert.equal(note(app).classList.contains('launch-warning'), false, mode);
    }
  });

  it('gives a collecting rig in Run mode the usual reminder', async () => {
    const app = await pageWith({ project: LAPTOP, rigs: { lab: COLLECTING } });
    chooseMode(app, 'run');
    assert.match(note(app).textContent, /^This mode records real subject data/);
    assert.equal(note(app).classList.contains('launch-warning'), false);
  });

  it('shows the server’s refusal in the error banner', async () => {
    const app = await pageWith({ project: LAPTOP, rigs: { laptop: DEVELOPMENT } });
    const refusal = 'run mode records real data, and this machine’s rig (laptop) is a '
      + 'development rig: its settings say `real_data: false`. Nothing was started and '
      + 'nothing was written.';
    app.server.launch = () => { throw new Error(refusal); };
    chooseMode(app, 'run');
    app.byId('subject').value = '01';
    app.byId('initials').value = 'HD';
    await launch(app);
    assert.equal(app.byId('error').hidden, false);
    assert.equal(app.byId('error').textContent, refusal);
    assert.equal(app.run('launching'), false);
  });
});

describe('the Rig summary\'s Reward line', () => {
  const line = { backend: 'nidaq', device: 'Dev1', channel: 'ao0', voltage: 5 };

  it('shows each width measured on the rig\'s own line and voltage, in µL', () => {
    const app = loadWorkspace();
    const fact = plain(app.run(`rewardFact(${JSON.stringify(line)}, ${JSON.stringify({
      200: { ul_per_pulse: 118.46, line: 'Dev1/ao0', voltage: 5, measured_at: '2026-10-08T12:00:00+00:00' },
      100: { ul_per_pulse: 40, line: 'Dev2/ao0', voltage: 5, measured_at: null },
    })})`));
    assert.deepEqual(fact, [['Reward', ['Dev1/ao0 at 5 V', '118.5 µL per 200 ms pulse (2026-10-08)']]]);
  });

  it('claims no volume when nothing was measured, and says nothing without a line', () => {
    const app = loadWorkspace();
    assert.deepEqual(plain(app.run(`rewardFact(${JSON.stringify(line)}, null)`)),
      [['Reward', ['Dev1/ao0 at 5 V', 'volume not measured (Settings → Rigs → Measure)']]]);
    assert.deepEqual(plain(app.run('rewardFact(undefined, null)')), []);
  });

  it('counts a DATAPixx3 gate\'s widths only at its own polarity and pump settings', () => {
    const app = loadWorkspace();
    const pump = { model: 'WPI SP220i', syringe_diameter_mm: 14.5, rate_ul_per_min: 3000 };
    const gate = { backend: 'datapixx', channel: 'dout0', polarity: 'active_low', pump };
    const fact = plain(app.run(`rewardFact(${JSON.stringify(gate)}, ${JSON.stringify({
      // As the Measure rig records them: the backend family is part of the
      // identity (RewardHwConfig.calibration_identity).
      50: { ul_per_pulse: 2.5, line: 'DATAPIXX3/dout0', voltage: 5, backend: 'datapixx',
        polarity: 'active_low', pump },
      100: { ul_per_pulse: 9, line: 'DATAPIXX3/dout0', voltage: 5, backend: 'datapixx',
        polarity: 'active_low', pump: { ...pump, rate_ul_per_min: 6000 } },
      300: { ul_per_pulse: 30, line: 'DATAPIXX3/dout0', voltage: 5, polarity: 'active_low', pump },
      200: { ul_per_pulse: 118, line: 'Dev1/ao0', voltage: 5 },
    })})`));
    assert.deepEqual(fact, [['Reward', [
      'DATAPIXX3/dout0, active_low gate, pump 3000 µL/min, 14.5 mm syringe',
      '2.5 µL per 50 ms pulse',
    ]]]);
  });

  it('shows an analog-output gate\'s HIGH level and matches it by voltage', () => {
    const app = loadWorkspace();
    const pump = { model: 'WPI SP220i', syringe_diameter_mm: 14.5, rate_ul_per_min: 3000 };
    const gate = { backend: 'datapixx', channel: 'dac0', voltage: 4.5, polarity: 'active_low', pump };
    const entry = { line: 'DATAPIXX3/dac0', backend: 'datapixx', polarity: 'active_low', pump };
    const fact = plain(app.run(`rewardFact(${JSON.stringify(gate)}, ${JSON.stringify({
      50: { ...entry, ul_per_pulse: 2.5, voltage: 4.5 },
      100: { ...entry, ul_per_pulse: 9, voltage: 5 },
      200: { ...entry, line: 'DATAPIXX3/dout0', ul_per_pulse: 7, voltage: 4.5 },
    })})`));
    assert.deepEqual(fact, [['Reward', [
      'DATAPIXX3/dac0, active_low gate at 4.5 V, pump 3000 µL/min, 14.5 mm syringe',
      '2.5 µL per 50 ms pulse',
    ]]]);
  });
});


describe('DATAPixx pump calibration identity', () => {
  it('matches pump settings regardless of JSON field order', () => {
    const app = loadWorkspace();
    const pump = { model: 'WPI SP220i', syringe_diameter_mm: 14.5, rate_ul_per_min: 3000 };
    const storedPump = { rate_ul_per_min: 3000, model: 'WPI SP220i', syringe_diameter_mm: 14.5 };
    const gate = { backend: 'datapixx', channel: 'dout0', polarity: 'active_low', pump };
    const measurements = { 50: {
      ul_per_pulse: 2.5, line: 'DATAPIXX3/dout0', voltage: 5, backend: 'datapixx',
      polarity: 'active_low', pump: storedPump,
    } };
    const fact = plain(app.run(`rewardFact(${JSON.stringify(gate)}, ${JSON.stringify(measurements)})`));
    assert.deepEqual(fact[0][1], [
      'DATAPIXX3/dout0, active_low gate, pump 3000 µL/min, 14.5 mm syringe',
      '2.5 µL per 50 ms pulse',
    ]);
  });
});

describe('why the last launch failed, beside Start', () => {
  const REFUSED = {
    kind: 'refused',
    heading: 'Run refused',
    reason: 'a session cannot show this background: configs/task-dark-background.yaml '
      + '(Task parameters "Dark background (candidate)") sets background_value 0.2',
  };
  const failed = (overrides = {}) => runDetail({
    status: 'failed', returncode: 1, finished: '2026-09-25T10:00:05',
    log: 'INVALID: ' + REFUSED.reason + '\n', failure: REFUSED, ...overrides,
  });

  it('shows the refusal the server read from the console, with the Console a click away', async () => {
    const app = await pageWith({ run: failed() });
    const box = app.byId('launch-failure');
    assert.equal(box.hidden, false);
    assert.equal(box.dataset.kind, 'refused');
    assert.equal(app.byId('launch-failure-heading').textContent, 'Run refused');
    assert.equal(app.byId('launch-failure-reason').textContent, REFUSED.reason);
    /* The output card's empty state says it in the same words, and points
     * at the Console as before. */
    assert.match(app.byId('gallery-empty').textContent, /Run refused/);
    assert.match(app.byId('gallery-empty').textContent, /console has the error/);
    assert.equal(app.run('view'), 'run');

    /* The console is on Live session: the button goes there and brings it
     * into view. */
    app.byId('launch-failure-console').fire('click');
    await settle();
    await settle();
    assert.equal(app.run('view'), 'live');
    assert.equal(app.byId('live-view').hidden, false);
    assert.ok(!app.byId('console-panel').hidden);
    const scrolled = app.document.scrolledIntoView.map((s) => s.element.id);
    assert.deepEqual(scrolled.slice(-1), ['console-panel']);
  });

  it('says an error the same way, in its own words', async () => {
    const failure = { kind: 'error', heading: 'Run stopped with an error', reason: 'OSError: x' };
    const app = await pageWith({ run: failed({ failure }) });
    assert.equal(app.byId('launch-failure').dataset.kind, 'error');
    assert.equal(app.byId('launch-failure-heading').textContent, 'Run stopped with an error');
    assert.equal(app.byId('launch-failure-reason').textContent, 'OSError: x');
  });

  it('shows a history save error separately from the launch failure', async () => {
    const message = 'Could not finalize run history: No space left on device';
    const app = await pageWith({ run: failed({ finalization_error: message }) });
    assert.ok(app.byId('run-info').textContent.includes(message));
    assert.equal(app.byId('launch-failure-reason').textContent, REFUSED.reason);
  });

  it('is hidden for a run that did not fail, and once the next launch runs', async () => {
    const app = await pageWith({ run: runDetail({ status: 'completed', returncode: 0 }) });
    assert.equal(app.byId('launch-failure').hidden, true);
    await redraw(app, failed());
    assert.equal(app.byId('launch-failure').hidden, false);
    await redraw(app, runDetail({ failure: null }));
    assert.equal(app.byId('launch-failure').hidden, true);
  });

  it('is not shown for an older failure chosen from the history', async () => {
    const app = loadWorkspace();
    const old = failed({ id: 'r1', started: '2026-09-25T09:00:00' });
    const newer = runDetail({ id: 'r2', status: 'completed', returncode: 0, failure: null });
    app.server.state = { projects: [PROJECT], runs: [summary(newer), summary(old)], active: null };
    app.server.details = { r1: old, r2: newer };
    app.server.configs = { 'configs/task.yaml': { text: 'trials: 4\n', values: { trials: 4 } } };
    app.server.rigs = { 'configs/rig-mac.yaml': rig(true) };
    await app.run('refresh()');
    await settle();
    assert.equal(app.byId('launch-failure').hidden, true);
    app.byId('history').children[1].fire('click');
    await settle();
    assert.equal(app.run('runId'), 'r1');
    assert.equal(app.byId('launch-failure').hidden, true);
  });

  it('stays hidden for a server too old to send a reason', async () => {
    const { failure, ...old } = failed();
    const app = await pageWith({ run: old });
    assert.equal(app.byId('launch-failure').hidden, true);
  });
});


describe('the Live monitor switches on the Run page', () => {
  async function simulatePage({ project = { ...PROJECT, live_streams: true }, streams } = {}) {
    const app = loadWorkspace();
    app.server.state = { projects: [project], runs: [], active: null };
    app.server.details = { launched: runDetail({ id: 'launched', log: '' }) };
    app.server.configs = { 'configs/task.yaml': { text: 'trials: 4\n', values: { trials: 4 } } };
    app.server.rigs = { 'configs/rig-mac.yaml': { ...rig(true), live_streams: streams } };
    app.server.schemas = {};
    await app.run('refresh()');
    await settle();
    chooseMode(app, 'simulate');
    app.run("$('launch-form').reportValidity = () => true");
    return app;
  }

  it('start where the rig says and send what the operator chose', async () => {
    const app = await simulatePage({ streams: { gaze_traces: true, camera: false, remembered: true } });
    assert.equal(app.byId('live-streams-field').hidden, false);
    assert.equal(app.byId('launch-gaze-traces').checked, true);
    assert.equal(app.byId('launch-eye-camera').checked, false);
    app.byId('launch-gaze-traces').checked = false;
    await launch(app);
    assert.deepEqual(plain(launched(app).live_streams), { gaze_traces: false, camera: false });
  });

  it('are not offered, and nothing is sent, for an alhazen that cannot take them', async () => {
    const app = await simulatePage({ project: { ...PROJECT, live_streams: false } });
    assert.equal(app.byId('live-streams-field').hidden, true);
    await launch(app);
    assert.equal('live_streams' in launched(app), false);
  });

  it('are not offered for a mode without a live monitor', async () => {
    const app = await simulatePage();
    chooseMode(app, 'demo');
    assert.equal(app.byId('live-streams-field').hidden, true);
  });
});

/** pageWith, with /api/system answering `system` from the first request. */
function loadWorkspaceWithSystem(system) {
  return async (options = {}) => {
    const original = loadWorkspace;
    void original;
    const app = loadWorkspace({ search: options.search });
    app.server.system = { disk: null, disk_error: null, machine: null, ...system };
    app.server.state = { projects: [options.project || PROJECT], runs: [], active: null };
    app.server.details = {};
    app.server.configs = { 'configs/task.yaml': { text: 'trials: 4\n', values: { trials: 4 } } };
    app.server.rigs = { ...(options.rigs || {}) };
    if (!('configs/rig-mac.yaml' in app.server.rigs)) app.server.rigs['configs/rig-mac.yaml'] = rig(true);
    app.server.schemas = {};
    await app.run('refresh()');
    await settle();
    await app.run('refresh()');
    await settle();
    return app;
  };
}

describe('Session setup’s panels and the rail (Rams + Signal)', () => {
  const EYELINK = {
    configs: {},
    rigs: { 'configs/rig-lab.yaml': { name: 'lab', source: 'experiment', extends: null, values: {
      monitor: { width_px: 1920, height_px: 1080, refresh_rate_hz: 120, width_cm: 52, distance_cm: 57 },
      display: { backend: 'psychopy' },
      live_monitor: { enabled: true },
      devices: {
        eyetracker: { backend: 'eyelink', accuracy_max_deg: 1.0 },
        reward: { backend: 'nidaq', device: 'Dev1', channel: 'ao0' },
        sync: { backend: 'nidaq', pulse_ms: 2 },
      },
    } } },
  };

  /** The Rig check's rows as [part, lamp, readout]. */
  const rows = (app) => app.byId('rig-check-rows').children.map((li) => [li.dataset.part,
    li.children[0].className.replace('lamp ', ''), li.children[2].textContent]);

  it('checks the rig part by part from its config, the disk and the alhazen in use', async () => {
    const app = loadWorkspaceWithSystem({ disk: { path: 'C:/projects/demo', free: 31 * 1024 ** 3,
      total: 500 * 1024 ** 3 }, alhazen: '1.9.0', machine: 'lab-pc' });
    const page = await app({ ...EYELINK, project: { ...PROJECT, alhazen_version: '3.16.1' } });
    assert.deepEqual(plain(rows(page)), [
      ['display', 'off', '120.0 Hz · 1920 × 1080 · psychopy · not measured'],
      ['tracker', 'off', 'eyelink · limit 1° · not measured'],
      ['reward', 'off', 'nidaq · Dev1/ao0 · not measured'],
      ['sync', 'off', 'nidaq · 2 ms pulses'],
      ['disk', 'live', '31 GB free of 500 GB'],
      ['alhazen', 'warn', '3.16.1 · dashboard runs 1.9.0'],
      ['uploads', 'off', 'no upload server set up'],
    ]);
    /* The rail: the machine's name and the experiment, alhazen's version, and
     * a lamp and a few words for the display, tracker, reward line and disk. */
    assert.equal(page.byId('machine-name').textContent, 'lab-pc');
    assert.equal(page.byId('machine-experiment').textContent, PROJECT.slug || 'demo');
    assert.equal(page.byId('brand-version').textContent, '1.9.0');
    assert.deepEqual(plain(page.byId('rig-lamps').children.map((li) => li.textContent)),
      ['Display 120 Hz', 'EyeLink', 'Reward line', 'Disk 31 GB free']);
    assert.equal(page.byId('rail-rig').hidden, false);
  });

  it('says a simulated device is simulated, with a ring, never a green lamp', async () => {
    const page = await pageWith({ rigs: { 'configs/rig-sim.yaml': { name: 'sim', source: 'experiment',
      extends: null, values: { monitor: { refresh_rate_hz: 60 }, display: { backend: 'simulated' },
        devices: { eyetracker: { backend: 'mouse_sim' }, reward: { backend: 'simulated' } } } } } });
    const found = Object.fromEntries(rows(page).map(([part, lamp, text]) => [part, [lamp, text]]));
    assert.deepEqual(plain(found.display), ['off', '60.0 Hz · simulated']);
    assert.deepEqual(plain(found.tracker), ['off', 'mouse_sim · no hardware']);
    assert.deepEqual(plain(found.reward), ['off', 'simulated · no valve']);
    /* The signal path's tracker key has no green lamp for it either. */
    const key = page.byId('signal-nodes').querySelector('[data-key="eye-tracker"]');
    assert.doesNotMatch(key.querySelector('.lamp').className, /\blive\b/);
  });

  it('shows every mode in the knob’s list and turns the dial to the chosen one', async () => {
    const page = await pageWith();
    const select = page.byId('mode');
    assert.equal(Number(select.getAttribute('size')), Math.max(2, Math.min(select.children.length, 9)));
    chooseMode(page, 'simulate');
    const first = page.byId('mode-dial').dataset.turn;
    chooseMode(page, 'movie');
    assert.notEqual(page.byId('mode-dial').dataset.turn, first);
  });

  it('starts a Simulate run from Simulate first, and offers it only for another mode', async () => {
    const page = await pageWith();
    chooseMode(page, 'movie');
    assert.equal(page.byId('simulate-first').hidden, false);
    /* The browser's requestSubmit: the form's submit, as Start would send it. */
    const form = page.byId('launch-form');
    form.requestSubmit = () => form.fire('submit', { preventDefault() {} });
    page.byId('simulate-first').fire('click');
    await settle();
    await settle();
    assert.equal(page.byId('mode').value, 'simulate');
    assert.equal(launched(page).mode, 'simulate');
    assert.equal(page.byId('simulate-first').hidden, true);
  });

  it('says the calibration accuracy is measured in the session, only when the launch calibrates',
    async () => {
      const page = await pageWith();
      chooseMode(page, 'movie');
      assert.equal(page.byId('calibration-none').hidden, page.byId('calibration').hidden === false);
      assert.equal(page.byId('calibration-accuracy').hidden, page.byId('calibration').hidden !== false);
    });

  it('names the run on Live session’s bar from its own record, with its running time', async () => {
    const run = runDetail({ subject: 's01', session: 2, started: new Date(Date.now() - 65000).toISOString() });
    const page = await pageWith({ run, search: '?project=p&view=live' });
    const keys = page.byId('live-nodes').querySelectorAll('.sp-node').map((n) => [
      n.querySelector('.sp-key').textContent, n.querySelector('.sp-text').textContent]);
    assert.deepEqual(plain(keys), [['Experiment', 'Demo task'], ['Rig', 'mac'],
      ['Subject', 's01 · ses 2'], ['Mode', 'Simulate']]);
    assert.equal(page.byId('run-status').textContent, 'RUNNING');
    assert.equal(page.byId('live-clock').classList.contains('running'), true);
    assert.equal(page.byId('stop').hidden, false);
  });
});
