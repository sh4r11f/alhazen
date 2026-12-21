/* The screen's drawing size against the rig config, before a run: the lamp, the launch row and the rig editor's one-press fix. */
import test from 'node:test';
import assert from 'node:assert/strict';
import {loadWorkspace, answersFrom, fixture} from './load_workspace.mjs';

const SIZE = 'The fullscreen drawing surface is 4112x2658 pixels but the rig config says the monitor is 2056x1329. Every stimulus size is computed from that number, so running would make each one wrong by 2x.';
const text = (html) => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');

async function mac(display, hash = '#/setup?mode=demo') {
  const fx = fixture('current'), rig = fx.rig_configs.configs[0], posts = [];
  Object.assign(rig.values.monitor, {width_px: 2056, height_px: 1329, fullscreen: true});
  rig.display = display;
  const page = await loadWorkspace({hash, answer: answersFrom(fx, (path, body) => {
    if (body === undefined) throw Object.assign(new Error('Not found'), {status: 404});
    posts.push({path, body}); return {ok: true, status: 'ok', default: rig.id, configs: fx.rig_configs.configs};
  })});
  return {page, rig, posts};
}
const WRONG = {surface: [4112, 2658], configured: [2056, 1329], problem: SIZE};

test('the Display lamp and the launch row say the run\'s own sentence, and Start run is held', async () => {
  const {page} = await mac(WRONG);
  const lamp = page.K.lamps(page.K.setup.rig).find((l) => l.name === 'Display');
  assert.deepEqual([lamp.state, lamp.word, lamp.reading], ['warn', 'Wrong size', SIZE]);
  const row = text(page.launch());
  assert.ok(row.includes(`Cannot start. ${SIZE}`), row);
  assert.match(page.launch(), /data-act="open" data-name="r4-rig"[^>]*>Fix</);
  assert.equal(page.S4.gate().fix, 'r4-rig');
});

test('a windowed launch and a headless Simulate are not held; the lamp still warns', async () => {
  const {page} = await mac(WRONG);
  assert.notEqual(page.S4.gate('demo'), null);
  page.K.setup.windowed = true;
  assert.equal(page.S4.gate('demo'), null);
  Object.assign(page.K.setup, {windowed: false, headless: true});
  assert.equal(page.S4.gate('simulate'), null);
  assert.equal(page.K.lamps(page.K.setup.rig).find((l) => l.name === 'Display').word, 'Wrong size');
});

test('a screen of the configured size, or one the system does not tell, reads Ready', async () => {
  for (const display of [null, undefined, {surface: [2056, 1329], configured: [2056, 1329], problem: null}]) {
    const {page} = await mac(display);
    assert.equal(page.K.lamps(page.K.setup.rig).find((l) => l.name === 'Display').word, 'Ready');
    assert.equal(page.S4.gate(), null);
  }
});

test('the rig editor offers "Use 4112 x 2658", which sets Width and Height; Update config saves them', async () => {
  const {page, rig, posts} = await mac(WRONG);
  await page.open('rig-settings', rig.name);
  const d = page.document.getElementById('u5dialog');
  const key = d.querySelector('[data-act="rig-use-size"]');
  assert.equal(key.textContent.trim(), 'Use 4112 x 2658');
  assert.ok(text(d.innerHTML).includes(SIZE));
  await page.act(key);
  const shown = (p) => d.querySelector(`[data-fld="${p}"] input`).value;
  assert.deepEqual([shown('monitor.width_px'), shown('monitor.height_px')], ['4112', '2658']);
  assert.equal(d.querySelector('[data-act="rig-use-size"]'), null);
  await page.act([...d.querySelectorAll('.d5-foot button')].find((b) => b.textContent.trim() === 'Update config'));
  const save = posts.find((x) => x.path === '/api/machine-rigs/save');
  assert.deepEqual([save.body.values.monitor.width_px, save.body.values.monitor.height_px], [4112, 2658]);
});

test('a footer key refused for a wrong field says so in the header line, with no toast over the footer', async () => {
  const {page, rig} = await mac(null);
  await page.open('rig-settings', rig.name);
  const d = page.document.getElementById('u5dialog');
  const w = d.querySelector('[data-fld="monitor.width_px"] input'); w.value = '';
  w.dispatchEvent({type: 'input', target: w}); await page.settle();
  const said = []; const toast = page.K.toast; page.K.toast = (m) => said.push(m);
  await page.act([...d.querySelectorAll('.d5-foot button')].find((b) => b.textContent.trim() === 'Check'));
  page.K.toast = toast;
  assert.deepEqual(said, []);
  assert.match(d.querySelector('[data-fstate]').textContent, /1 field needs fixing/);
});

test('values used for this run only that match the screen release the launch', async () => {
  const {page, rig} = await mac(WRONG);
  assert.notEqual(page.S4.gate('demo'), null);
  const values = JSON.parse(JSON.stringify(rig.values));
  Object.assign(values.monitor, {width_px: 4112, height_px: 2658});
  page.K.tempRig = {name: rig.name, values};
  assert.equal(page.S4.gate('demo'), null);
  /* Measure rig is not sent these values, so it is still held by the saved config. */
  assert.notEqual(page.S4.gate('measure'), null);
  values.monitor.width_px = 2056;
  assert.notEqual(page.S4.gate('demo'), null);
  values.monitor.fullscreen = false;
  assert.equal(page.S4.gate('demo'), null);
});

test('where several monitors keep the size from being checked, the rig editor says why', async () => {
  const WHY = 'This computer has several monitors, and which of them Screen index names is decided when the window opens, so Width and Height are not checked against the screen before the launch. A fullscreen run still checks them when it starts.';
  const fx = fixture('current'), rig = fx.rig_configs.configs[0];
  rig.values.monitor.fullscreen = true; rig.display = null; fx.rig_configs.display_unchecked = WHY;
  const page = await loadWorkspace({hash: '#/setup?mode=demo', answer: answersFrom(fx)});
  await page.open('rig-settings', rig.name);
  const d = page.document.getElementById('u5dialog');
  assert.equal(d.querySelector('[data-size-unchecked]').textContent, WHY);
  assert.equal(d.querySelector('[data-act="rig-use-size"]'), null);
  const {page: plain, rig: r2} = await mac(null);
  await plain.open('rig-settings', r2.name);
  assert.equal(plain.document.getElementById('u5dialog').querySelector('[data-size-unchecked]'), null);
});
