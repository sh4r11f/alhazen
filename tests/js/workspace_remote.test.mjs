/* The dashboard shown away from its machine (window.ALHAZEN_HOST, workspace_boot.js): its scripts come from the page
 * around it, the live monitor's frame is filled by it, and nothing offers what only the machine's own screen has. */
import test from 'node:test';
import assert from 'node:assert/strict';
import {loadWorkspace, answersFrom, fixture} from './load_workspace.mjs';
import {SAVED_STATE, loadLiveMonitor, settle} from './load_live_monitor.mjs';

const REASON = 'Browse is off from Mana. Type or paste the path.';
async function load({change = () => {}, detail = null, hash, library} = {}) {
  const fx = fixture('current'), parts = [], frames = [], posts = []; change(fx);
  /* The state is a copy, as over HTTP: the page empties its own object before it fills it again. */
  const read = (other) => { const from = answersFrom(fx, other); return (path, body) => (path === '/api/state' ? JSON.parse(JSON.stringify(from(path, body))) : from(path, body)); };
  const page = await loadWorkspace({hash, host: (read) => ({part: (file) => { parts.push(file); return read(file); }, frame: (el, path) => frames.push(path), library}),
    answer: read((path, body) => {
      if (body !== undefined) { posts.push(path); return {ok: true}; }
      if (detail && path.startsWith(`/api/runs/${detail.id}/monitor`)) return {seq: {}, trial: null};
      if (detail && path.startsWith(`/api/runs/${detail.id}/live`)) return {available: false};
      if (detail && path.startsWith(`/api/runs/${detail.id}`)) return detail;
      throw Object.assign(new Error('Not found'), {status: 404});
    })});
  return {page, fx, parts, frames, posts};
}

test('the page starts from the parts the page around it holds, and asks for no script', async () => {
  const t = await load();
  assert.ok(t.parts.includes('workspace_safe.js') && t.parts.includes('device_view.js') && t.parts.includes('workspace_page.js'));
  assert.deepEqual(t.page.problems(), []);
  assert.ok(t.page.main().length > 500);
});

for (const [from, name, expected] of [
  [null, 'Rig & <Bay> "A"', 'localhost'],
  ['mana', 'Rig & <Bay> "A"', 'Rig & <Bay> "A"'],
  ['mana', null, 'rig-host'],
]) {
  test(`the sidebar connection says ${expected} when opened from ${from || 'the rig'}`, async () => {
    const {page} = await load({change: (fx) => {
      if (from) fx.experiments.remote = {from};
      fx.rig_configs.machine = {label: name || 'Library alias', name_state: name ? 'local' : 'none'};
      fx.system = {...fx.system, machine: fx.rig_configs.machine.label, hostname: 'rig-host'};
    }});
    const conn = page.document.querySelector('.conn'), label = `Connected to ${expected}`;
    assert.equal(conn.getAttribute('title'), label);
    assert.equal(conn.querySelector('.lbl').textContent, label);
    assert.equal(conn.querySelector('.sr').textContent, label);
    assert.equal(conn.querySelector('bay'), null);
  });
}

test('Browse… is off from the start, with the reason, and the path is typed in', async () => {
  const t = await load({change: (fx) => { fx.experiments.remote = {from: 'mana', view_only: false, no_browse: REASON}; }});
  await t.page.open('register');
  const box = t.page.document.querySelector('#u5dialog [data-fld="folder"]'), key = box.querySelector('[data-act="u5-browse"]');
  assert.equal(key.disabled, true);
  const why = box.querySelector('.path5-why'); assert.equal(why.hidden, false); assert.equal(why.textContent, REASON);
  assert.equal(box.querySelector('input').disabled, false);
  assert.ok(!t.posts.includes('/api/manage/choose-path'));
  assert.deepEqual(t.page.problems(), []);
});

const RUN = 'b'.repeat(32);
async function live(adapted) {
  const project = fixture('current').experiments.projects[0].id;
  const launch = {id: RUN, project, mode: 'simulate', status: 'running', started: new Date().toISOString(), finished: null, subject: '', session: 1, parameter_set: 'task'};
  const t = await load({change: (fx) => { fx.experiments.active = RUN; fx.sessions.launches = [launch]; },
    detail: Object.assign({}, launch, {log: '', command: ['python', 'run.py'], artifacts: [], viewer: null, monitor: 'http://127.0.0.1:45000/?token=remote', monitor_adapted: adapted, alhazen_version: adapted ? '3.23.0' : '3.2.0'})});
  await t.page.go('#/live');
  return t;
}

test('the live monitor is framed by the page around it, from the dashboard, never from its own port', async () => {
  const t = await live(true);
  assert.equal(t.frames.length, 1, String(t.frames));
  assert.match(t.frames[0], new RegExp(`^/api/runs/${RUN}/monitor-page\\?token=[^&]+&framed=1&theme=light$`));
  assert.equal(t.page.document.querySelector('[data-mon-open]').hidden, true);
});

test('a monitor only its own port serves is said to be on the machine only', async () => {
  const t = await live(false);
  assert.deepEqual(t.frames, []);
  assert.match(t.page.document.querySelector('[data-mon-note]').innerHTML, /3\.2\.0, whose live monitor can be shown only on the machine itself/);
});

test('the monitor page takes the query it is handed', async () => {
  const page = loadLiveMonitor({staticState: null, search: '', apiBase: '/api/runs/r1/monitor', handed: '?token=remote&theme=dark',
    fetch: (url) => (url.includes('/api/state') ? {ok: true, status: 200, headers: new Map(), json: async () => ({...SAVED_STATE, status: 'running'})} : new Promise(() => {}))});
  await settle();
  assert.equal(page.get('theme'), 'dark'); assert.equal(page.get('token'), 'remote');
  assert.deepEqual(page.window.history.replaced, [], 'a page with no address rewrites none');
});

const ADD = 'Add experiments from your library on the platform.';
const remote = (more = {}) => (fx) => { fx.experiments.remote = Object.assign({from: 'mana', view_only: false, no_browse: REASON, add: ADD, library: null}, more); };

test('from Mana every way to add an experiment is one message and a key to the library', async () => {
  let asked = 0;
  const t = await load({hash: '#/overview', change: remote(), library: () => { asked += 1; }});
  const text = () => t.page.document.querySelector('#app').innerHTML;
  assert.ok(t.page.main().includes(ADD)); assert.ok(!/Register an experiment/.test(text()));
  const key = t.page.document.querySelector('#main [data-act="from-library"]');
  assert.equal(key.textContent, 'Open My library'); t.page.K.acts[key.dataset.act](key); assert.equal(asked, 1);
  await t.page.go('#/settings/experiments');
  assert.ok(t.page.main().includes(ADD)); assert.ok(!/Register an experiment/.test(text()));
  await t.page.open('register');
  const dialog = t.page.document.querySelector('#u5dialog');
  assert.ok(dialog.innerHTML.includes(ADD)); assert.equal(dialog.querySelector('[data-fld="folder"]'), null);
  assert.deepEqual(t.page.problems(), []);
});

test('a machine with no library says so in one line, with the same key', async () => {
  const why = 'This machine is not connected to your library on the platform, so no experiments are shown.';
  const t = await load({hash: '#/overview', change: (fx) => { remote({library: why})(fx); fx.experiments.projects = []; fx.experiments.runs = []; fx.experiments.active = null; }, library: () => {}});
  const said = t.page.document.querySelector('#main [data-library-why]');
  assert.equal(said.textContent, why); assert.ok(!/No experiment/.test(t.page.main()));
  assert.equal(t.page.document.querySelectorAll('#main [data-act="from-library"]').length, 1);
  assert.deepEqual(t.page.problems(), []);
});

test('a page around it that cannot open the library gets the message alone', async () => {
  const t = await load({hash: '#/overview', change: remote()});
  assert.ok(t.page.main().includes(ADD)); assert.equal(t.page.document.querySelector('[data-act="from-library"]'), null);
});

const WATCH = 'This experiment is not in your library on the platform, so it can be watched from Mana but not controlled. Use the machine to control it.';
test('a session of an experiment outside the library holds the next one back, and the reason says where it is controlled', async () => {
  const t = await load({change: (fx) => { remote()(fx); fx.experiments.active = RUN;
    fx.experiments.runs = [{id: RUN, name: 'local-only', task: '', mode: 'simulate', status: 'running', started: new Date().toISOString(), finished: null, watch_only: WATCH}]; }});
  await t.page.go('#/setup');
  assert.equal(t.page.S4.blocker(), 'Another experiment is running a session. ' + WATCH);
  await t.page.go('#/overview');
  assert.ok(!t.page.document.querySelector('#app').innerHTML.includes('local-only'));
  assert.deepEqual(t.page.problems(), []);
});

test('the library connection is not changed from Mana: its dialog says where it is', async () => {
  const where = 'Change the library connection at the machine.';
  const t = await load({change: remote({library_change: where})});
  await t.page.open('library-connect');
  const dialog = t.page.document.querySelector('#u5dialog');
  assert.ok(dialog.innerHTML.includes(where));
  assert.equal(dialog.querySelector('input'), null); assert.ok(!/library-disconnect/.test(dialog.innerHTML));
  const own = await load(); await own.page.open('library-connect');
  assert.ok(/library-disconnect/.test(own.page.document.querySelector('#u5dialog').innerHTML));
});

test('at the machine itself an experiment is registered as before', async () => {
  const t = await load({hash: '#/overview'});
  assert.ok(/Register an experiment/.test(t.page.main())); assert.ok(!t.page.main().includes(ADD));
});

test('an experiment put on the machine shows when the page around it says so', async () => {
  let state = null;
  const t = await load({hash: '#/overview', change: (fx) => { remote()(fx); state = fx.experiments; }, library: () => {}});
  const more = Object.assign({}, state.projects[0], {id: 'f'.repeat(16), title: 'Newly installed', name: 'newly', path: '/copies/newly'});
  state.projects = state.projects.concat([more]);
  t.page.window.dispatchEvent(new t.page.window.Event('alhazen-refresh'));
  await settle(); await settle();
  assert.ok(t.page.main().includes('Newly installed'));
});

test('the library list and the rig presets are read again with it', async () => {
  let fx = null;
  const t = await load({hash: '#/overview', change: (f) => { remote()(f); fx = f; }, library: () => {}});
  fx.library = Object.assign({}, fx.library, {fetched: 12345});
  fx.rig_templates = Object.assign({}, fx.rig_templates, {suggested: 'newly:lab'});
  t.page.window.dispatchEvent(new t.page.window.Event('alhazen-refresh'));
  await settle(); await settle();
  assert.equal(t.page.window.FX.library.fetched, 12345); assert.equal(t.page.window.FX.rig_templates.suggested, 'newly:lab');
});

test('a list still being read when an experiment is installed is asked for again until it holds the copy', async () => {
  let fx = null;
  const t = await load({hash: '#/settings/experiments', change: (f) => { remote()(f); fx = f; }, library: () => {}});
  const copy = {id: 'newly', title: 'Newly copied', disk: {state: 'current', path: '/copies/newly', data: {}}, project: null, job: null};
  fx.library = Object.assign({}, fx.library, {configured: true, items: [], refreshing: true});
  t.page.window.dispatchEvent(new t.page.window.Event('alhazen-refresh'));
  await settle(); await settle();
  assert.ok(!t.page.main().includes('Newly copied'));
  fx.library = Object.assign({}, fx.library, {items: [copy], refreshing: false});
  fx.rig_templates = Object.assign({}, fx.rig_templates, {suggested: 'newly:lab'});
  await t.page.settle();
  assert.ok(t.page.main().includes('Newly copied'));
  assert.equal(t.page.window.FX.rig_templates.suggested, 'newly:lab');
  assert.deepEqual(t.page.problems(), []);
});

test('an experiment that left the library leaves the list of copies too, the next time the page looks', async () => {
  let fx = null, state = null;
  const copy = (id, project) => ({id, title: 'Copy ' + id, disk: {state: 'current', path: '/copies/' + id, data: {}}, project, job: null});
  const t = await load({hash: '#/settings/experiments', change: (f) => { remote()(f); fx = f; state = f.experiments;
    f.library = Object.assign({}, f.library, {configured: true, items: [copy('kept', state.projects[0].id), copy('gone', 'e'.repeat(16))]});
    state.projects = state.projects.concat([Object.assign({}, state.projects[0], {id: 'e'.repeat(16), name: 'gone', path: '/copies/gone'})]); }, library: () => {}});
  assert.ok(t.page.main().includes('Copy gone'));
  state.projects = state.projects.slice(0, -1); fx.library = Object.assign({}, fx.library, {items: [copy('kept', state.projects[0].id)]});
  await t.page.S4.refreshRuns(false); await settle();
  assert.ok(t.page.main().includes('Copy kept')); assert.ok(!t.page.main().includes('Copy gone'));
  assert.deepEqual(t.page.problems(), []);
});
