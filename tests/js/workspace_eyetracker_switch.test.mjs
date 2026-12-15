import {readFileSync} from 'node:fs';
import test from 'node:test';
import assert from 'node:assert/strict';
import {loadWorkspace, answersFrom, fixture} from './load_workspace.mjs';

const configs = JSON.parse(readFileSync(new URL('fixtures/eyetracker_switch.json', import.meta.url), 'utf8'));
const rigBOnly = ['calibration_requires_reflection', 'camera_image', 'camera_left_is', 'clear_search_limits', 'led_intensity', 'species'];

async function trackerEditor(start) {
  const fx = fixture('current'), rig = fx.rig_configs.configs[0], posts = [];
  rig.values.devices.eyetracker = start;
  // The dashboard fixture predates some of Rig B's fields and the calibration metadata.
  const ignored = fx.rig_schema['x-backend-ignores']['devices.eyetracker'];
  ignored.eyelink = [...new Set([...ignored.eyelink, ...rigBOnly])].sort();
  fx.rig_schema['x-eyetracker-calibration-types'] = {
    eyelink: ['H3', 'HV3', 'HV5', 'HV9', 'HV13'],
    viewpixx: ['HV5', 'HV9', 'HV13'],
  };
  const page = await loadWorkspace({answer: answersFrom(fx, (path, body) => {
    if (path !== '/api/machine-rigs/save') throw Object.assign(new Error('Not found'), {status: 404});
    posts.push(body);
    return {ok: true};
  })});
  await page.open('rig-settings', rig.name);
  const dialog = page.document.getElementById('u5dialog');
  const field = (key) => dialog.querySelector(`[data-fld="devices.eyetracker.${key}"]`);
  const update = [...dialog.querySelectorAll('.d5-foot button')].find((b) => b.textContent.trim() === 'Update config');
  const draft = () => JSON.parse(JSON.stringify(page.U.formOf(update).form.values.devices.eyetracker));
  const edit = (target, type = 'change') => target.dispatchEvent({type, target});
  const monocular = (on) => { const toggle = field('monocular').querySelector('input'); toggle.checked = on; edit(toggle); };
  const save = async () => {
    await page.act(update);
    assert.deepEqual(page.problems(), []);
    assert.equal(posts.length, 1);
    return posts[0].values.devices.eyetracker;
  };
  return {page, field, update, draft, edit, monocular, save, posts};
}

async function switchTracker(start, backend) {
  const editor = await trackerEditor(start);
  const box = editor.field('backend');
  const select = box.querySelector('select'), note = box.querySelector('[data-fnote]');
  if (start.backend === 'viewpixx') assert.equal(editor.field('eye').hidden, false);
  assert.equal(note.hidden, true);
  select.value = backend;
  for (const type of ['input', 'change']) editor.edit(select, type);
  assert.equal(note.hidden, false);
  const eyeHidden = editor.field('eye').hidden;
  const grid = editor.field('calibration_type').querySelector('select').value;
  return {draft: editor.draft(), saved: await editor.save(), text: note.textContent, grid, eyeHidden};
}

for (const monocular of [undefined, true]) {
  test(`the Rig B TRACKPixx3 can switch to EyeLink (monocular: ${monocular ?? 'not set'})`, async () => {
    const eye = monocular ? {monocular, eye: 'right'} : {};
    const {draft, saved, text, grid, eyeHidden} = await switchTracker({...configs.viewpixx, ...eye}, 'eyelink');
    assert.deepEqual(draft, {...configs.eyelink, ...eye});
    assert.deepEqual(saved, draft);
    assert.equal(grid, 'HV13');
    assert.equal(eyeHidden, !monocular);
    assert.equal(text, `Removed for this eye tracker: ${[...rigBOnly, ...(!monocular ? ['eye'] : [])].join(', ')}.`);
  });
}

test('switching EyeLink to TRACKPixx3 removes host settings and falls back from an EyeLink-only grid', async () => {
  const {draft, saved, text, grid} = await switchTracker(configs.eyelink_only_grid, 'viewpixx');
  assert.deepEqual(draft, configs.viewpixx_default_grid);
  assert.deepEqual(saved, draft);
  assert.equal(grid, 'HV5');
  assert.equal(text, 'Removed for this eye tracker: edf_host_filename, host_ip, calibration_type.');
});

test('switching to EyeLink keeps an existing host address', async () => {
  const host_ip = configs.eyelink_only_grid.host_ip;
  const {draft, saved} = await switchTracker({...configs.viewpixx, host_ip}, 'eyelink');
  assert.deepEqual(draft, {...configs.eyelink, host_ip});
  assert.deepEqual(saved, draft);
});

test('turning EyeLink monocular off hides Eye and removes it from the saved config', async () => {
  const editor = await trackerEditor({...configs.eyelink, monocular: true, eye: 'right'});
  const eye = editor.field('eye');
  assert.equal(eye.hidden, false);
  editor.monocular(false);
  assert.equal(eye.hidden, true);
  const expected = {...configs.eyelink, monocular: false};
  assert.deepEqual(editor.draft(), expected);
  assert.deepEqual(await editor.save(), expected);
});

test('enabling monocular on EyeLink explicitly sets Left, and Average cannot be saved', async () => {
  const editor = await trackerEditor(configs.eyelink);
  const eye = editor.field('eye');
  assert.equal(eye.hidden, true);
  editor.monocular(true);
  assert.equal(eye.hidden, false);
  const selected = () => eye.querySelector('input:checked').value;
  const expected = {...configs.eyelink, monocular: true, eye: 'left'};
  assert.equal(selected(), 'left');
  assert.deepEqual(editor.draft(), expected);

  for (const radio of eye.querySelectorAll('input[type=radio]')) radio.checked = radio.value === 'average';
  editor.edit(eye.querySelector('input:checked'));
  assert.match(editor.field('monocular').querySelector('[data-ferr]').textContent, /not Average/);
  await editor.page.act(editor.update);
  assert.equal(editor.posts.length, 0);
  await editor.page.act(eye.querySelector('[data-act="u5-reset"]'));
  assert.equal(selected(), 'left');
  assert.deepEqual(await editor.save(), expected);
});
