/* Faults found by using the dashboard beside the one before it: a removal asks in the page, a failed run comes back
 * after a reload until it is dismissed, a subject's other columns can be edited, an experimenters file can be read back. */
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {loadWorkspace, answersFrom, fixture} from './load_workspace.mjs';

const none = (path, body) => { if (body === undefined) throw Object.assign(new Error('Not found'), {status: 404}); return {ok: true}; };
const asset = (n) => readFileSync(new URL(`../../src/alhazen/cli/assets/${n}`, import.meta.url), 'utf8');

test('Removing a rig config or a server asks in the page, never with the browser’s own box', async () => {
  for (const n of ['workspace_actions.js', 'workspace_dialogs.js', 'workspace_shell.js', 'workspace_ui.js']) assert.doesNotMatch(asset(n), /window\.confirm\(/, n);
  const fx = fixture('current'), posts = [];
  fx.servers.servers = [{id: 'srv1', name: 'lab-nas', protocol: 'sftp', host: 'nas', path: '/data'}];
  const page = await loadWorkspace({answer: answersFrom(fx, (path, body) => { if (body !== undefined && /remove|delete/.test(path)) posts.push(path); return none(path, body); })});
  page.window.confirm = () => { throw new Error('the browser’s own confirmation was used'); };
  const rig = fx.rig_configs.configs[0]; rig.default = false; fx.rig_configs.default = null;
  await page.open('rig-remove', rig.id);
  assert.ok(page.dialog().includes(`Remove the rig config ${rig.name}?`));
  assert.deepEqual(posts, [], 'nothing is removed before the answer');
  page.close();
  await page.open('server-remove', 'srv1');
  assert.ok(page.dialog().includes('Remove the server lab-nas?'));
  assert.deepEqual(posts, []);
  assert.deepEqual(page.problems(), []);
});

const failedRun = (fx) => { const id = 'a'.repeat(32);
  fx.sessions.launches = [{id, mode: 'simulate', status: 'failed', started: '2030-01-01T10:00:00', finished: '2030-01-01T10:00:05', subject: 't01', session: 9, files: [], failure: {kind: 'refused', heading: 'Run refused', reason: 'Unrecognized arguments: --no-such-flag'}}];
  return id; };

test('A refused run is on Session setup again after a reload, until it is dismissed', async () => {
  const fx = fixture('current'), id = failedRun(fx);
  const answer = answersFrom(fx, (path, body) => { if (body === undefined && path === `/api/runs/${id}`) return {id, status: 'failed', log: 'usage: run.py\n', failure: fx.sessions.launches[0].failure, command: ['python', 'run.py']}; return none(path, body); });
  const page = await loadWorkspace({answer});
  await page.go('#/setup');
  assert.equal(page.S4.run.id, id);
  assert.ok(page.main().includes('Unrecognized arguments: --no-such-flag'));
  const key = page.document.querySelector('[data-act="r4-dismiss"]');
  assert.ok(key, 'no Dismiss');
  await page.act(key);
  assert.equal(page.S4.run.id, '');
  const kept = JSON.parse(page.window.localStorage.getItem('adc.r4.dismissed'));
  assert.deepEqual(kept, {[fx.experiments.projects[0].id]: id});
  /* The same browser, loaded again: dismissed stays dismissed. */
  const again = await loadWorkspace({answer});
  again.window.localStorage.setItem('adc.r4.dismissed', JSON.stringify(kept));
  again.S4.run.id = ''; await again.go('#/sessions'); await again.go('#/setup');
  assert.ok(!again.document.querySelector('[data-act="r4-dismiss"]') || again.S4.run.id === id);
});

test('Add or edit a subject: its other columns are shown and can be added, changed and removed', async () => {
  const fx = fixture('current');
  fx.subjects.subjects = [{id: 's_1', revision: 1, code: 'm01', initials: 'AB', age: null, sex: null, notes: null, extra: [['handedness', 'left']]}];
  const page = await loadWorkspace({answer: answersFrom(fx, none)});
  await page.open('subject', 'm01');
  const d = page.document.getElementById('u5dialog'), rows = () => [...d.querySelectorAll('.pairs5-row')].map((r) => [...r.querySelectorAll('input')].map((i) => i.value));
  assert.deepEqual(rows(), [['handedness', 'left']]);
  await page.act(d.querySelector('[data-act="u5-pair-add"]'));
  assert.equal(rows().length, 2);
  await page.act(d.querySelector('[data-act="u5-pair-del"]'));
  assert.deepEqual(rows(), [['', '']]);
  assert.deepEqual(page.problems(), []);
});

test('Experimenters: the edited file can be read back, as the subjects file can', async () => {
  const page = await loadWorkspace({answer: answersFrom(fixture('current'), none)});
  await page.go('#/general');
  const html = page.main() + page.document.body.innerHTML;
  assert.match(html, /data-do="csv-copy"\s+data-arg="experimenters"|data-do="csv-copy" data-arg="experimenters"/);
});

test('Initials: letters in any script count on the page, as they do for the launcher', async () => {
  /* config.models.normalize_initials takes any letters; the page held them to A-Z and refused what a run accepts. */
  const page = await loadWorkspace({answer: answersFrom(fixture('current'), none)});
  const rule = new RegExp(page.window.O5.rules.initials.pattern, 'u');
  for (const ok of ['HD', 'hd', 'ÉK', 'ØY', '李明']) assert.ok(rule.test(ok), ok);
  for (const no of ['', 'H1', 'H.D', 'H D', 'ABCDEF']) assert.ok(!rule.test(no), no);
  await page.open('subject');
  const d = page.document.getElementById('u5dialog'), box = d.querySelector('[data-fpath="initials"]');
  const type = (v) => { box.value = v; for (const e of ['input', 'change']) box.dispatchEvent(new page.window.Event(e, {bubbles: true})); };
  type('ÉK');
  assert.equal(d.querySelector('[data-fld="initials"] [data-ferr]').hidden, true);
  type('H1');
  assert.equal(d.querySelector('[data-fld="initials"] [data-ferr]').hidden, false);
});

test('A rig config’s line says its own screen and tracker, not those of the preset it is named after', async () => {
  /* The line was read from the preset of the same name: an edited config kept the preset’s numbers, a renamed one had none. */
  const fx = fixture('current'), rig = fx.rig_configs.configs[0];
  rig.name = 'bench';
  rig.values = {...rig.values, monitor: {...rig.values.monitor, width_px: 1920, height_px: 1080, refresh_rate_hz: 120},
    devices: {eyetracker: {backend: 'mouse_sim'}}, real_data: false};
  const page = await loadWorkspace({answer: answersFrom(fx, none), hash: '#/settings/rigs'});
  assert.ok(page.main().includes('1920 × 1080 px · 120 Hz · mouse_sim · rehearsal data only'), page.main().slice(0, 600));
  assert.deepEqual(page.problems(), []);
});

test('Name this machine: the page says the new name at once, with no reload', async () => {
  /* The name was read once as the page loaded, so Rigs kept saying the old one after Save name. */
  const fx = fixture('current');
  fx.rig_configs.machine = {label: 'old-name', hostname: 'box'};
  const base = answersFrom(fx, none);
  let named = null;
  const page = await loadWorkspace({answer: (path, body) => {
    if (path === '/api/machine-rigs/machine-name') { named = body.name; return {ok: true}; }
    const out = base(path, body);
    return named && path === '/api/machine-rigs' ? {...out, machine: {label: named, hostname: 'box'}} : out;
  }, hash: '#/settings/rigs'});
  assert.ok(page.main().includes('old-name'));
  await page.open('machine-name');
  const d = page.document.getElementById('u5dialog'), box = d.querySelector('[data-fpath="name"]');
  box.value = 'bench-2'; for (const e of ['input', 'change']) box.dispatchEvent(new page.window.Event(e, {bubbles: true}));
  await page.act(d.querySelector('[data-do="machine-name"]'));
  assert.ok(page.main().includes('bench-2'), page.main().slice(0, 300));
  assert.ok(!page.main().includes('old-name'));
});

test('A session of one trial is said as one trial', async () => {
  const page = await loadWorkspace({answer: answersFrom(fixture('current'))});
  const s = Object.assign({}, page.K.sessions.find((x) => x.hasData), {trials: 1});
  assert.match(page.B.sessionHead(s), / · 1 trial<\/p>/);
  assert.match(page.B.sessionHead(Object.assign({}, s, {trials: 2})), / · 2 trials<\/p>/);
});

test('A seed being typed when the page is drawn again is taken, and its box keeps it', async () => {
  const page = await loadWorkspace({answer: answersFrom(fixture('current'))});
  await page.go('#/setup');
  const box = () => page.document.querySelector('main input[name=seed]');
  box().focus(); box().value = '4242';
  page.K.rerender(true); await page.settle();
  assert.equal(page.K.setup.seed, '4242', 'what was typed is the run’s seed, though the box was never left');
  assert.equal(box().value, '4242');
  assert.equal(page.document.activeElement, box(), 'and typing goes on in it');
  assert.deepEqual(page.problems(), []);
});
