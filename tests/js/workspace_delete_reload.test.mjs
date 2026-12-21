/* Deleting an experiment from the dashboard, and reading an updated one again.
 *
 * Every Overview tile carries its own menu (beside its link, not in it):
 * Open, Reload from disk, Archive or Restore, Delete from dashboard. None of
 * them needs the experiment opened first. Deleting the open experiment goes
 * to Overview; deleting another keeps the page. A folder that is registered
 * already is not refused by the Register dialog: registering it again reads
 * it afresh (after it was updated to a newer version).
 */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { SOURCE_PATHS, fixture, loadWorkspace } from './load_workspace.mjs';

const bare = (path) => path.split('?')[0];

function launcher() {
  const fx = fixture('current'), base = fx.experiments.projects[0];
  const make = (id, more) => Object.assign(structuredClone(base), {id, name: id, slug: id, title: id, path: `/lab/experiments/${id}`}, more);
  const A = Object.assign(base, {title: 'Dot probe'});
  const B = make('bbbb000000000002', {title: 'Gap saccade'});
  const Z = make('dddd000000000004', {title: 'Old study', archived: true});
  fx.experiments.projects = [A, B, Z];
  const posted = [];
  const overview = () => ({projects: fx.experiments.projects.map((p) => ({id: p.id, sessions: p.id === B.id ? 2 : 0, last_session: null, launches: 0, has_data: false, has_results: false, rig: null, running: false, problem: null}))});
  const byPath = Object.fromEntries(Object.entries(SOURCE_PATHS).map(([k, p]) => [p, k]));
  const answer = (path, body) => {
    if (body !== undefined) {
      posted.push([bare(path), body]);
      if (bare(path) === '/api/projects/remove') { fx.experiments.projects = fx.experiments.projects.filter((p) => p.id !== body.id); return {ok: true}; }
      if (bare(path) === '/api/manage/register') { const p = fx.experiments.projects.find((x) => x.path === body.path); if (p) p.alhazen_version = '4.1.0'; return p || {}; }
      if (bare(path) === '/api/manage/archive') { const p = fx.experiments.projects.find((x) => x.id === body.project); p.archived = body.archived; return p; }
      return {status: 'ok'};
    }
    if (bare(path) === '/api/manage/overview') return overview();
    const key = byPath[bare(path)];
    if (!key) throw Object.assign(new Error('Not found'), {status: 404});
    return structuredClone(fx[key]);
  };
  return {fx, A: A.id, B: B.id, Z: Z.id, answer, posted};
}
const clean = (page, label) => assert.deepEqual(page.problems(), [], `${label}: nothing thrown, caught or logged`);
const menuOf = (page, id) => page.document.getElementById(`menu-xt-${id}`);
const item = (menu, label) => menu.querySelectorAll('button, a').find((b) => b.textContent === label);
const titles = (page) => page.document.querySelectorAll('.xgrid a.xtile').map((t) => t.querySelector('.xt-title').textContent);

test('every Overview tile has a menu beside its link, with Delete and Reload', async () => {
  const L = launcher(), page = await loadWorkspace({answer: L.answer, hash: '#/overview'});
  for (const id of [L.A, L.B, L.Z]) {
    const menu = menuOf(page, id);
    assert.ok(menu, `tile ${id} has a menu`);
    assert.ok(!menu.closest('a'), 'the menu is not inside the tile link');
    const button = page.document.querySelector(`[data-menu="xt-${id}"]`);
    assert.ok(button && !button.closest('a'), 'its key is not inside the tile link');
    assert.deepEqual(menu.querySelectorAll('button, a').map((b) => b.textContent), ['Open', 'Reload from disk', id === L.Z ? 'Restore' : 'Archive…', 'Delete from dashboard…']);
  }
  clean(page, 'overview');
});

test('deleting from a tile names that experiment, keeps the files and stays on Overview', async () => {
  const L = launcher(), page = await loadWorkspace({answer: L.answer, hash: '#/overview'});
  const del = item(menuOf(page, L.B), 'Delete from dashboard…');
  assert.equal(del.dataset.arg, L.B);
  await page.open(del.dataset.name, del.dataset.arg);
  const dlg = page.dialog();
  assert.match(dlg, /Delete Gap saccade from the dashboard\?/);
  assert.match(dlg, /its 2 session records/);
  assert.match(dlg, /\/lab\/experiments\/bbbb000000000002/); assert.match(dlg, /are not touched/);
  const yes = page.document.getElementById('u5dialog').querySelector('[data-do="unregister"]');
  assert.equal(yes.dataset.arg, L.B);
  await page.act(yes);
  assert.deepEqual(L.posted.filter(([p]) => p === '/api/projects/remove'), [['/api/projects/remove', {id: L.B}]]);
  assert.equal(page.hash, '#/overview');
  assert.ok(!titles(page).some((t) => /Gap saccade/.test(t)), 'its tile is gone');
  assert.equal(page.reloads, 0);
  clean(page, 'delete from a tile');
});

test('deleting the open experiment goes to Overview', async () => {
  const L = launcher(), page = await loadWorkspace({answer: L.answer, hash: `#/general?project=${L.A}`});
  assert.equal(page.K.proj.id, L.A);
  assert.match(page.main(), /Delete from dashboard…/);
  assert.doesNotMatch(page.main(), /Unregister/);
  await page.open('unregister');
  assert.match(page.dialog(), /Delete Dot probe from the dashboard\?/);
  await page.act(page.document.getElementById('u5dialog').querySelector('[data-do="unregister"]'));
  assert.deepEqual(L.posted.filter(([p]) => p === '/api/projects/remove').map(([, b]) => b.id), [L.A]);
  assert.equal(page.hash, '#/overview');
  clean(page, 'delete the open one');
});

test('Reload from disk registers the folder again without opening it', async () => {
  const L = launcher(), page = await loadWorkspace({answer: L.answer, hash: '#/overview'});
  const reload = item(menuOf(page, L.B), 'Reload from disk');
  const before = page.asked.length;
  await page.act(reload);
  assert.deepEqual(L.posted.filter(([p]) => p === '/api/manage/register'), [['/api/manage/register', {project: 'bbbb000000000002', path: '/lab/experiments/bbbb000000000002', python: ''}]]);
  assert.ok(page.asked.slice(before).some((p) => bare(p) === '/api/manage/overview'), 'the tiles are read again');
  assert.equal(page.hash, '#/overview');
  clean(page, 'reload');
});

test('the Register dialog takes a folder that is registered already', async () => {
  const L = launcher(), page = await loadWorkspace({answer: L.answer, hash: '#/overview'});
  await page.open('register');
  const d = page.document.getElementById('u5dialog'), form = page.U.formOf(d.querySelector('[data-do="register"]'));
  form.form.values.folder = '/lab/experiments/bbbb000000000002';
  assert.doesNotMatch(page.dialog(), /already registered\./);
  await page.act(d.querySelector('[data-do="register"]'));
  assert.deepEqual(L.posted.filter(([p]) => p === '/api/manage/register').map(([, b]) => b.path), ['/lab/experiments/bbbb000000000002']);
  clean(page, 'register again');
});
