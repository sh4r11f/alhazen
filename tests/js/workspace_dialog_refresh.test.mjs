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
