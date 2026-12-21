/* A calibration target kept with Use for this run.
 *
 * The run used the kept target, but the editor opened again on the preset as saved, so the page showed one target
 * and the run used another; and a different preset chosen afterwards still ran with the first one's kept target.
 * Now the editor opens on what was kept, and the kept target belongs to the preset it was changed in. */
import test from 'node:test';
import assert from 'node:assert/strict';
import {loadWorkspace, answersFrom, fixture} from './load_workspace.mjs';

const clone = (v) => JSON.parse(JSON.stringify(v));

async function runPage() {
  const fx = fixture('current');
  const keys = Object.keys(fx.session_rig.calibration_presets.presets);
  assert.ok(keys.length >= 2, 'the fixture has two presets');
  const base = answersFrom(fx, (path, body) => {
    if (body === undefined) throw Object.assign(new Error('Not found'), {status: 404});
    if (path === '/api/calibration-settings') return {ok: true, target: body.target};
    return {ok: true};
  });
  const page = await loadWorkspace({answer: (path, body) => { const out = base(path, body); return out && typeof out === 'object' ? clone(out) : out; }});
  page.K.setSetup('preset', keys[0]);
  const open = async () => { await page.open('r4-cal', keys[0]); return page.document.getElementById('u5dialog'); };
  const size = (box) => box.querySelector('[data-fld="target.dot_size_px"] input').value;
  return {page, keys, open, size};
}

async function keep(e) {
  const d = await e.open(), box = d.querySelector('[data-fld="target.dot_size_px"] input');
  box.value = '48'; box.dispatchEvent({type: 'input', target: box}); box.dispatchEvent({type: 'change', target: box}); await e.page.settle();
  const key = [...d.querySelectorAll('.d5-foot button')].find((b) => b.textContent.trim() === 'Use for this run');
  await e.page.act(key);
}

test('the calibration editor opens again on what Use for this run kept', async () => {
  const e = await runPage();
  await keep(e);
  assert.equal(e.page.K.tempTarget.dot_size_px, 48);
  e.page.U.close(true); await e.page.settle();
  const d = await e.open(), form = e.page.window.Forms.of(d).form;
  assert.equal(form.values.target.dot_size_px, 48);
  assert.equal(form.kept.target.dot_size_px, 48, 'opened on the kept draft, which is not an unsaved edit');
  assert.notEqual(form.saved.target.dot_size_px, 48, 'marked against the preset as saved');
  assert.deepEqual(e.page.problems(), []);
});

test('a kept target is its own preset’s: another preset runs as itself', async () => {
  const e = await runPage();
  await keep(e);
  assert.equal(e.page.S4.keptTarget().dot_size_px, 48);
  e.page.K.setSetup('preset', e.keys[1]);
  assert.equal(e.page.S4.keptTarget(), null);
  e.page.K.setSetup('preset', e.keys[0]);
  assert.equal(e.page.S4.keptTarget().dot_size_px, 48);
});
