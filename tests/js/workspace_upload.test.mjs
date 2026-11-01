/* Uploading from the Data page (workspace_upload.js inside workspace_data.js)
 * and the Servers page (workspace_servers.js), in the fake DOM. The scripts run
 * as workspace.html loads them, in one context whose `window` is the global
 * (as a browser's is); `api` fakes workspace_upload.py's and
 * workspace_data.py's routes from plain objects. */

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import vm from 'node:vm';

import { FakeDocument } from './fake_dom.mjs';
import { loadWorkspace } from './load_workspace.mjs';

const ASSETS = new URL('../../src/alhazen/cli/assets/', import.meta.url);
const read = (name) => readFileSync(new URL(name, ASSETS), 'utf8');
const settle = () => new Promise((resolve) => setImmediate(resolve));
async function settled() {
  for (let i = 0; i < 8; i++) await settle();
}

const RUN_A = 'v1.0.0/sub-01/ses-001/run-01_task-demo';
const RUN_B = 'v1.0.0/sub-02/ses-001/run-01_task-demo';
const LAB = { id: 's000000000001', name: 'Lab archive', protocol: 'local', localPath: '/mnt/archive',
  host: '', port: 22, username: '', basePath: '', hasPassword: false, hasPrivateKey: false,
  hasPassphrase: false, sync: { revision: 2, dirty: false, conflict: null } };
const VAULT = { ...LAB, id: 's000000000002', name: 'Vault', protocol: 'sftp', localPath: '',
  host: 'vault.example.org', username: 'alice', basePath: '/data', hasPassword: true };

function run(id, extra = {}) {
  return { id, version: '1.0.0', subject: id.split('/')[1].slice(4), initials: 'HD', session: 1, run: 1,
    task: 'demo', mode: 'run', date: '2026-10-30', rig: 'lab', trials: 3, trials_counted: 'report',
    problems: [], ...extra };
}

function load(scripts) {
  const document = new FakeDocument();
  const store = new Map();
  const sandbox = {
    document, console, encodeURIComponent, URLSearchParams, Date, setTimeout: () => 0, clearTimeout: () => {},
    localStorage: { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, String(v)) },
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  for (const name of scripts) vm.runInContext(read(name), sandbox);
  const server = {
    servers: { servers: [LAB, VAULT], default: LAB.id, sync: { state: 'not-connected', connected: false },
      login: { state: 'disconnected' } },
    runs: { runs: [run(RUN_A, { upload: { status: 'verified', server: 'Lab archive', finished: '2026-10-31T10:00:00Z' } }),
      run(RUN_B, { upload: null })], problems: [] },
    posts: [],
    job: null,
  };
  const api = async (url, body) => {
    const [path] = url.split('?');
    if (body !== undefined) server.posts.push([path, JSON.parse(JSON.stringify(body))]);
    if (path === '/api/upload/servers') return JSON.parse(JSON.stringify(server.servers));
    if (path === '/api/upload/job') return { job: server.job };
    if (path === '/api/data/roots') return { roots: [{ id: 'r1', path: '/exp/data', name: 'data', kind: 'real', rigs: ['lab'] }], missing: [], problems: [] };
    if (path === '/api/data/runs') return JSON.parse(JSON.stringify(server.runs));
    if (path === '/api/upload/preview') {
      return { server: { id: body.server }, groups: [{ kind: 'real', root: 'r1', destination: '/mnt/archive/demo', skipped: [],
        items: [{ item: RUN_B, kind: 'session', new: 3, new_bytes: 120, present: 0, version: 0, versions: [], conflict: 0, conflicts: [], upload: null }] }] };
    }
    if (path === '/api/upload/start') { server.job = { phase: 'starting', project: 'p1', groups: [], results: {} }; return { job: server.job }; }
    if (path.startsWith('/api/upload/servers/')) {
      if (path.endsWith('/save')) {
        const id = body.server.id || 's000000000003';
        const saved = { ...LAB, ...body.server, id, hasPassword: !!body.server.password || (body.server.password !== null && !!server.servers.servers.find((s) => s.id === id)?.hasPassword) };
        delete saved.password;
        server.servers.servers = [...server.servers.servers.filter((s) => s.id !== id), saved];
        return { ...server.servers, saved: id };
      }
      if (path.endsWith('/test')) return { ok: true, message: 'Copying into /mnt/archive' };
      if (path.endsWith('/delete')) {
        server.servers.servers = server.servers.servers.filter((s) => s.id !== body.id);
        return server.servers;
      }
      return server.servers;
    }
    throw new Error('the fake has no route ' + url);
  };
  const node = (tag, className, text) => {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text !== undefined) el.textContent = text;
    return el;
  };
  return { document, sandbox, server, api, node };
}

const buttonIn = (root, text) => root.querySelectorAll('button').find((b) => b.textContent === text);

test('the Data page marks uploaded sessions, selects all shown or none, and uploads the checked ones to the chosen server', async () => {
  const page = load(['workspace_upload.js', 'workspace_data.js']);
  const view = page.document.createElement('div');
  view.setAttribute('id', 'data-view');
  page.document.body.appendChild(view);
  const links = [];
  const link = (cls, text, id, where) => { links.push([text, where]); return page.node('a', cls, text); };
  await page.sandbox.WorkspaceData.show({ id: 'p1', name: 'demo' }, { api: page.api, token: 't', node: page.node, error: () => {}, link });
  await settled();
  const rows = view.querySelectorAll('tr[data-run]');
  const marks = rows.map((r) => r.querySelector('.data-upload-state'));
  assert.equal(marks[0].getAttribute('data-uploaded'), 'yes');
  assert.match(marks[0].textContent, /UPLOADED/);
  assert.match(marks[1].textContent, /NOT UPLOADED/);
  // The bar: the default server preselected, nothing checked yet.
  const bar = view.querySelector('.data-upload');
  const picker = bar.querySelector('select');
  assert.equal(picker.value, LAB.id);
  assert.deepEqual(picker.querySelectorAll('option').map((o) => o.textContent), ['Lab archive (default)', 'Vault']);
  assert.equal(buttonIn(bar, 'Select sessions to upload').disabled, true);
  // Select all shown, then none.
  buttonIn(view, 'Select all shown').onclick();
  await settled();
  assert.ok(buttonIn(view.querySelector('.data-upload'), '⇪ Upload 2 sessions'));
  buttonIn(view, 'Select none').onclick();
  await settled();
  assert.ok(buttonIn(view.querySelector('.data-upload'), 'Select sessions to upload'));
  // One checked: preview, then Upload now, to the chosen server.
  const tick = view.querySelectorAll('tr[data-run]')[1].querySelector('input');
  tick.checked = true;
  tick.onchange();
  const go = buttonIn(view.querySelector('.data-upload'), '⇪ Upload 1 session');
  go.fire('click');
  await settled();
  const preview = page.server.posts.find(([p]) => p === '/api/upload/preview')[1];
  assert.deepEqual(preview.selection, [{ root: 'r1', runs: [RUN_B] }]);
  assert.equal(preview.server, LAB.id);
  buttonIn(view, '⇪ Upload now').fire('click');
  await settled();
  const started = page.server.posts.find(([p]) => p === '/api/upload/start')[1];
  assert.equal(started.server, LAB.id);
  assert.deepEqual(links, []);
});

test('with no server the Data page says so and links to the Servers page', async () => {
  const page = load(['workspace_upload.js']);
  page.server.servers = { servers: [], default: null, sync: { state: 'not-connected' }, login: {} };
  const holder = page.document.createElement('div');
  page.document.body.appendChild(holder);
  const links = [];
  const link = (cls, text, id, where) => { links.push([text, where]); return page.node('a', cls, text); };
  page.sandbox.ArchiveUpload.mountBatch(holder, { api: page.api, node: page.node, project: 'p1', link },
    () => ({ count: 1, groups: [{ root: 'r1', runs: [RUN_A] }] }));
  await settled();
  assert.match(holder.textContent, /No upload server is set up/);
  assert.deepEqual(links.at(-1), ['Add one on the Servers page', 'servers']);  // drawn on each redraw
  assert.equal(holder.querySelectorAll('button').length, 0);
});

test('the Servers page lists servers without credentials, adds one and keeps a saved password unless cleared', async () => {
  const page = load(['workspace_upload.js', 'workspace_servers.js']);
  const target = page.document.createElement('section');
  page.document.body.appendChild(target);
  page.sandbox.UploadServers.show(target, { api: page.api, node: page.node });
  await settled();
  assert.equal(target.querySelector('h1').textContent, 'Servers');
  const rows = target.querySelectorAll('article');
  assert.deepEqual(rows.map((r) => r.dataset.server), [LAB.id, VAULT.id]);
  assert.match(rows[0].textContent, /Default/);
  assert.match(rows[1].textContent, /Saved: password/);
  assert.match(rows[1].textContent, /alice@vault\.example\.org:\/data/);
  assert.match(target.textContent, /kept on this machine only/);
  // Edit Vault without typing a password: none is sent, so the saved one stays.
  buttonIn(rows[1], 'Edit').fire('click');
  const form = rows[1].querySelector('form');
  assert.match(form.textContent, /A password is saved/);
  form.fire('submit', { preventDefault() {} });
  await settled();
  const sent = page.server.posts.find(([p]) => p === '/api/upload/servers/save')[1].server;
  assert.equal('password' in sent, false);
  assert.equal(sent.id, VAULT.id);
  // Add a server.
  buttonIn(target, 'Add a server').fire('click');
  const add = target.querySelector('form[aria-label="Add a server"]');
  const inputs = add.querySelectorAll('input');
  inputs[0].value = 'Backup';
  buttonIn(add, 'A folder here').fire('click');
  add.querySelectorAll('input').find((i) => i.getAttribute('placeholder') === '/path/to/backup/data').value = '/mnt/backup';
  add.fire('submit', { preventDefault() {} });
  await settled();
  const made = page.server.posts.filter(([p]) => p === '/api/upload/servers/save').at(-1)[1].server;
  assert.deepEqual([made.name, made.protocol, made.localPath], ['Backup', 'local', '/mnt/backup']);
  assert.match(target.textContent, /Added Backup/);
  // Test connection, and Delete asked in place.
  const lab = target.querySelectorAll('article').find((r) => r.dataset.server === LAB.id);
  buttonIn(lab, 'Test connection').fire('click');
  await settled();
  assert.match(lab.textContent, /Copying into \/mnt\/archive/);
  buttonIn(lab, 'Delete').fire('click');
  buttonIn(lab, 'Delete Lab archive').fire('click');
  await settled();
  assert.deepEqual(page.server.posts.at(-1), ['/api/upload/servers/delete', { id: LAB.id }]);
});

const PROJECT = Object.freeze({
  id: 'p', name: 'demo-folder', title: 'Demo task', slug: 'demo', title_error: null,
  path: 'C:/projects/demo', python: 'python', available: true,
  rigs: [], rigs_note: null, configs: ['configs/task.yaml'], scripts: [],
  parameter_sets: [{ label: 'task', task: null, params: 'configs/task.yaml' }],
  default_parameter_set: 'task', parameter_sets_error: null,
  machine_rig: { id: 'c-booth', name: 'booth', sha256: 'sha-booth', data_root: 'data' },
  machine_rigs: { default: 'c-booth', configs: [{ id: 'c-booth', name: 'booth', default: true, problem: null }] },
});

test('Servers is its own page in the sidebar, beside Rigs, with no experiment open, and the Run page has no upload', async () => {
  const app = loadWorkspace({ search: '?view=servers' });
  app.server.state = { projects: [PROJECT], runs: [], active: null };
  app.server.configs = { 'configs/task.yaml': { text: 'trials: 4\n', values: { trials: 4 } } };
  await app.run('refresh()');
  await settled();
  assert.equal(app.byId('nav-servers').href, '/?view=servers');
  assert.equal(app.byId('nav-servers').getAttribute('aria-current'), 'page');
  assert.equal(app.byId('nav-rigs').getAttribute('aria-current'), 'false');
  assert.equal(app.byId('servers-view').hidden, false);
  assert.equal(app.byId('rigs-view').hidden, true);
  assert.equal(app.byId('home-view').hidden, true);
  assert.equal(app.byId('breadcrumb').textContent, 'Servers');
  assert.equal(app.document.title, 'Servers · Alhazen');
  // This loader runs without workspace_servers.js: the page says so, never blank.
  assert.match(app.byId('servers-view').textContent, /Upload servers are not available/);
  assert.equal(app.byId('upload-card'), null);
  app.byId('nav-rigs').fire('click', { preventDefault() {}, button: 0 });
  await settled();
  assert.equal(app.location.search, '?view=rigs');
  assert.equal(app.byId('servers-view').hidden, true);
});
