/* Another experiment is opened in place, and the dashboard opens on Overview.
 *
 * The page is booted in Node (load_workspace.mjs) on a launcher with several
 * registered experiments: three open ones (two of them with the same title)
 * and an archived one. Opening another experiment must not load the page
 * again, must read only the parts that are an experiment's own, and must
 * leave the sidebar where it is; of several openings in a row only the last
 * may land. With no page named the dashboard opens on Overview and reads
 * nothing of any one experiment, unless a session is running; the addresses
 * of before (#/setup, #/live, …) still open their pages.
 */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { SOURCE_PATHS, answersFrom, fixture, loadWorkspace } from './load_workspace.mjs';

const OWN = ['system', 'subjects', 'sessions', 'data_roots', 'session_rig', 'task_schema', 'training'];
const OWN_PATHS = OWN.map((k) => SOURCE_PATHS[k]).sort();
const MACHINE_PATHS = Object.entries(SOURCE_PATHS).filter(([k]) => !OWN.includes(k)).map(([, p]) => p);
const bare = (path) => path.split('?')[0];
const projectOf = (path) => new URLSearchParams(path.split('?')[1] || '').get('project') || '';

const LAUNCH = {id: 'a1b2c3d4e5f60718', mode: 'simulate', status: 'running', started: '2026-11-26T09:24:00+00:00', finished: null, subject: '', session: 1, rig: 'mac', rig_name: 'mac', parameter_set: 'task', seed: 7, command: ['python', 'run.py']};

/* A launcher with four experiments. Each answers its own parts: a subject named after it, and (for A) a session. */
function launcher({active = '', hold = null} = {}) {
  const fx = fixture('current'), base = fx.experiments.projects[0];
  const make = (id, more) => Object.assign(structuredClone(base), {id, name: id, slug: id, title: id, path: `/lab/experiments/${id}`}, more);
  const A = Object.assign(base, {title: 'Dot probe'});
  const B = make('bbbb000000000002', {title: 'Dot probe', path: '/lab/pilots/dot_probe', version: '0.2.0'});
  const C = make('cccc000000000003', {title: 'Gap saccade', alhazen_version: '3.20.0'});
  const Z = make('dddd000000000004', {title: 'Old study', archived: true});
  fx.experiments.projects = [A, B, C, Z];
  if (active) { const run = Object.assign({}, LAUNCH, {project: active}); fx.experiments.runs = [run]; fx.experiments.active = run.id; }
  const own = (key, id) => {
    const v = structuredClone(fx[key]);
    if (key === 'subjects') v.subjects = [{id: 's-' + id, code: id.slice(0, 4), initials: 'XX', status: 'active'}];
    if (key === 'sessions') {
      v.launches = active === id ? [Object.assign({}, LAUNCH, {project: id})] : [];
      v.sessions = id === A.id && !active ? [{id: 'sub-001/ses-001/run-01', subject: '001', session: 1, mode: 'run', trials: 20, root: 'r1', root_kind: 'real', root_path: '/lab/experiments/a/data', date: '2026-11-20T10:00:00+00:00'}] : [];
    }
    return v;
  };
  const overview = () => ({projects: fx.experiments.projects.map((p) => ({id: p.id, sessions: p.id === A.id ? 3 : 0, last_session: p.id === A.id ? '2026-11-20T10:00:00+00:00' : null, launches: 0,
    has_data: p.id === A.id, has_results: p.id === A.id, rig: p.id === A.id ? 'lab' : null, running: p.id === active, problem: p.id === C.id ? 'configs/rig-lab.yaml cannot be read' : null}))});
  const byPath = Object.fromEntries(Object.entries(SOURCE_PATHS).map(([k, p]) => [p, k]));
  const answer = (path, body) => {
    if (body !== undefined) return {status: 'ok'};
    const key = byPath[bare(path)], id = projectOf(path);
    if (bare(path) === '/api/manage/overview') return overview();
    if (path.startsWith('/api/runs/')) return path.endsWith('/live') ? {trials: 0} : Object.assign({}, LAUNCH, {log: '', artifacts: [], viewer: null, monitor: null});
    if (!key) throw Object.assign(new Error('Not found'), {status: 404});
    const value = OWN.includes(key) && key !== 'system' ? own(key, id) : structuredClone(fx[key]);
    /* A test may keep an experiment's answers back, and let them go later. */
    const gate = hold && OWN.includes(key) && hold[id];
    return gate ? gate.then(() => value) : value;
  };
  return {fx, A: A.id, B: B.id, C: C.id, Z: Z.id, answer};
}
const gate = () => { let open; const p = new Promise((r) => { open = r; }); p.open = open; return p; };
const clean = (page, label) => assert.deepEqual(page.problems(), [], `${label}: nothing thrown, caught or logged`);
/* Plain arrays of this realm: what the page holds was made in its own. */
const subjectCodes = (page) => Array.from(page.K.subjects, (s) => s.code);
const crumb = (page) => page.document.getElementById('crumb').textContent;

test('opening another experiment does not load the page again and reads only its own parts', async () => {
  const L = launcher(), page = await loadWorkspace({answer: L.answer, hash: `#/setup?project=${L.A}`});
  assert.equal(page.Boot.project, L.A);
  const side = page.document.getElementById('side'), main = page.document.getElementById('main'), brand = page.document.querySelector('.brand');
  assert.ok(brand.querySelector('.brandmark') && brand.querySelector('.brandring'), 'the brand mark has its ring');
  assert.equal(brand.getAttribute('href'), '#/overview', 'the brand mark links to Overview');
  page.S4.run.id = 'left-over'; page.K.details.x = {}; page.K.tempParams = {a: 1};
  page.asked.length = 0;
  page.Boot.open(L.B);
  /* While it is read: the same sidebar, the ring, and the main area marked busy. */
  assert.equal(page.Boot.opening, L.B);
  assert.equal(main.getAttribute('aria-busy'), 'true');
  assert.ok(page.document.body.classList.contains('is-loading') && page.document.body.classList.contains('is-opening'));
  assert.equal(page.document.getElementById('side'), side, 'the sidebar is the one that was there');
  assert.equal(page.boot(), '', 'no loading text takes the page');
  await page.settle();
  assert.equal(page.reloads, 0, 'the page was not loaded again');
  assert.equal(page.Boot.project, L.B); assert.equal(page.K.proj.id, L.B); assert.equal(page.Boot.opening, null);
  assert.equal(page.hash, `#/setup?project=${L.B}`);
  assert.equal(page.document.getElementById('side'), side); assert.equal(page.document.getElementById('main'), main);
  assert.equal(main.getAttribute('aria-busy'), null);
  assert.ok(!page.document.body.classList.contains('is-loading') && !page.document.body.classList.contains('is-opening'));
  /* Only the experiment's own parts were read, each once, for the new experiment; nothing machine-wide. */
  const sources = page.asked.filter((p) => Object.values(SOURCE_PATHS).includes(bare(p)));
  assert.deepEqual(sources.map(bare).sort(), OWN_PATHS);
  assert.ok(sources.every((p) => projectOf(p) === L.B), 'each was asked for the new experiment');
  assert.deepEqual(page.asked.filter((p) => MACHINE_PATHS.includes(bare(p))), []);
  /* What was the old experiment's is gone. */
  assert.deepEqual(subjectCodes(page), ['bbbb']);
  assert.equal(page.S4.run.id, ''); assert.deepEqual(Object.keys(page.K.details), []); assert.equal(page.K.tempParams, null);
  assert.equal(page.K.setup.experiment, L.B);
  assert.match(page.launch(), /data-act="r4-start"/, 'Session setup of the new experiment has Start run');
  assert.match(crumb(page), /Dot probe/);
  clean(page, 'after opening B');
});

test('the open-project action, a tile and the sidebar open in place', async () => {
  const L = launcher(), page = await loadWorkspace({answer: L.answer, hash: '#/overview'});
  const tileC = page.document.querySelectorAll('a.xtile').find((a) => a.getAttribute('href').includes(L.C));
  assert.equal(tileC.getAttribute('href'), `#/setup?project=${L.C}`, 'a tile is a link to the experiment’s Session setup');
  await page.go(tileC.getAttribute('href'));
  assert.equal(page.K.proj.id, L.C); assert.match(page.launch(), /r4-start/);
  const other = page.document.querySelectorAll('#tree a.exp').find((a) => a.getAttribute('href').includes(L.A));
  await page.go(other.getAttribute('href'));
  assert.equal(page.K.proj.id, L.A);
  const btn = page.document.createElement('button'); btn.setAttribute('data-do', 'open-project'); btn.setAttribute('data-arg', L.B); page.document.getElementById('main').append(btn);
  await page.K.acts.do(btn, {preventDefault() {}}); await page.settle();
  assert.equal(page.K.proj.id, L.B);
  assert.equal(page.reloads, 0);
  clean(page, 'tile, sidebar, action');
});

test('of A, B, C opened in a row only C lands, and late answers are dropped', async () => {
  const hold = {}, L = launcher({hold}), page = await loadWorkspace({answer: L.answer, hash: `#/setup?project=${L.A}`});
  hold[L.B] = gate(); hold[L.C] = gate();
  page.Boot.open(L.B); await page.settle();
  assert.equal(page.Boot.project, L.A, 'B has not arrived: A is still what is shown'); assert.equal(page.Boot.opening, L.B);
  page.Boot.open(L.C); await page.settle();
  assert.equal(page.Boot.opening, L.C);
  /* C answers first, then B: B is not what was asked for last. */
  hold[L.C].open(); await page.settle();
  assert.equal(page.Boot.project, L.C); assert.deepEqual(subjectCodes(page), ['cccc']);
  hold[L.B].open(); await page.settle();
  assert.equal(page.Boot.project, L.C); assert.equal(page.K.proj.id, L.C); assert.deepEqual(subjectCodes(page), ['cccc']);
  assert.equal(page.hash, `#/setup?project=${L.C}`); assert.equal(page.Boot.opening, null);
  assert.ok(!page.document.body.classList.contains('is-loading'), 'the ring has stopped');
  assert.equal(page.reloads, 0);
  clean(page, 'A, B, C');
});

test('B answering before C still leaves C: the order of answers does not matter', async () => {
  const hold = {}, L = launcher({hold}), page = await loadWorkspace({answer: L.answer, hash: `#/setup?project=${L.A}`});
  hold[L.B] = gate(); hold[L.C] = gate();
  page.Boot.open(L.B); await page.settle(); page.Boot.open(L.C); await page.settle();
  hold[L.B].open(); await page.settle();
  assert.equal(page.Boot.project, L.A, 'B was overtaken: it does not land'); assert.equal(page.Boot.opening, L.C);
  hold[L.C].open(); await page.settle();
  assert.equal(page.Boot.project, L.C); assert.deepEqual(subjectCodes(page), ['cccc']);
  clean(page, 'B before C');
});

test('a part read for the experiment that was open does not land in the next one', async () => {
  const hold = {}, L = launcher({hold}), page = await loadWorkspace({answer: L.answer, hash: `#/setup?project=${L.A}`});
  hold[L.A] = gate();
  const late = page.Boot.load(['subjects']);
  await page.go(`#/setup?project=${L.B}`);
  hold[L.A].open(); await late; await page.settle();
  assert.deepEqual(subjectCodes(page), ['bbbb']);
  assert.deepEqual(Array.from(page.window.FX.subjects.subjects, (s) => s.code), ['bbbb']);
});

test('no page named and no session running: Overview, and nothing of any one experiment is read', async () => {
  const L = launcher(), page = await loadWorkspace({answer: L.answer, hash: null, project: L.B});
  assert.equal(page.hash, '#/overview');
  assert.equal(page.Boot.project, '', 'the experiment opened last here does not decide the landing page');
  assert.equal(page.boot(), '');
  assert.deepEqual(page.asked.filter((p) => projectOf(p)), [], 'nothing was asked for one experiment');
  assert.equal(page.asked.filter((p) => bare(p) === '/api/manage/overview').length, 1, 'the tiles come from one request');
  assert.equal(crumb(page), 'Workspace/Overview');
  const main = page.document.getElementById('main');
  assert.equal(main.querySelector('h1').textContent, 'Overview');
  /* Three open experiments as tiles; the archived one under its own disclosure. */
  const tiles = main.querySelectorAll('.xgrid a.xtile'), arch = main.querySelector('details.xarch');
  assert.equal(tiles.length, 4); assert.equal(arch.querySelectorAll('a.xtile').length, 1);
  assert.equal(arch.querySelector('summary').textContent, 'Archived'); assert.match(arch.textContent, /Old study/);
  /* The two with one title are told apart by their folders. */
  const twins = tiles.filter((t) => /Dot probe/.test(t.textContent)).map((t) => t.querySelector('.expsub').textContent);
  assert.deepEqual(twins.sort(), ['experiments/dot_probe', 'pilots/dot_probe']);
  const [a, , c] = tiles;
  assert.match(a.textContent, /3, last 20 Nov 2026/); assert.match(a.textContent, /Data and results/); assert.match(a.textContent, /lab last used/); assert.match(a.textContent, /v0\.1\.0/); assert.match(a.textContent, /3\.17\.0/);
  assert.match(c.textContent, /Not readable/); assert.match(c.textContent, /rig-lab\.yaml cannot be read/); assert.match(c.textContent, /3\.20\.0/);
  assert.doesNotMatch(main.textContent, /Running/);
  /* The sidebar: Overview first and current, no experiment selected, none of an experiment's pages. */
  const tree = page.document.getElementById('tree'), first = tree.querySelector('a');
  assert.equal(first.getAttribute('href'), '#/overview'); assert.equal(first.getAttribute('aria-current'), 'page');
  assert.equal(tree.querySelector('.pages'), null); assert.equal(tree.querySelector('[aria-expanded]'), null);
  assert.match(tree.textContent, /Open an experiment to see its pages/);
  for (const href of ['#/setup', '#/live', '#/sessions', '#/results', '#/general']) assert.equal(tree.querySelector(`a[href="${href}"]`), null);
  assert.equal(page.document.title, 'Overview · Alhazen dashboard');
  clean(page, 'Overview');
});

test('Overview with no experiment registered offers to register one', async () => {
  const L = launcher(); L.fx.experiments.projects = [];
  const page = await loadWorkspace({answer: L.answer, hash: null});
  assert.equal(page.hash, '#/overview');
  const main = page.document.getElementById('main');
  assert.match(main.textContent, /No experiment yet/);
  assert.ok(main.querySelector('.empty [data-act="open"][data-name="r4-register"]'), 'the empty page has the register key');
  await page.open('r4-register'); assert.notEqual(page.dialog(), '', 'the register dialog opens');
  clean(page, 'empty Overview');
});

test('leaving for Overview closes the experiment; coming back opens it again', async () => {
  const L = launcher(), page = await loadWorkspace({answer: L.answer, hash: `#/sessions?project=${L.A}`});
  await page.go('#/overview');
  assert.equal(page.Boot.project, ''); assert.equal(page.K.proj.id, ''); assert.equal(page.K.sessions.length, 0);
  assert.equal(page.document.querySelector('#tree .pages'), null);
  await page.go(`#/sessions?project=${L.A}`);
  assert.equal(page.K.proj.id, L.A); assert.equal(page.K.sessions.length, 1);
  assert.equal(page.reloads, 0);
  clean(page, 'to Overview and back');
});

test('no page named while a session runs: Live session of its experiment, and its tile says Running', async () => {
  const L = launcher({active: 'bbbb000000000002'}), page = await loadWorkspace({answer: L.answer, hash: null, project: L.C});
  assert.equal(page.Boot.project, L.B); assert.equal(page.hash, `#/live?project=${L.B}`);
  assert.equal(page.S4.run.state, 'running'); assert.equal(page.Live.run, LAUNCH.id);
  assert.match(crumb(page), /Live session/);
  /* Overview may be read while it runs: the experiment stays open and its monitor is not taken down. */
  await page.go('#/overview');
  assert.equal(page.Boot.project, L.B); assert.equal(page.Live.run, LAUNCH.id);
  const tiles = page.document.querySelectorAll('.xgrid a.xtile');
  assert.match(tiles[1].querySelector('.xt-tags').textContent, /Running/);
  assert.equal(tiles[0].querySelector('.xt-tags'), null);
  assert.equal(page.document.getElementById('runchip').hidden, false, 'the sidebar still shows the run');
  clean(page, 'landing on a run');
});

test('the experiment a session is running in is not left for another one', async () => {
  const L = launcher({active: 'bbbb000000000002'}), page = await loadWorkspace({answer: L.answer, hash: null});
  const main = page.document.getElementById('main'), drawn = main.innerHTML;
  page.asked.length = 0;
  await page.go(`#/setup?project=${L.C}`);
  assert.equal(page.Boot.project, L.B); assert.equal(page.K.proj.id, L.B);
  assert.equal(page.hash, `#/live?project=${L.B}`, 'the page stays where it was');
  assert.equal(page.document.getElementById('main'), main); assert.equal(page.document.getElementById('main').innerHTML, drawn, 'Live session is not drawn again');
  assert.equal(page.Live.run, LAUNCH.id, 'the run is still monitored'); assert.equal(page.S4.run.state, 'running');
  assert.deepEqual(page.asked.filter((p) => projectOf(p) === L.C), [], 'nothing of the other experiment was read');
  assert.match(page.document.getElementById('ktoast').textContent, /A session is running in Dot probe/);
  clean(page, 'held by a run');
});

test('Overview loaded again while a session runs still holds its experiment', async () => {
  const L = launcher({active: 'bbbb000000000002'}), page = await loadWorkspace({answer: L.answer, hash: '#/overview', project: L.C});
  assert.equal(page.hash, '#/overview'); assert.equal(page.Boot.project, L.B, 'the experiment the session runs in is the open one');
  assert.match(page.document.querySelectorAll('.xgrid a.xtile')[1].textContent, /Running/);
  await page.go(`#/setup?project=${L.A}`);
  assert.equal(page.Boot.project, L.B); assert.equal(page.K.proj.id, L.B); assert.equal(page.hash, '#/overview');
  assert.match(page.document.getElementById('ktoast').textContent, /A session is running in Dot probe/);
  /* Its own tile opens it. */
  await page.go(`#/setup?project=${L.B}`);
  assert.equal(page.hash, `#/setup?project=${L.B}`); assert.match(crumb(page), /Session setup/);
  clean(page, 'Overview, loaded again on a run');
});

test('the addresses of before still open their pages, on the experiment they mean', async () => {
  /* Opened fresh: the experiment is the one opened last here. */
  for (const [hash, shows] of [['#/setup', /Session setup/], ['#/live', /Live session/], ['#/sessions', /Sessions/], ['#/results', /Results/], ['#/general', /General/], ['#/data', /Data/], ['#/run', /Session setup/], ['#/history', /Sessions/]]) {
    const L = launcher(), page = await loadWorkspace({answer: L.answer, hash, project: L.C});
    assert.equal(page.Boot.project, L.C, `${hash}: the experiment opened last`);
    const [path, query] = page.hash.split('?');
    assert.equal(path, {'#/run': '#/setup', '#/history': '#/sessions'}[hash] || hash); assert.equal(query, `project=${L.C}`);
    assert.match(crumb(page), shows, hash); assert.match(crumb(page), /Gap saccade/, hash);
    clean(page, hash);
  }
  /* Inside the page: a link without an experiment means the open one, and its address says so. */
  const L = launcher(), page = await loadWorkspace({answer: L.answer, hash: `#/setup?project=${L.B}`});
  for (const hash of ['#/live', '#/sessions', '#/results', '#/setup?mode=test', '#/settings/rigs', '#/settings/experiments']) {
    await page.go(hash);
    assert.equal(page.Boot.project, L.B, hash);
    assert.equal(page.hash, hash + (hash.includes('?') ? '&' : '?') + `project=${L.B}`, hash);
    clean(page, hash);
  }
  assert.equal(page.reloads, 0);
  /* Settings opened fresh needs no experiment, and opens none. */
  const fresh = await loadWorkspace({answer: launcher().answer, hash: '#/settings/rigs'});
  assert.equal(fresh.Boot.project, ''); assert.equal(fresh.hash, '#/settings/rigs'); assert.match(crumb(fresh), /Rigs/);
  clean(fresh, 'Settings, fresh');
});

test('an address with its experiment comes back to that experiment and page: reload, Back and Forward', async () => {
  const L = launcher(), page = await loadWorkspace({answer: L.answer, hash: `#/results?project=${L.B}`, project: L.A});
  assert.equal(page.Boot.project, L.B, 'a reload: the address, not the experiment opened last'); assert.match(crumb(page), /Results/);
  await page.go(`#/sessions?project=${L.C}`);
  assert.equal(page.K.proj.id, L.C); assert.match(crumb(page), /Sessions/);
  /* Back. */
  await page.go(`#/results?project=${L.B}`);
  assert.equal(page.K.proj.id, L.B); assert.match(crumb(page), /Results/);
  /* An experiment that is no longer registered: Overview. */
  await page.go('#/setup?project=gone');
  assert.equal(page.hash, '#/overview'); assert.equal(page.Boot.project, '');
  assert.equal(page.reloads, 0);
  clean(page, 'Back and Forward');
});

test('the page opens in its frame, never on a screen of loading text', async () => {
  const L = launcher(); let seen = null;
  const page = await loadWorkspace({hash: null, answer: (path, body) => {
    if (!seen && path === '/api/state') seen = {};
    return L.answer(path, body);
  }});
  assert.equal(page.reloads, 0);
  /* The page as served: the sidebar with the mark and its ring, an empty main area marked busy, the words for a screen reader only. */
  const html = (await import('node:fs')).readFileSync(new URL('../../src/alhazen/cli/assets/workspace.html', import.meta.url), 'utf8');
  assert.match(html, /<body class="r4 is-loading">/);
  assert.match(html, /<aside class="side"[^>]*>\s*<div class="side-head"><span class="brand"><span class="markbox"><svg class="brandmark"[\s\S]*<svg class="brandring"/);
  assert.match(html, /<main id="main" aria-busy="true"><p class="boot sr" id="boot" role="status">/);
  assert.ok(!page.document.body.classList.contains('is-loading'), 'the ring stops once the page is drawn');
});

test('what keeps the page from starting is still said in words', async () => {
  const refused = await loadWorkspace({hash: '#/setup', answer: () => { throw Object.assign(new Error('The launcher is shutting down.'), {status: 503}); }});
  const note = refused.document.getElementById('boot');
  assert.equal(note.textContent, 'The workspace could not be read: The launcher is shutting down.');
  assert.ok(note.classList.contains('bad') && !note.classList.contains('sr'), 'the words are shown, not only read out');
  assert.ok(!refused.document.body.classList.contains('is-loading'));
  assert.ok(refused.document.querySelector('.side .brandmark'), 'under the same frame');
});
