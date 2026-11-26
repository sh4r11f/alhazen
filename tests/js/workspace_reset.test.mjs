/* Reset in an editor of a saved config: what the fields show is what is saved.
 *
 * A setting that brings others with it (the photodiode patch, a device's backend) is changed and then reset, by its
 * own Reset and by Reset all; afterwards every field shows the value the form holds, and Update config sends the
 * saved config itself, with nothing added and nothing left behind. */
import test from 'node:test';
import assert from 'node:assert/strict';
import {loadWorkspace, answersFrom, fixture} from './load_workspace.mjs';

const clone = (v) => JSON.parse(JSON.stringify(v));
const at = (o, p) => p.split('.').reduce((x, k) => (x == null ? undefined : x[k]), o);

async function editor(change = () => {}) {
  const fx = fixture('current'), rig = fx.rig_configs.configs[0];
  rig.values.display = Object.assign({}, rig.values.display, {photodiode: {corner: 'tl', size_px: 80, events: []}});
  change(rig.values);
  const saved = clone(rig.values), posts = [];
  const page = await loadWorkspace({answer: answersFrom(fx, (path, body) => {
    if (body === undefined) throw Object.assign(new Error('Not found'), {status: 404});
    posts.push({path, body}); return {ok: true, default: rig.id, configs: fx.rig_configs.configs};
  })});
  await page.open('rig-settings', rig.name);
  const d = page.document.getElementById('u5dialog');
  const live = page.U.formOf(d.querySelector('.d5-foot button'));
  const box = (path) => d.querySelector(`[data-fld="${path}"]`);
  const edit = async (el) => { el.dispatchEvent({type: 'input', target: el}); await page.settle(); };
  return {page, d, live, saved, posts, box,
    /* A two-way key (No patch | Draw a patch), a select, a number: set as a person would, then told to the page. */
    async part(path, on) { const r = box(path).querySelectorAll('input[type=radio]'); r[0].checked = !on; r[1].checked = on; await edit(r[on ? 1 : 0]); },
    async pick(path, v) { const s = box(path).querySelector('select'); s.value = v; await edit(s); },
    async type(path, v) { const i = box(path).querySelector('input'); i.value = String(v); await edit(i); },
    async reset(path) { await page.act(box(path).querySelector('[data-act="u5-reset"]')); },
    async resetAll() { await page.act(d.querySelector('[data-act="u5-resetall"]')); },
    /* Every number and text field against the value the form holds for it. */
    shownWrong() {
      const bad = [];
      for (const b of d.querySelectorAll('[data-fld]')) {
        const i = b.querySelector('input[type=number], input[type=text]'), p = b.dataset.fld, v = at(live.form.values, p);
        if (!i || b.querySelector('select') || v === undefined || (v !== null && typeof v === 'object')) continue;
        if (String(v ?? '') !== i.value) bad.push(`${p}: shows ${JSON.stringify(i.value)}, holds ${JSON.stringify(v)}`);
      }
      return bad;
    },
    async update() { const key = [...d.querySelectorAll('.d5-foot button')].find((b) => b.textContent.trim() === 'Update config'); await page.act(key); const hit = posts.find((x) => x.path === '/api/machine-rigs/save'); assert.ok(hit, `Update config saved: ${posts.map((x) => x.path).join(', ')}`); return hit.body.values; },
  };
}

test('Reset on the photodiode patch brings the saved patch back, in the fields and in what is saved', async () => {
  const e = await editor();
  await e.type('display.photodiode.size_px', 99);
  await e.part('display.photodiode', false);
  assert.equal(e.live.form.values.display.photodiode, null);
  await e.reset('display.photodiode');
  assert.equal(e.box('display.photodiode.size_px').querySelector('input').value, '80');
  assert.deepEqual(e.shownWrong(), []);
  assert.deepEqual(await e.update(), e.saved);
  assert.deepEqual(e.page.problems(), []);
});

test('Reset all brings the saved config back whole, with a part that was taken off', async () => {
  const e = await editor();
  await e.type('display.photodiode.size_px', 99);
  await e.part('display.photodiode', false);
  await e.type('monitor.width_px', 1000);
  await e.pick('devices.reward.backend', 'datapixx');
  await e.resetAll();
  assert.equal(e.box('display.photodiode.size_px').querySelector('input').value, '80');
  assert.equal(e.d.querySelector('[data-fstate]').textContent, 'Nothing changed from the saved config');
  assert.deepEqual(e.shownWrong(), []);
  assert.deepEqual(await e.update(), e.saved);
});

test('Reset all takes a pump that was added to a saved device without one out again, whole', async () => {
  const e = await editor((values) => { values.devices = Object.assign({}, values.devices, {reward: {backend: 'datapixx'}}); });
  const pump = e.box('devices.reward.pump');
  assert.ok(pump, 'the DATAPixx reward device offers a pump');
  await e.part('devices.reward.pump', true);
  await e.type('devices.reward.pump.model', 'NE-500');
  await e.resetAll();
  assert.deepEqual(e.live.form.values, e.saved);
  assert.equal(e.box('devices.reward.pump.model').hidden || !e.box('devices.reward.pump.model').querySelector('input').value, true);
});

for (const [path, group] of [['devices.eyetracker.backend', 'eyetracker'], ['devices.reward.backend', 'reward'], ['devices.sync.backend', 'sync'], ['devices.recording.backend', 'recording'], ['devices.spikes.backend', 'spikes']]) {
  test(`Reset on ${path} leaves nothing of the other backends behind`, async () => {
    for (const savedBackend of [null, 'simulated']) {
      const e = await editor((values) => {
        values.devices = Object.assign({}, values.devices);
        if (savedBackend && group !== 'eyetracker') values.devices[group] = {backend: savedBackend}; else if (!savedBackend) delete values.devices[group];
      });
      const sel = e.box(path).querySelector('select');
      const others = [...sel.querySelectorAll('option')].map((o) => o.value).filter((v) => v && v !== (at(e.saved, path) || ''));
      assert.ok(others.length, `${path} has other backends to try`);
      for (const o of others) {
        await e.pick(path, o);
        await e.reset(path);
        assert.deepEqual(e.live.form.values, e.saved, `${path} -> ${o}, then Reset (saved: ${at(e.saved, path) ?? 'none'})`);
        assert.deepEqual(e.shownWrong(), [], `${path} -> ${o}, then Reset`);
      }
      assert.deepEqual(await e.update(), e.saved);
      assert.deepEqual(e.page.problems(), []);
    }
  });
}
