/* A dialog opened on Overview before the dashboard's first background refresh (two seconds after the page loads) is
 * still open after it: the redraw that refresh makes keeps what the address says is open. */
import test from 'node:test';
import assert from 'node:assert/strict';
import {loadWorkspace, answersFrom, fixture} from './load_workspace.mjs';

async function load(hash = '#/overview') {
  const fx = fixture('current');
  const page = await loadWorkspace({hash, answer: answersFrom(fx)});
  const d = () => page.document.getElementById('u5dialog');
  return {page, d, values: () => page.window.Forms.of(d()).form.values, refresh: async () => { await page.S4.refreshRuns(true); await page.settle(); }};
}

test('Overview: a dialog opened before the first refresh is open after it', async () => {
  const t = await load(); await t.page.open('register');
  assert.match(t.page.hash, /[?&]dlg=register/);
  await t.refresh();
  assert.ok(t.d() && t.d().open, 'the Register dialog is still open');
  assert.match(t.page.dialog(), /Register an experiment/);
  assert.match(t.page.hash, /^#\/overview\?dlg=register$/, 'and the address still names it');
  await t.refresh(); assert.ok(t.d().open, 'after the next one too');
  assert.deepEqual(t.page.problems(), []);
});

test('Overview: what was typed in the dialog is kept over the refresh, and the address still names the dialog', async () => {
  const t = await load(); await t.page.open('register');
  t.values().folder = '/lab/experiments/new-one'; t.values().python = '/opt/py/bin/python';
  const form = t.page.window.Forms.of(t.d()).form;
  await t.refresh();
  assert.ok(t.d().open);
  assert.equal(t.page.window.Forms.of(t.d()).form, form, 'the same dialog, not one opened again');
  assert.deepEqual({folder: t.values().folder, python: t.values().python}, {folder: '/lab/experiments/new-one', python: '/opt/py/bin/python'});
  assert.match(t.page.hash, /^#\/overview\?dlg=register$/);
  assert.deepEqual(t.page.problems(), []);
});

test('Overview: an address that names no dialog opens none, and other query keys are still dropped', async () => {
  const t = await load('#/overview?sort=name');
  assert.equal(t.page.window.Boot.target('#/overview?sort=name&dlg=register&menu=folder').hash, '#/overview?dlg=register&menu=folder');
  assert.equal(t.page.window.Boot.target('#/overview?sort=name').hash, '#/overview');
  assert.equal(t.page.dialog(), '');
});

/* Browse…'s chooser opened before that refresh answers after it, to a Browse… key the redraw took off the page. */
test('Overview: a folder chosen while the page was redrawn behind the chooser lands in the field', async () => {
  let answer; const fx = fixture('current');
  const page = await loadWorkspace({hash: '#/overview', answer: answersFrom(fx, (path) => {
    if (path === '/api/manage/choose-path') return new Promise((r) => { answer = r; });
    throw Object.assign(new Error('Not found'), {status: 404});
  })});
  await page.open('register');
  const d = () => page.document.getElementById('u5dialog'), fld = () => d().querySelector('[data-fld="folder"]');
  const key = fld().querySelector('[data-act="u5-browse"]');
  const going = page.window.K.acts['u5-browse'](key);
  await page.S4.refreshRuns(true); await page.settle();
  assert.ok(d().open, 'the dialog is still open');
  const now = fld().querySelector('[data-act="u5-browse"]');
  answer({available: true, path: '/lab/new-experiment'}); await going; await page.settle();
  assert.equal(fld().querySelector('input').value, '/lab/new-experiment');
  assert.equal(page.window.Forms.of(d()).form.values.folder, '/lab/new-experiment', 'the form holds it');
  assert.equal(now.disabled, false); assert.equal(now.textContent, 'Browse…');
  assert.equal(fld().querySelector('.path5-why').hidden, true);
  assert.deepEqual(page.problems(), []);
});

test('Overview: an interpreter chosen for a dialog is not put in another dialog opened in its place behind the chooser', async () => {
  let answer; const fx = fixture('current');
  const page = await loadWorkspace({hash: '#/overview', answer: answersFrom(fx, (path) => {
    if (path === '/api/manage/choose-path') return new Promise((r) => { answer = r; });
    throw Object.assign(new Error('Not found'), {status: 404});
  })});
  await page.open('register');
  const d = () => page.document.getElementById('u5dialog'), fld = () => d().querySelector('[data-fld="python"]');
  const going = page.window.K.acts['u5-browse'](fld().querySelector('[data-act="u5-browse"]'));
  await page.act(d().querySelector('.d5-foot [data-act="close"]')); await page.open('project');
  assert.match(page.dialog(), /Project settings/); const was = fld().querySelector('input').value; const held = page.window.Forms.of(d()).form.values.python;
  answer({available: true, path: '/opt/other/bin/python'}); await going; await page.settle();
  assert.equal(fld().querySelector('input').value, was);
  assert.equal(page.window.Forms.of(d()).form.values.python, held);
  assert.deepEqual(page.problems(), []);
});

/* Measure rig draws itself: its In a window tick and Subject ID are in the element, and a run that ended
 * elsewhere (a background refresh) drew the dialog again without them. */
test('Measure rig: what was chosen in the dialog is kept over a background refresh', async () => {
  const t = await load(); await t.page.open('measure');
  const host = t.d().querySelector('[data-measure]'); assert.ok(host, 'the measurements are drawn in the dialog');
  host.dataset.mark = 'chosen';
  await t.refresh();
  assert.ok(t.d().open);
  assert.equal(t.d().querySelector('[data-measure]').dataset.mark, 'chosen', 'the same dialog, not one opened again');
  assert.deepEqual(t.page.problems(), []);
});

test('Ask AI: a question being typed is kept over a background refresh', async () => {
  const t = await load();
  await t.page.open('ai');
  const q = () => t.d().querySelector('[name=ai-q]');
  q().value = 'what does this session show?';
  await t.refresh();
  assert.ok(t.d().open);
  assert.equal(q().value, 'what does this session show?');
  assert.deepEqual(t.page.problems(), []);
});

test('Ask AI: New conversation is offered once there is one, with no redraw of the page', async () => {
  const fx = fixture('current'); fx.ai = Object.assign({}, fx.ai, {available: true});
  const page = await loadWorkspace({hash: '#/overview', answer: answersFrom(fx, (path, body) => { if (path === '/api/ai/chat') return {text: 'An answer.'}; throw Object.assign(new Error('Not found'), {status: 404}); })});
  const t = {page, d: () => page.document.getElementById('u5dialog')};
  await t.page.open('ai');
  const fresh = () => t.d().querySelector('[data-act="ai-new"]');
  assert.equal(fresh().hidden, true, 'nothing to start again yet');
  t.d().querySelector('[name=ai-q]').value = 'what is this?';
  await t.page.act(t.d().querySelector('[data-act="ai-ask"]'));
  assert.equal(fresh().hidden, false);
  assert.deepEqual(t.page.problems(), []);
});

test('Import from a file: a file chosen and not read yet is still chosen after a background refresh', async () => {
  const t = await load('#/general');
  await t.page.open('import-csv', 'subjects');
  const box = t.d().querySelector('input[type=file]');
  assert.ok(box, 'the dialog asks for a file');
  Object.defineProperty(box, 'files', {value: [{name: 'subjects.csv'}]});
  t.page.K.rerender(true); await t.page.settle();
  assert.ok(t.d().open);
  assert.equal(t.d().querySelector('input[type=file]'), box, 'the same box, with its file');
  assert.deepEqual(t.page.problems(), []);
});

test('Register: the field someone stands in is still the one they stand in after a background refresh', async () => {
  const t = await load(); await t.page.open('register');
  const box = () => t.d().querySelector('.d5-body input[name=python]') || [...t.d().querySelectorAll('.d5-body input[name]')].at(-1);
  const name = box().name; box().focus();
  t.page.K.rerender(true); await t.page.settle();
  assert.ok(t.d().open);
  assert.equal(t.page.document.activeElement.name, name, 'what is typed next goes where they were, not into the first box');
  assert.deepEqual(t.page.problems(), []);
});

test('Ask AI: a question being typed is kept while a library transfer is followed', async () => {
  const t = await load();
  await t.page.open('ai');
  const q = () => t.d().querySelector('[name=ai-q]');
  q().value = 'what does this session show?';
  t.page.window.FX.library.uploads = [{status: 'running'}];
  const timers = [], st = t.page.window.setTimeout; t.page.window.setTimeout = (fn) => { timers.push(fn); return timers.length; };
  try { t.page.K.followUpload(); assert.equal(timers.length, 1); await timers.shift()(); } finally { t.page.window.setTimeout = st; }
  await t.page.settle();
  assert.ok(t.d().open);
  assert.equal(q().value, 'what does this session show?');
  assert.deepEqual(t.page.problems(), []);
});
