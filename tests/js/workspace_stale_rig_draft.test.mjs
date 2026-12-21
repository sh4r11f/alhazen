/* A rig draft kept for the run (Use for this run) and Update config: when the config changed since the draft (a
 * platform edit that synced meanwhile, another tab), the save is refused with "This config changed since your draft"
 * and two keys: Reload drops the draft and opens the config as it is now; Keep my draft saves the draft over it.
 * The synced edit is never taken back without a word. */
import test from 'node:test';
import assert from 'node:assert/strict';
import {loadWorkspace, answersFrom, fixture} from './load_workspace.mjs';

const text = (html) => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');
const NEW_SHA = 'f'.repeat(64);

async function drafted() {
  const fx = fixture('current'), rig = fx.rig_configs.configs[0], posts = [];
  const page = await loadWorkspace({hash: '#/setup', answer: (path, body) => structuredClone(answersFrom(fx, (p, b) => {
    if (b === undefined) throw Object.assign(new Error('Not found'), {status: 404});
    posts.push({path: p, body: b});
    return {ok: true, status: 'ok', default: rig.id, configs: fx.rig_configs.configs};
  })(path, body))});
  const d = () => page.document.getElementById('u5dialog');
  const foot = (label) => [...d().querySelectorAll('.d5-foot button')].find((b) => b.textContent.trim() === label);
  const form = () => page.window.Forms.of(d()).form;
  const saves = () => posts.filter((x) => x.path === '/api/machine-rigs/save');
  /* A draft for the run: the viewing distance changed, Use for this run. */
  await page.open('rig-settings', rig.name);
  form().values.monitor.distance_cm = 77;
  await page.act(d().querySelector('[data-do="cfg-use"]'));
  assert.equal(page.K.tempRig.values.monitor.distance_cm, 77);
  assert.equal(page.K.tempRig.sha256, rig.sha256, 'the draft knows which version of the config it is a draft of');
  /* Meanwhile a platform edit synced: another width, another version; the page reads the configs again. */
  const sync = async () => { rig.values.monitor.width_cm = 61.5; rig.sha256 = NEW_SHA; await page.Boot.load(['rig_configs']); page.K.build(); page.K.rerender(true); await page.settle(); };
  return {page, fx, rig, d, foot, form, saves, sync};
}

test('Update config with a draft of a config that changed since is refused, with Reload and Keep my draft', async () => {
  const t = await drafted(); await t.sync();
  await t.page.open('rig-settings', t.rig.name);
  assert.equal(t.form().values.monitor.distance_cm, 77, 'the editor opens on the draft');
  await t.page.act(t.foot('Update config'));
  assert.equal(t.saves().length, 0, 'nothing was saved');
  assert.ok(t.d().open);
  const alert = t.d().querySelector('.d5-body > .derr');
  assert.match(alert.className, /\bbad\b/);
  assert.equal(alert.querySelector('.wrapany').textContent, 'This config changed since your draft');
  assert.deepEqual([...alert.querySelectorAll('button')].map((b) => b.textContent), ['Reload', 'Keep my draft']);
  assert.equal(t.page.K.tempRig.values.monitor.distance_cm, 77, 'the draft is still kept');
  assert.deepEqual(t.page.problems(), []);
});

test('Reload drops the draft and opens the config as it is now, with the synced edit', async () => {
  const t = await drafted(); await t.sync();
  await t.page.open('rig-settings', t.rig.name);
  await t.page.act(t.foot('Update config'));
  await t.page.act(t.d().querySelector('[data-do="rig-draft-reload"]'));
  assert.equal(t.page.K.tempRig, null);
  assert.ok(t.d().open, 'the editor is open again');
  assert.equal(t.d().querySelector('.d5-body > .derr'), null);
  assert.equal(t.form().values.monitor.width_cm, 61.5, 'the synced edit');
  assert.equal(t.form().values.monitor.distance_cm, t.rig.values.monitor.distance_cm, 'not the draft');
  assert.equal(t.saves().length, 0);
  /* Update config now saves against the new version, and nothing of the old draft. */
  t.form().values.monitor.distance_cm = 80;
  await t.page.act(t.foot('Update config'));
  const [save] = t.saves();
  assert.equal(save.body.sha256, NEW_SHA);
  assert.deepEqual([save.body.values.monitor.width_cm, save.body.values.monitor.distance_cm], [61.5, 80]);
  assert.deepEqual(t.page.problems(), []);
});

test('Keep my draft saves the draft over the changed config, said so by the one who pressed it', async () => {
  const t = await drafted(); await t.sync();
  await t.page.open('rig-settings', t.rig.name);
  const draft = structuredClone(t.form().values);
  await t.page.act(t.foot('Update config'));
  await t.page.act([...t.d().querySelectorAll('.derr button')].find((b) => b.textContent === 'Keep my draft'));
  const [save] = t.saves();
  assert.equal(t.saves().length, 1);
  assert.equal(save.body.sha256, NEW_SHA, 'over the version that is there now');
  assert.deepEqual(save.body.values.monitor, draft.monitor);
  assert.ok(!t.d() || !t.d().open, 'saved: the editor closes');
  assert.deepEqual(t.page.problems(), []);
});

test('a draft of the config as it still is saves as before, and so does the Rigs page, which never opens on a draft', async () => {
  const t = await drafted();
  await t.page.open('rig-settings', t.rig.name);
  await t.page.act(t.foot('Update config'));
  assert.equal(t.saves().length, 1);
  assert.equal(t.saves()[0].body.values.monitor.distance_cm, 77);
  const u = await drafted(); await u.sync();
  await u.page.go('#/settings/rigs'); await u.page.open('rig-settings', u.rig.name);
  assert.equal(u.form().values.monitor.width_cm, 61.5, 'the config itself');
  u.form().values.monitor.distance_cm = 81;
  await u.page.act(u.foot('Update config'));
  assert.equal(u.saves().length, 1);
  assert.deepEqual([u.saves()[0].body.values.monitor.width_cm, u.saves()[0].body.sha256], [61.5, NEW_SHA]);
});

test('Use for this run pressed again on a stale draft keeps the draft stale: Update config is still refused', async () => {
  const t = await drafted(); await t.sync();
  await t.page.open('rig-settings', t.rig.name);
  t.form().values.monitor.distance_cm = 78;
  await t.page.act(t.d().querySelector('[data-do="cfg-use"]'));
  assert.equal(t.page.K.tempRig.values.monitor.distance_cm, 78);
  assert.notEqual(t.page.K.tempRig.sha256, NEW_SHA, 'still a draft of the version it was begun on');
  await t.page.open('rig-settings', t.rig.name);
  await t.page.act(t.foot('Update config'));
  assert.equal(t.saves().length, 0, 'nothing was saved');
  assert.equal(t.d().querySelector('.d5-body > .derr .wrapany').textContent, 'This config changed since your draft');
});
