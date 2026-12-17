/* The rig editor's calibration-target Motion: a motion's own options are
 * refused by the config beside another motion. Changing Motion in the
 * fields takes the other motions' options out of what will be saved, keeps
 * them with the draft and says so; choosing their motion again puts them
 * back. Text typed in the editor is sent as written. */
import test from 'node:test';
import assert from 'node:assert/strict';
import {loadWorkspace, answersFrom, fixture} from './load_workspace.mjs';

const RING = {start_scale: 3, rate_hz: 2};
const REFUSAL = 'devices.eyetracker.calibration_target: ring_shrink is set but motion is still';

async function editor(target, view) {
  // The dashboard fixture predates the ring motions: its schema is given them.
  const fx = JSON.parse(JSON.stringify(fixture('current')).replaceAll('"enum":["still","pulse"]', '"enum":["still","pulse","ring_shrink","ring_knock"]'));
  const rig = fx.rig_configs.configs[0], posts = [];
  rig.values.devices.eyetracker = {backend: 'mouse_sim', calibration_target: target};
  const page = await loadWorkspace({answer: answersFrom(fx, (path, body) => {
    if (path !== '/api/machine-rigs/save') throw Object.assign(new Error('Not found'), {status: 404});
    posts.push(JSON.parse(JSON.stringify(body)));
    // The server's own check (tests/unit/test_machine_rig.py): options of a motion not chosen are refused.
    const t = body.values.devices.eyetracker.calibration_target || {};
    for (const k of ['pulse', 'ring_shrink', 'ring_knock']) if (k in t && t.motion !== k) throw Object.assign(new Error(REFUSAL), {status: 400});
    return {ok: true};
  })});
  await page.open('rig-settings', rig.name, view); await page.settle();
  const dialog = page.document.getElementById('u5dialog');
  const field = (key) => dialog.querySelector(`[data-fld="devices.eyetracker.calibration_target.${key}"]`);
  const update = [...dialog.querySelectorAll('.d5-foot button')].find((b) => b.textContent.trim() === 'Update config');
  const draft = () => JSON.parse(JSON.stringify(page.U.formOf(update).form.values.devices.eyetracker.calibration_target));
  const choose = (motion) => { const box = field('motion'); for (const r of box.querySelectorAll('input[type=radio]')) r.checked = r.value === motion;
    const on = [...box.querySelectorAll('input[type=radio]')].find((r) => r.checked); assert.ok(on, `Motion offers ${motion}`); for (const type of ['input', 'change']) on.dispatchEvent({type, target: on}); };
  const note = () => field('motion').querySelector('[data-fnote]');
  return {page, dialog, field, update, draft, choose, note, posts};
}

test('switching Motion away and back in the fields keeps the customized ring in the draft', async () => {
  const e = await editor({motion: 'ring_shrink', ring_shrink: RING});
  assert.equal(e.note().hidden, true);
  assert.equal(e.field('ring_shrink.start_scale').hidden, false);

  e.choose('pulse');
  assert.deepEqual(e.draft(), {motion: 'pulse'}, 'what would be saved has no ring');
  assert.equal(e.field('ring_shrink.start_scale').hidden, true);
  assert.equal(e.note().hidden, false);
  assert.match(e.note().textContent, /Not saved with Motion set to Pulsating/);
  assert.match(e.note().textContent, /Shrinking ring \(ring_shrink: start_scale, rate_hz\)/);
  assert.match(e.note().textContent, /Choose that motion again before saving to keep them/);

  e.choose('ring_knock');
  assert.deepEqual(e.draft(), {motion: 'ring_knock'});
  assert.equal(e.note().hidden, false, 'still set aside');

  e.choose('ring_shrink');
  assert.deepEqual(e.draft(), {motion: 'ring_shrink', ring_shrink: RING}, 'back as it was customized');
  assert.equal(e.note().hidden, true);
  assert.equal(e.field('ring_shrink.start_scale').querySelector('input').value, '3');
  assert.equal(e.posts.length, 0, 'nothing was saved on the way');
});

test('a Motion changed in the fields is saved without the options of the motion left', async () => {
  const e = await editor({appearance: 'standard', dot_size_px: 30, motion: 'ring_shrink', ring_shrink: RING});
  e.choose('still');
  assert.equal(e.note().hidden, false, 'the notice is up before the save');
  assert.match(e.note().textContent, /Not saved with Motion set to Still: the custom options of Shrinking ring/);
  await e.page.act(e.update);
  assert.deepEqual(e.page.problems(), []);
  assert.equal(e.posts.length, 1, 'the save went through');
  // Only the ring went: everything else of the target is as it was.
  assert.deepEqual(e.posts[0].values.devices.eyetracker.calibration_target, {appearance: 'standard', dot_size_px: 30, motion: 'still'});
});

test('a pulse customized and left is set aside the same way', async () => {
  const e = await editor({motion: 'pulse', pulse: {rate_hz: 1.5}});
  e.choose('ring_knock');
  assert.deepEqual(e.draft(), {motion: 'ring_knock'});
  assert.match(e.note().textContent, /Pulsating \(pulse: rate_hz\)/);
  e.choose('pulse');
  assert.deepEqual(e.draft(), {motion: 'pulse', pulse: {rate_hz: 1.5}});
});

test('a ring typed in Text beside another motion is sent as written and refused, not stripped', async () => {
  const e = await editor({motion: 'ring_shrink', ring_shrink: RING}, 'text');
  const box = e.dialog.querySelector('#u5-text'); assert.ok(box, 'the text view is open');
  assert.match(box.value, /motion: ring_shrink/);
  box.value = box.value.replace('motion: ring_shrink', 'motion: still');
  box.dispatchEvent({type: 'input', target: box, bubbles: true}); await e.page.settle();
  assert.deepEqual(e.draft(), {motion: 'still', ring_shrink: RING}, 'the draft is the text');
  assert.equal(e.note().hidden, true, 'nothing was set aside');
  await e.page.act(e.update);
  assert.equal(e.posts.length, 1);
  assert.deepEqual(e.posts[0].values.devices.eyetracker.calibration_target, {motion: 'still', ring_shrink: RING});
  assert.ok(e.page.dialog(), 'the dialog stays open');
  assert.match(e.dialog.textContent, /ring_shrink is set but motion is still/);
});

test('options set aside in the fields survive an edit in Text and come back with their motion', async () => {
  const e = await editor({motion: 'ring_shrink', ring_shrink: RING});
  e.choose('pulse');
  const form = () => e.page.U.formOf(e.update).form;
  // Something else is edited as text: the form's values are replaced by what the text reads as.
  const box = e.dialog.querySelector('#u5-text'); box.value = form().text();
  assert.match(box.value, /motion: pulse/); assert.doesNotMatch(box.value, /ring_shrink/);
  box.value = box.value.replace('backend: mouse_sim', 'backend: mouse_sim\n    sample_rate_hz: 500');
  box.dispatchEvent({type: 'input', target: box, bubbles: true}); await e.page.settle();
  assert.equal(form().values.devices.eyetracker.sample_rate_hz, 500, 'the text was taken');
  assert.deepEqual(e.draft(), {motion: 'pulse'});
  assert.equal(e.note().hidden, false, 'the notice still stands');
  e.choose('ring_shrink');
  assert.deepEqual(e.draft(), {motion: 'ring_shrink', ring_shrink: RING}, 'back as customized, not as defaults');
  assert.equal(e.note().hidden, true);
});

test('Reset all discards what was set aside: the motion chosen again comes back with its defaults', async () => {
  const e = await editor({motion: 'pulse'});
  e.choose('ring_shrink');
  e.page.U.formOf(e.update).form.values.devices.eyetracker.calibration_target.ring_shrink = RING;
  e.choose('pulse');
  assert.equal(e.note().hidden, false);
  await e.page.act(e.dialog.querySelector('[data-act="u5-resetall"]'));
  await e.page.settle();
  assert.deepEqual(e.draft(), {motion: 'pulse'});
  assert.equal(e.note().hidden, true);
  e.choose('ring_shrink');
  assert.deepEqual(e.draft(), {motion: 'ring_shrink'});
});
