/* The device status view (live_monitor/assets/device_view.js), which the
 * live monitor inlines and the workspace is served: what it draws of a
 * session's device summary, and what it says of a rig before a run. */
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import vm from 'node:vm';
import { Document } from './soft_dom.mjs';

const SOURCE = readFileSync(new URL('../../src/alhazen/live_monitor/assets/device_view.js', import.meta.url), 'utf8');

function load() {
  const document = new Document('<div id="devices"></div>');
  const window = { document, CSS: { escape: (s) => String(s) }, JSON, Object, Array, String };
  window.window = window;
  vm.runInContext(SOURCE, vm.createContext(window), { filename: 'device_view.js' });
  return { DeviceView: window.DeviceView, document, host: document.querySelector('#devices') };
}

const role = (r, state, word, extra = {}) => ({ role: r, label: { reward: 'Reward', sync: 'Event lines', display: 'Display', eyetracker: 'Eye tracker', recording: 'Recording' }[r], state, word, reading: '', evidence: `${r} evidence`, ...extra });
const UNITS = [
  { id: 'display', kind: 'display', name: 'Display', state: 'live', word: 'Live', roles: [role('display', 'live', 'Live', { reading: '1920 × 1080 px' })] },
  { id: 'eyetracker', kind: 'eyelink', name: 'EyeLink', state: 'live', word: 'Live', roles: [role('eyetracker', 'live', 'Live')] },
  { id: 'reward', kind: 'nidaq', name: 'NI-DAQ', state: 'fault', word: 'Fault', roles: [role('reward', 'fault', 'Fault', { action: 'Reset the fault.' }), role('sync', 'unverified', 'Commanded')] },
  { id: 'recording', kind: 'spikeglx', name: 'SpikeGLX', state: 'simulated', word: 'Simulated', roles: [role('recording', 'simulated', 'Simulated')] },
];
const units = (host) => host.querySelectorAll('.dv-unit');
const fire = (el, type, ev = {}) => (el.listeners?.[type] || el._listeners?.[type] || []).forEach((f) => f({ type, preventDefault() {}, ...ev }));

test('one button per unit, in the order given, each named by its hardware and its roles’ states', () => {
  const { DeviceView, host } = load();
  DeviceView.render(host, UNITS, {});
  const names = units(host).map((b) => b.getAttribute('aria-label'));
  assert.deepEqual(names, ['Display: live', 'EyeLink: live', 'NI-DAQ: Reward fault, Event lines commanded', 'SpikeGLX: simulated']);
  assert.deepEqual(units(host).map((b) => b.dataset.state), ['live', 'live', 'fault', 'simulated']);
});

test('the state is a word and a mark of its own shape, and no name is drawn until a device is chosen', () => {
  const { DeviceView, host } = load();
  DeviceView.render(host, UNITS, {});
  const words = host.querySelectorAll('.dv-status').map((n) => n.textContent.trim());
  assert.deepEqual(words, ['Live', 'Live', 'Fault', 'Simulated']);
  const marks = new Set(units(host).map((b) => b.querySelector('.dv-mark').innerHTML));
  assert.equal(marks.size, 3, 'live, fault and simulated are three different marks');
  assert.doesNotMatch(host.querySelector('.dv-units').textContent, /NI-DAQ|EyeLink|SpikeGLX/);
  assert.match(host.querySelector('.dv-detail').textContent, /Choose a device/);
});

test('a shared device’s detail keeps its two roles apart, each with its state, evidence and action', () => {
  const { DeviceView } = load();
  const html = DeviceView.detail(UNITS[2], false);
  assert.match(html, /NI-DAQ/);
  assert.match(html, /one device, 2 roles/);
  assert.match(html, /Reward[\s\S]*Fault[\s\S]*reward evidence[\s\S]*Reset the fault\.[\s\S]*Event lines[\s\S]*Commanded[\s\S]*sync evidence/);
});

test('a session that no longer answers: what was live reads Stale, a fault and a stand-in keep their words', () => {
  const { DeviceView, host } = load();
  DeviceView.render(host, UNITS, { stale: true });
  assert.deepEqual(units(host).map((b) => b.dataset.state), ['stale', 'stale', 'fault', 'simulated']);
  assert.match(DeviceView.detail(UNITS[0], true), /last reported/);
});

test('no summary (an older session) hides the view; text from the session is escaped', () => {
  const { DeviceView, host } = load();
  DeviceView.render(host, undefined, {});
  assert.equal(host.hidden, true);
  DeviceView.render(host, [{ id: 'x', kind: 'nope', name: '<b>x</b>', state: 'live', word: 'Live', roles: [role('display', 'live', '<i>')] }], {});
  assert.equal(host.hidden, false);
  assert.equal(host.querySelector('b'), null);
  assert.equal(host.querySelector('.dv-unit').getAttribute('aria-label'), '<b>x</b>: <i>');
});

test('drawing the same summary again leaves the page as it is', () => {
  const { DeviceView, host } = load();
  DeviceView.render(host, UNITS, { compact: true });
  const first = host.querySelector('.dv-unit');
  DeviceView.render(host, JSON.parse(JSON.stringify(UNITS)), { compact: true });
  assert.equal(host.querySelector('.dv-unit'), first, 'the same button, so focus and hover stay');
});

const RIG = {
  monitor: { width_px: 1920, height_px: 1080, refresh_rate_hz: 120 },
  display: { backend: 'psychopy' },
  devices: {
    eyetracker: { backend: 'eyelink', calibration_type: 'HV9' },
    reward: { backend: 'nidaq', device: 'Dev1', channel: 'ao0' },
    sync: { backend: 'nidaq', device: 'Dev1', pulse_ms: 2 },
    recording: { backend: 'spikeglx', verify: 'off' },
  },
};

test('before a run nothing is shown connected: real devices read Configured, one NI-DAQ carries both roles', () => {
  const { DeviceView } = load();
  const planned = JSON.parse(JSON.stringify(DeviceView.planned(RIG, 'run', {})));
  assert.deepEqual(planned.map((u) => [u.name, u.state]), [['Display', 'configured'], ['EyeLink', 'configured'], ['NI-DAQ', 'configured'], ['SpikeGLX', 'configured']]);
  assert.deepEqual(planned[2].roles.map((r) => r.label), ['Reward', 'Event lines']);
  assert.equal(planned[3].roles[0].reading, 'verify off');
  assert.ok(planned.every((u) => u.roles.every((r) => !/live|connected/i.test(r.word))));
});

test('Simulate stands every device in, by its role’s name and not the hardware’s; a rig without a device has no unit for it', () => {
  const { DeviceView } = load();
  const planned = DeviceView.planned(RIG, 'simulate', {});
  assert.ok(planned.every((u) => u.state === 'simulated'));
  assert.doesNotMatch(planned.map((u) => u.name).join(' '), /NI-DAQ|EyeLink|SpikeGLX/);
  const bare = DeviceView.planned({ monitor: {}, display: {}, devices: {} }, 'run', {});
  assert.deepEqual(JSON.parse(JSON.stringify(bare.map((u) => u.id))), ['display']);
});

test('Test with the mouse stands in for the tracker only; a display of the wrong size is a fault with its sentence', () => {
  const { DeviceView } = load();
  const planned = DeviceView.planned(RIG, 'test', { mouse: true, problem: 'The monitor is 1280 px wide.' });
  const by = Object.fromEntries(planned.map((u) => [u.id, u]));
  assert.equal(by.eyetracker.state, 'simulated');
  assert.equal(by.reward.state, 'configured');
  assert.equal(by.display.state, 'fault');
  assert.equal(by.display.roles[0].evidence, 'The monitor is 1280 px wide.');
});

test('Escape on any device closes the chosen one: no button is left pressed', () => {
  const { DeviceView, host } = load();
  DeviceView.render(host, UNITS, {});
  const [, , daq, recorder] = units(host);
  fire(daq, 'click');
  assert.equal(daq.getAttribute('aria-pressed'), 'true');
  fire(recorder, 'keydown', { key: 'Escape' });
  assert.equal(host.dataset.dvChosen, '');
  assert.deepEqual(units(host).map((b) => b.getAttribute('aria-pressed')), ['false', 'false', 'false', 'false']);
});
