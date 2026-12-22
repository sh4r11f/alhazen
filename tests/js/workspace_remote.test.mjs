/* The dashboard shown away from its machine (window.ALHAZEN_HOST, workspace_boot.js): its scripts come from the page
 * around it, the live monitor's frame is filled by it, and nothing offers what only the machine's own screen has. */
import test from 'node:test';
import assert from 'node:assert/strict';
import {loadWorkspace, answersFrom, fixture} from './load_workspace.mjs';
import {SAVED_STATE, loadLiveMonitor, settle} from './load_live_monitor.mjs';

const REASON = 'Browse is off from Mana. Type or paste the path.';
async function load({change = () => {}, detail = null, hash} = {}) {
  const fx = fixture('current'), parts = [], frames = [], posts = []; change(fx);
  const page = await loadWorkspace({hash, host: (read) => ({part: (file) => { parts.push(file); return read(file); }, frame: (el, path) => frames.push(path)}),
    answer: answersFrom(fx, (path, body) => {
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
