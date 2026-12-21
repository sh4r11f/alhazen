/* Update config with event choices in the rig editor.
 *
 * Which events flash the photodiode (and which pulse a sync line) are each session's: a machine's rig config never
 * holds them (machine_rig.strip_events). Update config used to drop them without a word, say "updated", and also
 * throw away a choice already kept for the run, so a session started next flashed nothing. Now the rest of the
 * edit is saved, the event choice is kept for the next run, the message says so, the launch carries it, and the
 * editor opened again shows it. */
import test from 'node:test';
import assert from 'node:assert/strict';
import {loadWorkspace, answersFrom, fixture} from './load_workspace.mjs';

const clone = (v) => JSON.parse(JSON.stringify(v));

async function editor({sessionEvents = []} = {}) {
  const fx = fixture('current'), rig = fx.rig_configs.configs[0];
  rig.values.display = Object.assign({}, rig.values.display, {photodiode: {corner: 'br', size_px: 60, events: []}});
  fx.session_rig.values = clone(rig.values);
  fx.session_rig.values.display.photodiode.events = sessionEvents;
  const posts = [], toasts = [];
  const base = answersFrom(fx, (path, body) => {
    if (body === undefined) throw Object.assign(new Error('Not found'), {status: 404});
    posts.push({path, body: clone(body)});
    if (path === '/api/machine-rigs/save') return {ok: true, default: rig.id, configs: fx.rig_configs.configs, saved: body.values.monitor.distance_cm === rig.values.monitor.distance_cm ? [] : ['monitor.distance_cm']};
    return {ok: true};
  });
  /* Each answer a fresh copy, as a server's would be: the page keeps what it was given. */
  const page = await loadWorkspace({answer: (path, body) => { const out = base(path, body); return out && typeof out === 'object' ? clone(out) : out; }});
  const toast = page.K.toast; page.K.toast = (m) => { toasts.push(m); return toast && toast(m); };
  const open = async () => { await page.open('rig-settings', rig.name); return page.document.getElementById('u5dialog'); };
  const d = await open();
  const pick = async (box, names) => {
    const s = box.querySelector('[data-fld="display.photodiode.events"] select');
    for (const o of s.querySelectorAll('option')) o.selected = names.includes(o.value);
    s.dispatchEvent({type: 'change', target: s}); s.dispatchEvent({type: 'input', target: s}); await page.settle();
  };
  const press = async (box, label) => { const key = [...box.querySelectorAll('.d5-foot button')].find((b) => b.textContent.trim() === label); assert.ok(key, label); await page.act(key); };
  const shown = (box) => [...box.querySelector('[data-fld="display.photodiode.events"] select').querySelectorAll('option')].filter((o) => o.selected).map((o) => o.value);
  return {fx, rig, page, d, open, pick, press, posts, toasts, shown};
}

test('Update config keeps the photodiode events for the next run and says so', async () => {
  const e = await editor();
  await e.pick(e.d, ['FIX_ON']);
  await e.press(e.d, 'Update config');
  const saved = e.posts.find((x) => x.path === '/api/machine-rigs/save');
  assert.ok(saved, 'the config was saved');
  assert.ok(e.posts.some((x) => x.path === '/api/rig-settings'), 'the choice was checked as Use for this run checks it');
  assert.deepEqual(e.page.K.tempRig.values.display.photodiode.events, ['FIX_ON']);
  assert.match(e.toasts.join('\n'), /photodiode: FIX_ON\).*kept for the next run, not written into the config/);
  assert.doesNotMatch(e.toasts.join('\n'), /^Rig config “mac” updated$/m);
  const req = e.page.S4.request('test');
  assert.deepEqual(req.rig_values.display.photodiode.events, ['FIX_ON'], 'the launch carries the choice');
  assert.deepEqual(e.shown(await e.open()), ['FIX_ON'], 'the editor opened again shows the choice');
  assert.deepEqual(e.page.problems(), []);
});

test('Update config with no event choice saves as before and keeps nothing for the run', async () => {
  const e = await editor();
  const before = clone(e.page.K.rig(e.rig.name).values);
  await e.press(e.d, 'Update config');
  assert.ok(e.posts.some((x) => x.path === '/api/machine-rigs/save'));
  assert.ok(!e.posts.some((x) => x.path === '/api/rig-settings'));
  assert.ok(!e.page.K.tempRig);
  assert.deepEqual(e.posts.find((x) => x.path === '/api/machine-rigs/save').body.values, before);
  assert.doesNotMatch(e.toasts.join('\n'), /kept for the next run/);
  assert.deepEqual(e.page.problems(), []);
});

test('The editor opens on the events the session carries from the last run', async () => {
  const e = await editor({sessionEvents: ['FIX_ON']});
  assert.deepEqual(e.shown(e.d), ['FIX_ON']);
  assert.deepEqual(e.page.problems(), []);
});

test('Update config says which page saved, so the config’s history names it', async () => {
  /* Nothing was sent, and every save from Settings, Rigs was recorded as made on the run page. */
  const e = await editor();
  await e.press(e.d, 'Update config');
  assert.equal(e.posts.find((x) => x.path === '/api/machine-rigs/save').body.by, 'run page');
  e.page.close(); await e.page.go('#/settings/rigs');
  e.posts.length = 0;
  await e.press(await e.open(), 'Update config');
  assert.equal(e.posts.find((x) => x.path === '/api/machine-rigs/save').body.by, 'rigs page');
});

test('The run page\'s editor opens again on what Use for this run kept, marked against the config', async () => {
  const e = await editor();
  const {page, rig} = e;
  await page.go('#/setup');
  const set = async (box, value) => {
    const i = box.querySelector('[data-fld="monitor.distance_cm"] input');
    i.value = value; i.dispatchEvent({type: 'input', target: i}); i.dispatchEvent({type: 'change', target: i}); await page.settle();
  };
  const shown = (box) => box.querySelector('[data-fld="monitor.distance_cm"] input').value;
  await page.open('r4-rig', rig.name);
  let d = page.document.getElementById('u5dialog');
  const saved = shown(d);
  await set(d, '57');
  await e.press(d, 'Use for this run');
  assert.equal(page.K.tempRig.values.monitor.distance_cm, 57);
  await page.open('r4-rig', rig.name);
  d = page.document.getElementById('u5dialog');
  assert.equal(shown(d), '57', 'the editor shows what the next run uses');
  assert.ok(d.querySelector('[data-fld="monitor.distance_cm"]').closest('.changed, [data-changed]') || /1 (setting )?changed|Changed/.test(d.textContent), 'and marks it against the config');
  assert.equal(page.U.dirty(), false, 'opened again and not touched, it holds no unsaved edit');
  await set(d, '60'); assert.equal(page.U.dirty(), true); await set(d, '57');
  /* Settings, Rigs edits the config itself. */
  page.close(); await page.go('#/settings/rigs');
  assert.match(page.hash, /^#\/settings\/rigs/);
  await page.open('rig-settings', rig.name);
  assert.equal(shown(page.document.getElementById('u5dialog')), saved);
  assert.deepEqual(page.problems(), []);
});
