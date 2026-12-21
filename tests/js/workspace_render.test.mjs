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

/* A machine before its first rig config, as the launcher answers it: an ordinary state, so nothing is refused. */
function freshMachine(version) {
  const fx = fixture(version), was = fx.session_rig;
  fx.rig_configs = Object.assign({}, fx.rig_configs, {default: null, configs: []});
  fx.session_rig = {missing: 'no-rig-config', message: 'This machine has no rig config yet. Add one on the Rigs page, or run `alhazen rig init` in a terminal.',
    machine: null, config: null, configs: [], values: {}, events: was.events, task_events: was.task_events, events_source: null, dropped: [],
    reward_calibration: null, calibration_presets: was.calibration_presets, live_streams: null};
  return fx;
}
for (const v of VERSIONS) {
  test(`a fresh machine with no rig config, project on alhazen ${v}: every route and dialog is drawn and no source is refused`, async () => {
    const page = await drawAll(answersFrom(freshMachine(v)), `fresh machine, ${v}`);
    assert.deepEqual(page.refused.filter((p) => Object.values(SOURCE_PATHS).includes(p.split('?')[0])), []);
    assert.match(page.launch().replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' '), /Cannot start\. This machine has no rig config yet\. Add one in Settings, Rigs\./);
    assert.match(page.launch(), /data-act="r4-start"[^>]* disabled/);
    assert.equal(page.document.querySelectorAll('.cstage').length >= 5, true, 'the five stages are drawn');
  });
}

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

/* ---- A run from Session setup: its name, the Stop key, and the next session number ---- */
const LAUNCH = {id: 'a1b2c3d4e5f60718293a4b5c6d7e8f90', mode: 'simulate', subject: '', initials: '', session: 1, status: 'running', started: '2026-11-26T09:25:00+00:00', finished: null, rig_name: 'mac', parameter_set: 'task'};
function withRun(status, more = {}) {
  const fx = fixture('current'), pid = fx.experiments.projects[0].id, live = ['running', 'stopping'].includes(status);
  const launch = Object.assign({}, LAUNCH, {project: pid, status, finished: live ? null : '2026-11-26T09:25:34+00:00'}, more);
  fx.experiments.runs = [launch]; fx.experiments.active = live ? launch.id : null;
  fx.sessions.launches = [launch];
  fx.sessions.sessions = live ? [] : [{id: 'sub-sim/ses-001/run-01', launch: launch.id, subject: 'sim', session: 1, mode: 'simulate', trials: 20, root: 'r1', root_kind: 'rehearsal', root_path: '/home/lab/experiments/dot_probe/data-rehearsal', date: launch.started}];
  return fx;
}

test('a simulated session with no subject is sub-sim, and its mode is said once', async () => {
  const page = await loadWorkspace({answer: answersFrom(withRun('completed')), hash: '#/results'});
  await page.go('#/results');
  const s = page.K.sessions[0];
  assert.equal(s.name, 'sub-sim · ses 1');
  const option = page.document.querySelector('select[name="results-session"] option').textContent;
  assert.match(option, /^sub-sim · ses 1 · Simulate · /);
  assert.equal(option.match(/Simulate/g).length, 1);
  await page.go('#/sessions');
  const row = page.document.querySelector('#main table.tbl tbody tr');
  assert.equal(row.querySelector('a.rowlink').textContent, 'sub-sim · ses 1');
  assert.equal(row.textContent.match(/Simulate/g).length, 1);
  assert.equal(page.K.sessionName({mode: 'demo'}, null), 'No subject');
  assert.equal(page.K.sessionName({mode: 'run', subject: 's01', session: 3}, null), 'sub-s01 · ses 3');
  assert.deepEqual(page.problems(), []);
});

test('when a run ends the form moves on to the next session number without a reload', async () => {
  let fx = withRun('running');
  const page = await loadWorkspace({answer: (path, body) => answersFrom(fx)(path, body)});
  /* The form as it was when Start run was pressed: it still holds the session that is running. */
  page.K.setup.sessionNo = '1';
  assert.match(page.launch(), /data-act="r4-stop"/);
  fx = withRun('completed');
  await page.S4.refreshRuns(true); await page.settle();
  assert.equal(page.K.setup.sessionNo, '2');
  await page.go('#/setup?settings=1');
  assert.equal(page.document.querySelector('[data-bind="sessionNo"]').value, '2');
  /* A number the experimenter typed meanwhile is theirs. */
  const typed = await loadWorkspace({answer: (path, body) => answersFrom(fx)(path, body)});
  fx = withRun('running'); await typed.S4.refreshRuns(true); typed.K.setup.sessionNo = '7';
  fx = withRun('completed'); await typed.S4.refreshRuns(true);
  assert.equal(typed.K.setup.sessionNo, '7');
});

test('the Subject menu is greyed while an unregistered subject is typed, and back when it is cleared', async () => {
  const page = await loadWorkspace({answer: answersFrom(fixture('current')), hash: '#/setup'});
  const menu = () => page.document.querySelector('select[data-bind="subject"]'), typed = () => page.document.querySelector('[data-bind="usubject"]');
  const type = async (v) => { typed().value = v; typed().dispatchEvent(new page.window.Event('input', {bubbles: true})); typed().dispatchEvent(new page.window.Event('change', {bubbles: true})); await page.settle(); };
  await type(''); assert.equal(menu().disabled, false);
  await type('s77');
  assert.equal(menu().disabled, true, 'the typed subject is the one that launches');
  assert.match(menu().title, /Type an unregistered subject instead/);
  /* The button drawn over the menu is the part that is seen and pressed. */
  assert.ok(menu()._lb, 'the menu has its button'); assert.equal(menu()._lb.disabled, true); assert.match(menu()._lb.title, /Type an unregistered subject instead/);
  /* Drawn again (a reload, a background refresh): still greyed. */
  await page.go('#/general'); await page.go('#/setup');
  assert.equal(menu().disabled, true);
  await type('');
  assert.equal(menu().disabled, false); assert.equal(menu().title, '');
  assert.equal(menu()._lb.disabled, false); assert.equal(menu()._lb.getAttribute('title'), null);
  assert.deepEqual(page.problems(), []);
});

test('a launch that wrote no session folder does not use up a session number', async () => {
  /* Refused or failed before a folder was written: the launch is listed, no session on disk belongs to it. */
  const refused = (status) => { const fx = withRun(status); fx.sessions.sessions = []; return fx; };
  let fx = withRun('running');
  const page = await loadWorkspace({answer: (path, body) => answersFrom(fx)(path, body)});
  page.K.setup.sessionNo = '1';
  fx = refused('failed');
  await page.S4.refreshRuns(true); await page.settle();
  assert.equal(page.K.setup.sessionNo, '1', 'the next try keeps the number');
  /* After a reload too: the number offered follows the last session that was written, not the last launch. */
  const again = await loadWorkspace({answer: answersFrom(refused('failed'))});
  assert.equal(again.K.setup.sessionNo, '1');
  assert.equal(again.K.nextSessionNo(), '1');
  const written = await loadWorkspace({answer: answersFrom(withRun('failed'))});
  assert.equal(written.K.setup.sessionNo, '2', 'a run that failed after it wrote its folder used its number');
});

test('a session written to a data folder of one run uses up its session number, though it is not listed', async () => {
  /* The rig was changed for that run alone: its data folder is none the history lists, and the launch says a folder was written. */
  const once = (status) => { const fx = withRun(status); fx.sessions.sessions = []; for (const l of fx.sessions.launches) l.wrote_session = true; return fx; };
  let fx = withRun('running');
  const page = await loadWorkspace({answer: (path, body) => answersFrom(fx)(path, body)});
  page.K.setup.sessionNo = '1';
  fx = once('completed');
  await page.S4.refreshRuns(true); await page.settle();
  assert.equal(page.K.setup.sessionNo, '2');
  const again = await loadWorkspace({answer: answersFrom(once('completed'))});
  assert.equal(again.K.nextSessionNo(), '2');
});

test('Stop asks with its own words, and says Stopping while the run is being stopped', async () => {
  let fx = withRun('running');
  const page = await loadWorkspace({answer: (path, body) => (path === '/api/stop' ? {ok: true} : answersFrom(fx)(path, body))});
  const stop = page.document.querySelector('[data-launch="row"] [data-act="r4-stop"]');
  assert.equal(stop.textContent.trim(), 'Stop run');
  await page.act(stop);
  const yes = page.document.querySelector('[data-act="r4-stop-yes"]');
  assert.equal(yes.textContent.trim(), 'Yes, stop the run');
  assert.equal(page.document.querySelector('[data-act="r4-stop-no"]').textContent.trim(), 'Keep running');
  fx = withRun('stopping');
  await page.act(yes);
  const key = page.document.querySelector('[data-launch="row"] [data-act="r4-stop"]');
  assert.equal(key.textContent.trim(), 'Stopping…');
  assert.equal(key.disabled, true);
  /* Opened afresh while the launcher is still stopping it: the same. */
  const late = await loadWorkspace({answer: answersFrom(fx)});
  const again = late.document.querySelector('[data-launch="row"] [data-act="r4-stop"]');
  assert.equal(again.textContent.trim(), 'Stopping…');
  assert.equal(again.disabled, true);
});

test('experiments that share a title are told apart by their folder', async () => {
  const fx = fixture('current'), a = fx.experiments.projects[0];
  const b = Object.assign(clone(a), {id: 'b'.repeat(16), path: '/home/lab/experiments/copy/dot_probe'}), c = Object.assign(clone(a), {id: 'c'.repeat(16), path: '/home/lab/experiments/mib-rdk-old', title: a.title});
  fx.experiments.projects.push(b, c);
  const page = await loadWorkspace({answer: answersFrom(fx)});
  const tree = [...page.document.querySelectorAll('#tree a.exp')];
  assert.equal(tree.length, 3);
  assert.deepEqual(tree.map((n) => n.querySelector('.expsub').textContent), ['experiments/dot_probe', 'copy/dot_probe', 'mib-rdk-old']);
  assert.equal(tree[0].title, `${a.title} · ${a.path}`);
  assert.match(page.document.getElementById('crumb').textContent, /experiments\/dot_probe/);
  await page.go('#/settings/experiments');
  assert.equal(page.document.querySelectorAll('#exps .exptitle .crumbsub').length, 3);
  /* One title, one line: no folder is added when nothing collides. */
  const alone = await loadWorkspace({answer: answersFrom(fixture('current'))});
  assert.equal(alone.document.querySelector('#tree a.exp .expsub'), null);
  assert.equal(alone.document.querySelector('#tree a.exp').title, `${a.title} · ${a.path}`);
});
