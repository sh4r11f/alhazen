/* A TRACKPixx3's left and right are the sides of its camera image. The rig
 * editor offers eyetracker.camera_left_is (TRACKPixx3 only, three states), the
 * Eye field says whose eye it names, and where a rig's eye tracker is
 * summarised a rig that does not say is given a notice that blocks nothing.
 */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { answersFrom, fixture, loadWorkspace } from './load_workspace.mjs';

async function page() {
  const loaded = await loadWorkspace({answer: answersFrom(fixture('current'))});
  assert.deepEqual(loaded.problems(), []);
  return loaded;
}
const rigField = (loaded, key) => loaded.window.O5.rig().flatMap((s) => s.fields).find((d) => d.path === 'devices.eyetracker.' + key);
const tracker = (backend) => ({devices: {eyetracker: {backend}}});

test('the rig editor offers the field on a TRACKPixx3 only', async () => {
  const field = rigField(await page(), 'camera_left_is');
  assert.ok(field, 'no devices.eyetracker.camera_left_is field in the rig editor');
  assert.equal(field.when(tracker('viewpixx')), true);
  for (const other of ['eyelink', 'mouse_sim', 'scripted']) assert.equal(field.when(tracker(other)), false);
});

test('it has three states: the subject’s right eye, the subject’s left eye, not tested', async () => {
  const field = rigField(await page(), 'camera_left_is');
  assert.equal(field.type, 'enum');
  assert.equal(field.nullable, true);
  assert.equal(field.def, null);
  assert.equal(field.none, 'Not tested');
  assert.deepEqual(JSON.parse(JSON.stringify(field.options.map((o) => [o[0], o[1]]))), [
    ['subject_right', 'The subject’s right eye'],
    ['subject_left', 'The subject’s left eye'],
  ]);
  // Each state says what it means, and the field says how to find out.
  assert.match(field.noneDesc, /sides of the camera image/);
  assert.match(field.options[0][2], /faces the subject/);
  assert.match(field.options[1][2], /mirror image/);
  assert.match(field.hint, /trackpixx_eye_order\.py --guided/);
  assert.match(field.src, /^config\/models\.py:\d+/);
});

test('the Eye field says whose eye it names in each state', async () => {
  const eye = rigField(await page(), 'eye');
  assert.match(eye.hint, /subject’s eye once “Left of the camera image” is set/);
  assert.match(eye.hint, /not tested, the side of the camera image/);
});

test('a TRACKPixx3 rig that does not say gets a notice, and its eye is called the camera’s', async () => {
  const B = (await page()).window.B;
  const unset = {backend: 'viewpixx', calibration_type: 'HV13', eye: 'right'};
  assert.match(B.eyesUnknown(unset), /sides of the camera image/);
  assert.match(B.eyesUnknown(unset), /not tested: run the cover test and set “Left of the camera image”/);
  assert.equal(B.eyeLine(unset), 'TRACKPixx3 (viewpixx) · HV13 · camera’s right eye');
  assert.equal(B.eyeLine({...unset, eye: 'average'}), 'TRACKPixx3 (viewpixx) · HV13 · average eye');
});

test('a rig that says, and any other tracker, gets no notice', async () => {
  const B = (await page()).window.B;
  const set = {backend: 'viewpixx', calibration_type: 'HV13', eye: 'right', camera_left_is: 'subject_right'};
  assert.equal(B.eyesUnknown(set), '');
  assert.equal(B.eyeLine(set), 'TRACKPixx3 (viewpixx) · HV13 · right eye');
  assert.equal(B.eyesUnknown({backend: 'eyelink', calibration_type: 'HV9'}), '');
  assert.equal(B.eyesUnknown(undefined), '');
});

test('the notice is drawn beside the eye tracker’s line and hides when there is nothing to say', async () => {
  const loaded = await page();
  const {B, K, document} = loaded.window;
  const host = document.createElement('div');
  host.innerHTML = B.fEye();
  document.body.appendChild(host);
  const note = host.querySelector('[data-eye-naming]');
  assert.ok(note, 'no notice slot beside the eye tracker line');
  const rig = K.rig;
  try {
    K.rig = () => ({values: {devices: {eyetracker: {backend: 'viewpixx', calibration_type: 'HV13', eye: 'left'}}}});
    K.onRefresh.forEach((fn) => fn());
    assert.equal(note.hidden, false);
    assert.match(note.textContent, /sides of the camera image/);
    K.rig = () => ({values: {devices: {eyetracker: {backend: 'viewpixx', calibration_type: 'HV13', eye: 'left', camera_left_is: 'subject_left'}}}});
    K.onRefresh.forEach((fn) => fn());
    assert.equal(note.hidden, true);
    assert.equal(note.textContent, '');
  } finally { K.rig = rig; }
});

test('the Session setup page carries the notice under the rig’s lamps', async () => {
  const loaded = await page();
  const {K, document} = loaded.window;
  const lamps = document.querySelector('[data-r4-lamps]');
  assert.ok(lamps, 'the Session setup page did not draw the rig’s lamps');
  const note = lamps.parentNode.querySelector('[data-eye-naming]');
  assert.ok(note, 'no notice slot under the rig’s lamps');
  const rig = K.rig;
  try {
    K.rig = (name) => ({...rig(name), values: {devices: {eyetracker: {backend: 'viewpixx', calibration_type: 'HV9', eye: 'right'}}}});
    K.onRefresh.forEach((fn) => fn());
    assert.equal(note.hidden, false);
    assert.match(note.textContent, /not tested: run the cover test and set “Left of the camera image”/);
    K.rig = (name) => ({...rig(name), values: {devices: {eyetracker: {backend: 'viewpixx', calibration_type: 'HV9', eye: 'right', camera_left_is: 'subject_right'}}}});
    K.onRefresh.forEach((fn) => fn());
    assert.equal(note.hidden, true);
    K.rig = (name) => ({...rig(name), values: {devices: {eyetracker: {backend: 'eyelink', calibration_type: 'HV9'}}}});
    K.onRefresh.forEach((fn) => fn());
    assert.equal(note.hidden, true);
  } finally { K.rig = rig; }
});

test('the notice follows the values “Use for this run” would launch with', async () => {
  const loaded = await page();
  const {K, document} = loaded.window;
  const note = document.querySelector('[data-r4-lamps]').parentNode.querySelector('[data-eye-naming]');
  const rig = K.rig, temp = K.tempRig;
  const saved = (extra) => (name) => ({...rig(name), values: {devices: {eyetracker: {backend: 'viewpixx', calibration_type: 'HV9', eye: 'right', ...extra}}}});
  const override = (extra) => ({name: rig(K.setup.rig).name, values: {devices: {eyetracker: {backend: 'viewpixx', calibration_type: 'HV9', eye: 'right', ...extra}}}});
  try {
    K.rig = saved({});
    K.tempRig = override({camera_left_is: 'subject_right'});
    K.onRefresh.forEach((fn) => fn());
    assert.equal(note.hidden, true);
    K.rig = saved({camera_left_is: 'subject_right'});
    K.tempRig = override({});
    K.onRefresh.forEach((fn) => fn());
    assert.equal(note.hidden, false);
    K.tempRig = {...override({}), name: 'another rig'};
    K.onRefresh.forEach((fn) => fn());
    assert.equal(note.hidden, true);
  } finally { K.rig = rig; K.tempRig = temp; }
});
