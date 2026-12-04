/* A TRACKPixx3 rig in the dashboard: the rig editor's fields for the
 * calibration's fit-error limit, the reflection gate and the search limits,
 * the iris size's guidance, the notice for a rig that names no species, and
 * the Run page's species choice reaching the session's rig.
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
const VPIXX = {backend: 'viewpixx', calibration_type: 'HV13', eye: 'right'};

test('the three new fields are offered on a TRACKPixx3 only, unset by default', async () => {
  const loaded = await page();
  for (const [key, type, def] of [['calibration_max_fit_error_deg', 'number', null], ['calibration_requires_reflection', 'bool', false], ['clear_search_limits', 'bool', false]]) {
    const field = rigField(loaded, key);
    assert.ok(field, 'no devices.eyetracker.' + key + ' field in the rig editor');
    assert.equal(field.type, type);
    assert.equal(field.def, def);
    assert.equal(field.when(tracker('viewpixx')), true);
    for (const other of ['eyelink', 'mouse_sim', 'scripted']) assert.equal(field.when(tracker(other)), false);
  }
});

test('the fit-error limit is described with VPixx’s guideline', async () => {
  const field = rigField(await page(), 'calibration_max_fit_error_deg');
  assert.equal(field.nullable, true);
  assert.equal(field.none, 'No limit');
  assert.match(field.hint, /under 1° good, under 0\.5° great, under 0\.2° excellent/);
});

test('the reflection gate says why it is off by default', async () => {
  assert.match(rigField(await page(), 'calibration_requires_reflection').hint, /not yet verified on hardware/);
});

test('the iris size says what the circle is fitted to', async () => {
  assert.match(rigField(await page(), 'iris_size_px').hint, /Fit the circle to the outer edge of the iris, not the pupil\./);
});

test('a TRACKPixx3 rig with no species gets a notice that names the value when the task says who', async () => {
  const B = (await page()).window.B;
  assert.match(B.speciesUnset(VPIXX, '', undefined), /keeps whatever species mode it holds, and that cannot be read back/);
  assert.match(B.speciesUnset(VPIXX, '', undefined), /human, or nhp for a monkey/);
  assert.match(B.speciesUnset(VPIXX, '', 'human'), /set TRACKPixx3 species to human\./);
  assert.match(B.speciesUnset(VPIXX, '', 'monkey'), /set TRACKPixx3 species to nhp\./);
});

test('a rig that names it, a choice for this run, and any other tracker get none', async () => {
  const B = (await page()).window.B;
  assert.equal(B.speciesUnset({...VPIXX, species: 'human'}, '', undefined), '');
  assert.equal(B.speciesUnset(VPIXX, 'nhp', undefined), '');
  assert.equal(B.speciesUnset({backend: 'eyelink', calibration_type: 'HV9'}, '', undefined), '');
  assert.equal(B.speciesUnset(undefined, '', undefined), '');
});

test('the notice is drawn where the rig’s eye tracker is summarised, and blocks nothing', async () => {
  const loaded = await page();
  const {K, S4, document} = loaded.window;
  const lamps = document.querySelector('[data-r4-lamps]');
  const note = lamps.parentNode.querySelector('[data-eye-species-note]');
  assert.ok(note, 'no species notice slot under the rig’s lamps');
  const rig = K.rig, species = K.setup.species;
  try {
    const before = S4.blocker('run');
    K.rig = (name) => ({...rig(name), values: {devices: {eyetracker: VPIXX}}});
    K.setup.species = '';
    K.onRefresh.forEach((fn) => fn());
    assert.equal(note.hidden, false);
    assert.match(note.textContent, /Species is not set/);
    assert.equal(S4.blocker('run'), before);
    K.setup.species = 'human';
    K.onRefresh.forEach((fn) => fn());
    assert.equal(note.hidden, true);
    K.setup.species = '';
    K.rig = (name) => ({...rig(name), values: {devices: {eyetracker: {...VPIXX, species: 'nhp'}}}});
    K.onRefresh.forEach((fn) => fn());
    assert.equal(note.hidden, true);
  } finally { K.rig = rig; K.setup.species = species; }
});

test('the Run page’s species choice goes into the rig the session is launched with', async () => {
  const loaded = await page();
  const {K, S4} = loaded.window;
  const rig = K.rig, species = K.setup.species;
  const saved = {monitor: {width_px: 1920}, devices: {eyetracker: VPIXX}};
  try {
    K.rig = (name) => ({...rig(name), id: 'rig-lab', values: saved});
    K.setup.species = 'human';
    const draft = S4.draft('run');
    assert.equal(draft.rig_config, 'rig-lab');
    assert.equal(draft.rig_values.devices.eyetracker.species, 'human');
    assert.equal(draft.rig_values.monitor.width_px, 1920);
    // The saved rig is not written to.
    assert.equal(saved.devices.eyetracker.species, undefined);
    // "Not set" sends the rig as it is saved, and so does a choice it already holds.
    K.setup.species = '';
    assert.equal(S4.draft('run').rig_values, undefined);
    K.rig = (name) => ({...rig(name), id: 'rig-lab', values: {devices: {eyetracker: {...VPIXX, species: 'nhp'}}}});
    K.setup.species = 'nhp';
    assert.equal(S4.draft('run').rig_values, undefined);
    // Never onto another tracker.
    K.rig = (name) => ({...rig(name), id: 'rig-lab', values: {devices: {eyetracker: {backend: 'eyelink', calibration_type: 'HV9'}}}});
    K.setup.species = 'human';
    assert.equal(S4.draft('run').rig_values, undefined);
  } finally { K.rig = rig; K.setup.species = species; }
});
