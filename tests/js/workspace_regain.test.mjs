/* The lists another tab can change (rig configs, servers, experiments, subjects, sessions) are read again when the
 * tab regains focus or becomes visible; what is typed and not saved in a dialog is kept, and the lists are read once
 * it is saved or discarded. */
import test from 'node:test';
import assert from 'node:assert/strict';
import {loadWorkspace, answersFrom, fixture} from './load_workspace.mjs';

async function load(hash = '#/settings/rigs') {
  const fx = fixture('current');
  const page = await loadWorkspace({hash, answer: (path, body) => structuredClone(answersFrom(fx)(path, body))});
  const d = () => page.document.getElementById('u5dialog');
  const reads = (path) => page.asked.filter((p) => p === path).length;
  /* Another tab adds a rig config. */
  const elsewhere = (name = 'added-elsewhere') => { fx.rig_configs.configs.push(Object.assign(structuredClone(fx.rig_configs.configs[0]), {name, is_default: false})); return name; };
  const focus = async () => { page.window.dispatchEvent({type: 'focus'}); await page.settle(); };
  const visible = async (hidden = false) => { page.document.hidden = hidden; for (const f of page.document.listeners.visibilitychange || []) f({type: 'visibilitychange'}); await page.settle(); };
  return {page, fx, d, reads, elsewhere, focus, visible};
}

test('a rig config added in another tab is listed when this tab regains focus', async () => {
  const t = await load(), name = t.elsewhere();
  assert.ok(!t.page.main().includes(name));
  const before = t.reads('/api/machine-rigs');
  await t.focus();
  assert.equal(t.reads('/api/machine-rigs'), before + 1);
  assert.ok(t.page.main().includes(name), 'the list shows it without a reload');
  for (const path of ['/api/state', '/api/upload/servers']) assert.ok(t.reads(path) >= 2, path);
  assert.deepEqual(t.page.problems(), []);
});

test('and when the tab becomes visible; a tab going hidden reads nothing', async () => {
  const t = await load(), name = t.elsewhere(), before = t.reads('/api/machine-rigs');
  await t.visible(true);
  assert.equal(t.reads('/api/machine-rigs'), before, 'hidden: not read');
  assert.ok(!t.page.main().includes(name));
  await t.visible(false);
  assert.equal(t.reads('/api/machine-rigs'), before + 1);
  assert.ok(t.page.main().includes(name));
  assert.deepEqual(t.page.problems(), []);
});

test('nothing changed elsewhere: read again, and the page is not drawn again', async () => {
  const t = await load();
  const node = t.page.document.getElementById('main').firstChild, html = t.page.main();
  await t.focus();
  assert.equal(t.page.main(), html);
  assert.equal(t.page.document.getElementById('main').firstChild, node, 'the same nodes');
});

test('a dialog with something typed keeps it; the lists are read once it is discarded', async () => {
  const t = await load('#/overview'); await t.page.open('register');
  const form = t.page.window.Forms.of(t.d()).form;
  form.values.folder = '/lab/experiments/new-one';
  const name = t.elsewhere(), before = t.reads('/api/machine-rigs');
  await t.focus(); await t.visible(false);
  assert.ok(t.d().open);
  assert.equal(t.page.window.Forms.of(t.d()).form, form, 'the same dialog, not one opened again');
  assert.equal(form.values.folder, '/lab/experiments/new-one');
  assert.equal(t.reads('/api/machine-rigs'), before, 'not read under what is being typed');
  form.values.folder = ''; t.page.close(); await t.page.settle();
  assert.equal(t.reads('/api/machine-rigs'), before + 1, 'read once, however often the tab was come back to');
  await t.page.go('#/settings/rigs');
  assert.ok(t.page.main().includes(name));
  assert.deepEqual(t.page.problems(), []);
});

test('the rig config chosen for the launch, renamed in another tab, is still the one that launches', async () => {
  const t = await load('#/setup'), other = structuredClone(t.fx.rig_configs.configs[0]);
  Object.assign(other, {id: 'rig-other', name: 'second-rig', is_default: false, default: false});
  t.fx.rig_configs.configs.push(other); await t.focus();
  t.page.K.setup.rig = 'second-rig'; t.page.K.store.set('setup.' + t.page.window.Boot.project, t.page.K.setup);
  assert.equal(t.page.window.S4.draft().rig_config, 'rig-other');
  other.name = 'renamed-elsewhere'; await t.focus();
  assert.equal(t.page.K.setup.rig, 'renamed-elsewhere');
  assert.equal(t.page.window.S4.draft().rig_config, 'rig-other', 'not the default config');
  assert.deepEqual(t.page.problems(), []);
});
