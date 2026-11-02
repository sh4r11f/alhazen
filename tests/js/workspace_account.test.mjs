/* The Account page (workspace_account.js), in the fake DOM: read only, one
 * "Change on the platform" link per section, plain words when no library is
 * connected, and Mana's library said to keep its settings on the Mana page.
 * `api` fakes workspace_account.py's routes. */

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

const BASE = 'https://lab.example.org/';
const LINKS = {
  library: `${BASE}?ehv=machines`, account: `${BASE}?ehv=account&ehtab=profile`,
  machine: `${BASE}?ehv=machines`, servers: `${BASE}?ehv=account&ehtab=servers`,
  ai: `${BASE}?ehv=account&ehtab=ai`, github: `${BASE}?ehv=account&ehtab=github`,
  experiments: `${BASE}?ehv=mine`,
};
const SUMMARY = {
  host: 'server',
  account: { uid: 'u-ada', username: 'ada', name: 'Ada Lovelace', email: 'ada@example.org',
    affiliation: 'Lab', created: 1700000000000, role: null },
  machine: { id: 'm0a1b2c3d4e5', name: 'Booth', created: 1700000000000,
    token: { name: 'Booth', created: 1700000000000, lastUsed: 1700000500000 } },
  uploadServers: { kept: true, servers: [
    { name: 'Lab archive', protocol: 'sftp', host: 'archive.example.org', default: true },
    { name: 'Backup disk', protocol: 'local', host: null, default: false }] },
  ai: { kept: true, providers: [{ provider: 'openai', model: 'gpt-test', default: true }] },
  githubTokens: { kept: true, tokens: [{ repo: 'lab/dots', updated: 1700000000 }] },
  rigConfigs: { kept: true, machines: 2, configs: 3 },
  copies: 4,
  listings: { total: 2, public: 1, people: 0, private: 1 },
};
const CONNECTED = {
  configured: true, state: 'connected', message: '', stale: false, links: LINKS, summary: SUMMARY,
  library: { label: 'Lab platform', address: 'https://lab.example.org', kind: 'server',
    machine: 'booth-pc', copies: '/data/alhazen-experiments', expires: null,
    checkedAt: 1700000600000, readAt: 1700000600000, copiesReadAt: 1700000550000 },
};

function load(answer) {
  const document = new FakeDocument();
  const sandbox = { document, console, encodeURIComponent, URLSearchParams, Date, setTimeout: () => 0 };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(read('workspace_account.js'), sandbox);
  const calls = [];
  const api = async (url, body) => {
    calls.push([url, body]);
    if (url === '/api/account' || url === '/api/account/refresh') return JSON.parse(JSON.stringify(answer.current));
    throw new Error(`unexpected ${url}`);
  };
  const node = (tag, className, text) => {
    const n = document.createElement(tag);
    if (className) n.className = className;
    if (text !== undefined && text !== null) n.textContent = text;
    return n;
  };
  const target = document.createElement('section');
  document.body.appendChild(target);
  sandbox.WorkspaceAccount.show(target, { api, node });
  return { target, calls, sandbox };
}

const byText = (root, tag, text) => root.querySelectorAll(tag).find((n) => n.textContent === text);

test('the Account page shows the account read only, each section linking to the platform', async () => {
  const { target, calls } = load({ current: CONNECTED });
  await settled();
  assert.equal(target.querySelector('h1').textContent, 'Account');
  const sections = target.querySelectorAll('article');
  assert.deepEqual(sections.map((s) => s.dataset.section),
    ['library', 'account', 'machine', 'servers', 'ai', 'github', 'experiments']);
  // Read only: no form, no field, and the only button reads the account again.
  assert.equal(target.querySelectorAll('form').length, 0);
  assert.equal(target.querySelectorAll('input').length, 0);
  assert.deepEqual(target.querySelectorAll('button').map((b) => b.textContent), ['Check again']);
  // One plain link per section, to that section's page, in a new tab.
  for (const s of sections) {
    const links = s.querySelectorAll('a');
    assert.equal(links.length, 1, s.dataset.section);
    assert.equal(links[0].textContent, 'Change on the platform');
    assert.equal(links[0].href, LINKS[s.dataset.section]);
    assert.equal(links[0].target, '_blank');
    assert.match(links[0].rel, /noopener/);
  }
  const text = target.textContent;
  assert.match(text, /Connected to Lab platform/);
  assert.match(text, /Ada Lovelace/);
  assert.match(text, /u-ada/);
  assert.match(text, /m0a1b2c3d4e5/);
  assert.match(text, /Lab archive/);
  assert.match(text, /SFTP · archive\.example\.org/);
  assert.match(text, /A folder on the machine/);
  assert.match(text, /gpt-test/);
  assert.match(text, /lab\/dots/);
  assert.match(text, /3 configs on 2 machines/);
  assert.match(text, /4 copies/);
  assert.match(text, /2 \(1 public, 1 only you\)/);
  assert.equal(sections.find((s) => s.dataset.section === 'servers').querySelectorAll('.mrc-default-mark').length, 1);
  // Check again asks the platform now.
  byText(target, 'button', 'Check again').fire('click');
  await settled();
  assert.deepEqual(calls.map(([u]) => u), ['/api/account', '/api/account/refresh']);
});

test('with no library connected it says so and shows no account', async () => {
  const { target } = load({ current: { configured: false, state: 'not-connected', library: null,
    summary: null, links: {}, stale: false,
    message: 'No library is connected, so there is no account to show. Connect one on the Experiments page.' } });
  await settled();
  assert.match(target.textContent, /No library is connected/);
  assert.match(target.textContent, /Experiments page/);
  assert.equal(target.querySelectorAll('article').length, 0);
  assert.equal(target.querySelectorAll('a').length, 0);
  assert.equal(target.querySelectorAll('button').length, 0);
});

test('a signed-out machine keeps what was read before, said to be from then', async () => {
  const { target } = load({ current: { ...CONNECTED, state: 'signed-out', stale: true,
    message: 'Lab platform refused this machine’s token: it was revoked.' } });
  await settled();
  assert.match(target.textContent, /refused this machine’s token/);
  assert.match(target.textContent, /Showing what it said on/);
  assert.match(target.textContent, /Signed out/);
});

test('a Mana library says its settings live on the Mana page and shows what Mana keeps', async () => {
  const page = 'https://www.mana.space/home/u1/Apps/alhazen-experiment-platform';
  const { target } = load({ current: { ...CONNECTED,
    library: { ...CONNECTED.library, label: 'Mana', kind: 'mana', address: 'https://mana.example.org' },
    links: { library: page, account: page, machine: `${page}?ehv=machines`, servers: page, ai: page,
      github: page, experiments: `${page}?ehv=mine` },
    summary: { ...SUMMARY, host: 'mana', account: { uid: 'u1', name: null, role: null },
      uploadServers: { kept: false, servers: [] }, ai: { kept: false, providers: [] },
      githubTokens: { kept: false, tokens: [] } } } });
  await settled();
  const text = target.textContent;
  assert.match(text, /Account settings live on the Mana platform page/);
  assert.match(text, /Not kept in Mana: this machine keeps its own \(Servers page\)/);
  const servers = target.querySelectorAll('article').find((s) => s.dataset.section === 'servers');
  assert.equal(servers.querySelectorAll('a').length, 0);  // nothing to change there
  const account = target.querySelectorAll('article').find((s) => s.dataset.section === 'account');
  assert.equal(account.querySelector('a').href, page);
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

test('Account is its own page in the sidebar, beside Rigs and Servers', async () => {
  const app = loadWorkspace({ search: '?view=account' });
  app.server.state = { projects: [PROJECT], runs: [], active: null };
  app.server.configs = { 'configs/task.yaml': { text: 'trials: 4\n', values: { trials: 4 } } };
  await app.run('refresh()');
  await settled();
  assert.equal(app.byId('nav-account').href, '/?view=account');
  assert.equal(app.byId('nav-account').getAttribute('aria-current'), 'page');
  assert.equal(app.byId('nav-servers').getAttribute('aria-current'), 'false');
  assert.equal(app.byId('account-view').hidden, false);
  assert.equal(app.byId('servers-view').hidden, true);
  assert.equal(app.byId('home-view').hidden, true);
  assert.equal(app.byId('breadcrumb').textContent, 'Account');
  assert.equal(app.document.title, 'Account · Alhazen');
  // This loader runs without workspace_account.js: the page says so, never blank.
  assert.match(app.byId('account-view').textContent, /Account information is not available/);
  app.byId('nav-servers').fire('click', { preventDefault() {}, button: 0 });
  await settled();
  assert.equal(app.location.search, '?view=servers');
  assert.equal(app.byId('account-view').hidden, true);
});
