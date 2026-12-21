/* Uploading from an Upload block of the page (workspace_upload.js: the page
 * calls ArchiveUpload.begin and ArchiveUpload.watch), in the fake DOM. The scripts run
 * as workspace.html loads them, in one context whose `window` is the global
 * (as a browser's is); `api` fakes workspace_upload.py's and
 * workspace_data.py's routes from plain objects. */

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import vm from 'node:vm';

import { FakeDocument } from './fake_dom.mjs';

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
test('an upload is previewed first, and starts only when confirmed', async () => {
  const page = load(['workspace_upload.js']);
  const host = page.document.createElement('div');
  const ctx = { api: page.api, node: page.node, project: 'p1', server: LAB.id, serverName: LAB.name, protocol: 'local' };
  page.sandbox.ArchiveUpload.begin(ctx, host, [{ root: 'r1', runs: [RUN_B] }]);
  await settled();
  assert.deepEqual(page.server.posts.map((p) => p[0]), ['/api/upload/preview']);
  assert.deepEqual(page.server.posts[0][1].selection, [{ root: 'r1', runs: [RUN_B] }]);
  assert.equal(page.server.posts[0][1].server, LAB.id);
  assert.match(host.textContent, /3 files .* to copy\./);
  const go = host.querySelectorAll('button').find((b) => /Upload now/.test(b.textContent));
  go.fire('click');
  await settled();
  assert.deepEqual(page.server.posts.map((p) => p[0]), ['/api/upload/preview', '/api/upload/start']);
  assert.equal(page.server.posts[1][1].server, LAB.id);
});

test('an upload in progress is drawn where the page watches for it', async () => {
  const page = load(['workspace_upload.js']);
  page.server.job = { phase: 'starting', project: 'p1', groups: [], results: {} };
  const host = page.document.createElement('div');
  const ctx = { api: page.api, node: page.node, project: 'p1', server: LAB.id, serverName: LAB.name, protocol: 'local' };
  page.document.body.appendChild(host);
  page.sandbox.ArchiveUpload.watch(host, ctx, () => {});
  await settled();
  assert.ok(host.children.length > 0);
});

test('an upload that was stopped says so, and does not begin its note with a full stop', async () => {
  const page = load(['workspace_upload.js']);
  page.server.job = { phase: 'cancelled', project: 'p1', groups: [], error: 'Upload stopped; the next upload resumes where it stopped',
    results: { [RUN_B]: { status: 'cancelled' } } };
  const host = page.document.createElement('div');
  const ctx = { api: page.api, node: page.node, project: 'p1', server: LAB.id, serverName: LAB.name, protocol: 'local' };
  page.document.body.appendChild(host);
  page.sandbox.ArchiveUpload.watch(host, ctx, () => {});
  await settled();
  const note = host.querySelectorAll('p').find((p) => /A receipt is kept/.test(p.textContent));
  assert.ok(note, host.textContent);
  assert.equal(note.textContent, '1 stopped. A receipt is kept with each session.');
});

test('another experiment\'s upload is said in this one\'s Upload block, with Cancel upload', async () => {
  const page = load(['workspace_upload.js']);
  page.server.job = { phase: 'copying', project: 'p2', groups: [], results: {}, progress: {} };
  const host = page.document.createElement('div');
  const ctx = { api: page.api, node: page.node, project: 'p1', server: LAB.id, serverName: LAB.name, protocol: 'local' };
  page.document.body.appendChild(host);
  page.sandbox.ArchiveUpload.watch(host, ctx, () => {});
  await settled();
  assert.match(host.textContent, /An upload of another experiment is running\. Uploads go one at a time\./);
  const keys = host.querySelectorAll('button');
  assert.deepEqual(keys.map((b) => [b.textContent, b.dataset.act, b.dataset.do]), [['Cancel upload', 'do', 'upload-cancel']]);
  /* This experiment's own upload keeps its progress line and its Stop. */
  const own = load(['workspace_upload.js']);
  own.server.job = { phase: 'copying', project: 'p1', groups: [], results: {}, progress: {} };
  const mine = own.document.createElement('div');
  own.document.body.appendChild(mine);
  own.sandbox.ArchiveUpload.watch(mine, { ...ctx, api: own.api, node: own.node }, () => {});
  await settled();
  assert.deepEqual(mine.querySelectorAll('button').map((b) => b.textContent), ['Stop']);
  /* Once it ended there is nothing to cancel. */
  const over = load(['workspace_upload.js']);
  over.server.job = { phase: 'done', project: 'p2', groups: [], results: {} };
  const none = over.document.createElement('div');
  over.document.body.appendChild(none);
  over.sandbox.ArchiveUpload.watch(none, { ...ctx, api: over.api, node: over.node }, () => {});
  await settled();
  assert.equal(none.querySelectorAll('button').length, 0);
});
