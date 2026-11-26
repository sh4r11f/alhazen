/* Every route and every dialog is drawn whatever the launcher answers.
 *
 * The page is booted in Node (load_workspace.mjs) on the answers of real
 * projects: fixtures/workspace_fx/<version>.json holds what a launcher of this
 * branch answers for a scaffolded experiment pinned to alhazen 3.9.9, 3.14.0,
 * 3.16.0 and the current one. Then each FX source in turn is answered null,
 * {}, its empty stand-in, an error, and what the oldest project answers.
 *
 * Nothing may be thrown, caught by a guard or written to console.error, and
 * Session setup must have its launch row with Start run every time.
 */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { SOURCE_PATHS, answersFrom, fixture, loadWorkspace } from './load_workspace.mjs';

const VERSIONS = ['3.9.9', '3.14.0', '3.16.0', 'current'];
const ROUTES = ['#/setup', '#/live', '#/sessions', '#/sessions/none', '#/results', '#/general', '#/data', '#/monitor',
  '#/settings/experiments', '#/settings/rigs', '#/settings/servers', '#/settings/account', '#/setup?settings=1'];
const clone = (v) => JSON.parse(JSON.stringify(v));
const short = (list) => list.map((x) => x.split('\n').slice(0, 3).join(' | ').slice(0, 400));

async function drawAll(answer, label) {
  const page = await loadWorkspace({answer});
  assert.equal(page.boot(), '', `${label}: the page booted`);
  const bad = [];
  const note = (where) => { const p = page.problems(); if (p.length) bad.push(`${where}: ${short(p).join(' ;; ')}`); page.clear(); };
  note('boot');
  for (const r of ROUTES) {
    await page.go(r); note(r);
    if (r.startsWith('#/setup')) assert.match(page.launch(), /data-act="r4-start"/, `${label} ${r}: the launch row has Start run`);
  }
  await page.go('#/setup');
  for (const name of Object.keys(page.U.dialogs)) { await page.open(name); note(`dialog ${name}`); await page.open(name, '', 'text'); note(`dialog ${name} (text)`); page.close(); }
  await page.go('#/setup'); note('#/setup after the dialogs');
  assert.match(page.launch(), /data-act="r4-start"/, `${label}: the launch row is still there`);
  assert.deepEqual(bad, [], label);
  return page;
}

for (const v of VERSIONS) {
  test(`every route and dialog is drawn for a project on alhazen ${v}`, async () => {
    await drawAll(answersFrom(fixture(v)), v);
  });
}

test('a project with no calibration presets says so and keeps its launch row', async () => {
  const fx = fixture('3.9.9');
  assert.equal(fx.session_rig.calibration_presets, null, 'the 3.9.9 project answers null for its presets');
  const page = await loadWorkspace({answer: answersFrom(fx)});
  assert.deepEqual(page.problems(), []);
  assert.match(page.main(), /This experiment has no calibration presets \(configs\/calibration\.yaml\)/);
  assert.match(page.main(), /<button type="button" class="setkey" disabled[^>]*>Settings<\/button>/);
  assert.match(page.launch(), /data-act="r4-start"/);
  assert.equal(page.document.querySelectorAll('.cstage').length >= 5, true, 'the five stages are drawn');
});

test('an interpreter with no PsychoPy is said beside Mode, with the mode that runs without it', async () => {
  const fx = fixture('3.9.9');
  assert.equal(fx.experiments.projects[0].psychopy_version, null);
  const page = await loadWorkspace({answer: answersFrom(fx)});
  page.K.setup.headless = false; page.K.setSetup('mode', 'test'); await page.settle();
  const note = page.document.querySelector('[data-mode-caution]');
  assert.equal(note.hidden, false);
  assert.match(note.textContent, /has no PsychoPy\. Simulate with Headless simulation and Record movies run without it\./);
  await page.act(note.querySelector('[data-act="r4-headless"]'));
  assert.equal(page.K.setup.mode, 'simulate');
  assert.equal(page.K.setup.headless, true);
  assert.equal(page.document.querySelector('[data-mode-caution]').hidden, true);
  assert.deepEqual(page.problems(), []);
});

/* Each source answered wrongly in turn, the rest as the current project answers. */
const OLD = fixture('3.9.9');
for (const key of Object.keys(SOURCE_PATHS)) {
  const variants = {
    'null': () => null,
    '{}': () => ({}),
    'its empty stand-in': (page) => page,
    'an error': () => { throw new Error('the launcher could not answer'); },
    'a list': () => [],
    'what a 3.9.9 project answers': () => clone(OLD[key]),
  };
  for (const [name, make] of Object.entries(variants)) {
    /* Without /api/state there is no workspace to draw: the page says so instead (workspace_boot.js). */
    if (key === 'experiments' && name === 'an error') continue;
    test(`${key} answered ${name}: every route and dialog is still drawn`, async () => {
      const fx = fixture('current');
      if (name === 'its empty stand-in') { const probe = await loadWorkspace({answer: answersFrom(fx)}); fx[key] = clone(probe.Safe.empty(key)); await drawAll(answersFrom(fx), `${key} = stand-in`); return; }
      const base = answersFrom(fx);
      await drawAll((path, body) => (path.split('?')[0] === SOURCE_PATHS[key] && body === undefined ? make() : base(path, body)), `${key} = ${name}`);
    });
  }
}

/* What the page reads on demand (a session's record, a config file, a rig's history) answered wrongly. */
for (const [name, other] of Object.entries({'null': () => null, '{}': () => ({}), 'a list': () => []})) {
  test(`every on-demand read answered ${name}: every route and dialog is still drawn`, async () => {
    await drawAll(answersFrom(fixture('current'), other), `on demand = ${name}`);
  });
}

test('a part that throws is said in its place and the launch row is still drawn', async () => {
  const page = await loadWorkspace({answer: answersFrom(fixture('current'))});
  page.window.B.checks = () => { throw new Error('made to fail'); };
  page.K.onRefresh.push(function failing() { throw new Error('a step made to fail'); });
  const html = page.Safe.part('Block checks', page.window.B.checks);
  assert.match(html, /This part could not be drawn: made to fail/);
  assert.match(html, /<summary>Console details<\/summary>/);
  await page.go('#/general'); await page.go('#/setup');
  assert.match(page.main(), /This part could not be drawn: a step made to fail/);
  assert.match(page.launch(), /data-act="r4-start"/);
  assert.equal(page.thrown.length, 0);
});
