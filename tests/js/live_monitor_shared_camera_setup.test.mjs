/* The shared Camera setup: every control in its place on every tracker, a
 * greyed one with its reason, a measurement as a readout, named requests
 * that quote the setup they were clicked under, the page-only view, the
 * mapping of a click onto the frame, and colour frames beside grey ones.
 *
 * Run: node --test "tests/js/*.test.mjs"
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { SAVED_STATE, loadLiveMonitor, settle } from './load_live_monitor.mjs';

const SLOT_ORDER = [
  'eye', 'tracking_mode', 'pupil_fit', 'illuminator', 'pupil_threshold', 'cr_threshold',
  'size', 'search_limits', 'overlay', 'advanced',
];
const entry = (name, slot, kind, extra) => ({
  name: name, slot: slot, label: name, kind: kind, effect: 'tracking', scope: 'device', unit: '',
  phases: ['setup'], value: null, evidence: 'unknown', ...extra,
});
const greyed = (slot, reason) => entry(slot, slot, 'action', { disabled_reason: reason });
const BOX = { left: 40, top: 20, right: 120, bottom: 80, set: true, enabled: null };

/* A TRACKPixx3-like setup: readouts, one greyed choice, a box, placeholders. */
const ENTRIES = {
  eye: [entry('recorded_eye', 'eye', 'measurement', { value: 'left eye (monocular)', evidence: 'requested' })],
  tracking_mode: [entry('tracking_mode', 'tracking_mode', 'choice', {
    value: 'pupil_cr', evidence: 'read back', disabled_reason: 'Not verified on this rig',
    choices: [
      { value: 'pupil_cr', label: 'Pupil + CR' },
      { value: 'cr_only', label: 'CR only', disabled_reason: 'Not verified on this rig' },
    ],
  })],
  pupil_fit: [greyed('pupil_fit', 'No pupil fit selector in this SDK')],
  illuminator: [entry('led_intensity', 'illuminator', 'number', {
    setting: 'led_intensity', label: 'IR intensity', min: 1, max: 8, step: 1, value: 4, evidence: 'read back',
  })],
  pupil_threshold: [greyed('pupil_threshold', 'Not offered by this tracker')],
  cr_threshold: [greyed('cr_threshold', 'No CR threshold in this SDK')],
  size: [entry('iris_size_px', 'size', 'number', {
    setting: 'iris_size_px', label: 'Iris size', unit: 'px', min: 1, max: 512, step: 2, coarse_step: 10,
    value: 90, evidence: 'read back',
  })],
  search_limits: [
    entry('search_limits_left', 'search_limits', 'rectangle', {
      label: 'Left eye box', eye: 'left', scope: 'eye', unit: 'camera px', value: BOX, evidence: 'read back',
      image_step: 4,
    }),
    entry('search_limits_enabled', 'search_limits', 'choice', {
      label: 'Limits', choices: [{ value: 'on', label: 'On' }, { value: 'off', label: 'Off' }],
    }),
  ],
  overlay: [entry('crosshairs_toggle', 'overlay', 'action', { label: 'Crosshairs', effect: 'display' })],
  advanced: [entry('pointer_click', 'advanced', 'action', { label: 'Select in image', pointer: true })],
};
const setupOf = (extra) => ({
  generation: 3,
  phase: 'setup',
  slots: SLOT_ORDER.map((slot) => ({ slot: slot, label: slot, entries: ENTRIES[slot] })),
  stale_fit: null,
  outcomes: [],
  results: [
    { procedure: 'calibration', label: 'Calibrate', line: 'not run' },
    { procedure: 'validation', label: 'Validate', line: 'not run' },
    { procedure: 'drift', label: 'Drift check', line: 'not run' },
  ],
  ...extra,
});
const camera = (setup, extra) => ({
  title: 'Camera', data: { form: 'image', stream: true, controls: [], setup: setup, ...extra },
});
const ok = (json) => ({ ok: true, status: 200, json: async () => json, text: async () => '', headers: { get: () => null } });
const pending = () => new Promise(() => {});

async function page(panel, { status = 'paused', sent = [], frames = [] } = {}) {
  const live_monitor = loadLiveMonitor({
    staticState: null,
    search: '?token=abc',
    fetch: (url, init) => {
      if (url.startsWith('/api/state')) return ok({ ...SAVED_STATE, panels: [panel], status: status });
      if (url.startsWith('/api/streams')) return ok({ gaze_traces: true, camera: true });
      if (url.startsWith('/api/tracker')) { sent.push(JSON.parse(init.body)); return ok({}); }
      if (url.startsWith('/api/camera') && frames.length) {
        frames.asked = url;
        return frames.shift();
      }
      return pending();
    },
  });
  await settle();
  return live_monitor;
}
const card = (live_monitor) => live_monitor.byId('grid').children[0];
const rows = (live_monitor, name) =>
  card(live_monitor).querySelectorAll('.camera-entry').filter((node) => node.dataset.name === name);
const row = (live_monitor, name) => rows(live_monitor, name)[0];
const buttonIn = (node, text) => node.querySelectorAll('button').find((b) => b.textContent === text);

describe('the camera setup panel', () => {
  it('keeps every place, in the same order, whatever the tracker offers', async () => {
    const live_monitor = await page(camera(setupOf()));
    const places = card(live_monitor).querySelectorAll('.camera-slot').map((node) => node.dataset.slot);
    assert.deepEqual(places, SLOT_ORDER);
  });

  it('puts the image before the controls, and no second set of procedure buttons', async () => {
    const live_monitor = await page(camera(setupOf()));
    const layout = card(live_monitor).querySelector('.camera-setup');
    assert.deepEqual(layout.children.map((node) => node.className), ['camera-setup-picture', 'camera-setup-panel']);
    const texts = card(live_monitor).querySelectorAll('button').map((node) => node.textContent);
    for (const procedure of ['Calibrate', 'Validate', 'Drift check']) assert.ok(!texts.includes(procedure));
    const results = card(live_monitor).querySelectorAll('.camera-result-label').map((node) => node.textContent);
    assert.deepEqual(results, ['Calibrate', 'Validate', 'Drift check']);
  });

  it('greys an unavailable control and says why beside it', async () => {
    const live_monitor = await page(camera(setupOf()));
    const cr = row(live_monitor, 'cr_threshold');
    assert.ok(cr.classList.contains('unavailable'));
    const place = card(live_monitor).querySelectorAll('.camera-slot').find((node) => node.dataset.slot === 'cr_threshold');
    assert.deepEqual(
      place.querySelectorAll('.camera-reason').map((node) => node.textContent),
      ['No CR threshold in this SDK'],
    );
    assert.ok(cr.querySelectorAll('button').every((node) => node.disabled));
  });

  it('says a reason once for a row of buttons that share it', async () => {
    const action = (name, reason) => ({
      name: name, slot: 'overlay', label: name, kind: 'action', effect: 'display', scope: 'device',
      value: null, evidence: 'unknown', phases: ['setup'], disabled_reason: reason,
    });
    const setup = setupOf();
    setup.slots.find((slot) => slot.slot === 'overlay').entries = [
      action('one', 'Not verified on this rig'),
      action('two', 'Not verified on this rig'),
      action('three', 'Locked by this mount'),
      action('four', null),
    ];
    const live_monitor = await page(camera(setup));
    const place = card(live_monitor).querySelectorAll('.camera-slot').find((node) => node.dataset.slot === 'overlay');
    assert.deepEqual(
      place.querySelectorAll('.camera-reason').map((node) => node.textContent),
      ['one, two: Not verified on this rig · three: Locked by this mount'],
    );
    assert.deepEqual(
      place.querySelectorAll('button').map((node) => node.disabled),
      [true, true, true, false],
    );
    assert.equal(row(live_monitor, 'one').title, 'Not verified on this rig');
  });

  it('shows a measurement as a readout, never a disabled control', async () => {
    const live_monitor = await page(camera(setupOf()));
    const eye = row(live_monitor, 'recorded_eye');
    assert.equal(eye.querySelector('.camera-readout').textContent, 'left eye (monocular)');
    assert.equal(eye.querySelector('.camera-evidence').textContent, 'requested, not read back');
    assert.equal(eye.querySelectorAll('button').length + eye.querySelectorAll('input').length, 0);
  });

  it('says a value that was not read is not known, and marks no choice', async () => {
    const live_monitor = await page(camera(setupOf()));
    const limits = row(live_monitor, 'search_limits_enabled');
    assert.equal(limits.querySelector('.camera-evidence').textContent, 'not known');
    assert.ok(limits.querySelectorAll('button').every((node) => !node.classList.contains('active')));
  });

  it('keeps the choice in force marked while the other stays greyed with its reason', async () => {
    const live_monitor = await page(camera(setupOf()));
    const tracking = row(live_monitor, 'tracking_mode');
    assert.ok(buttonIn(tracking, 'Pupil + CR').classList.contains('active'));
    const crOnly = buttonIn(tracking, 'CR only');
    assert.ok(crOnly.disabled);
    assert.equal(crOnly.title, 'Not verified on this rig');
  });

  it('says a search box whose use is not known is not known to be in use', async () => {
    const live_monitor = await page(camera(setupOf()));
    const box = row(live_monitor, 'search_limits_left');
    assert.equal(box.querySelector('.camera-evidence').textContent, 'set; in use or not is not known');
    assert.deepEqual(box.querySelectorAll('input').map((node) => String(node.value)), ['40', '20', '120', '80']);
  });

  it('locks every control while trials run, and says the fit is stale when it is', async () => {
    const stale = 'IR intensity changed. Calibrate again before trials.';
    const live_monitor = await page(camera(setupOf({ stale_fit: stale })), { status: 'running' });
    const panel = card(live_monitor).querySelector('.camera-setup-panel');
    assert.ok(panel.querySelectorAll('button').every((node) => node.disabled));
    assert.ok(panel.querySelectorAll('input').every((node) => node.disabled));
    assert.equal(panel.querySelector('.camera-setup-stale').textContent, stale);
  });

  it('shows what the tracker answered, with its status', async () => {
    const outcomes = [
      { request_id: 'a', action: 'x', status: 'unverified', detail: '', line: 'Limits: sent, not verified.' },
      { request_id: 'b', action: 'y', status: 'timed out', detail: '', line: 'Fit: sent, no reply: state unknown.' },
    ];
    const live_monitor = await page(camera(setupOf({ outcomes: outcomes })));
    const lines = card(live_monitor).querySelectorAll('.camera-outcome');
    assert.deepEqual(lines.map((node) => node.dataset.status), ['unverified', 'timed out']);
    assert.equal(lines[1].textContent, 'Fit: sent, no reply: state unknown.');
  });

  it('keeps the setup beside the reason when the camera is switched off', async () => {
    const off = { title: 'Camera', data: { form: 'empty', message: 'Eye camera is off.', setup: setupOf() } };
    const live_monitor = await page(off);
    assert.equal(card(live_monitor).querySelectorAll('.camera-slot').length, SLOT_ORDER.length);
    assert.equal(card(live_monitor).querySelector('canvas.camera'), null);
  });

  it('draws a panel from a session without the setup as it always was', async () => {
    const iris = { setting: 'iris_size_px', label: 'Iris size', unit: 'px', min: 1, max: 512, step: 2, value: 90 };
    const live_monitor = await page({ title: 'Camera', data: { form: 'image', stream: true, controls: [iris] } });
    assert.equal(card(live_monitor).querySelector('.camera-setup'), null);
    assert.equal(card(live_monitor).querySelectorAll('.tracker-control').length, 1);
  });
});

describe('a request from the camera setup', () => {
  it('names the action and quotes the setup it was clicked under', async () => {
    const sent = [];
    const live_monitor = await page(camera(setupOf()), { sent: sent });
    buttonIn(row(live_monitor, 'crosshairs_toggle'), 'Crosshairs').onclick();
    await settle();
    assert.equal(sent.length, 1);
    const { request_id, ...body } = sent[0];
    assert.deepEqual(body, { action: 'crosshairs_toggle', value: null, generation: 3, phase: 'setup' });
    assert.ok(request_id);
    assert.match(live_monitor.byId('notice').textContent, /queued/);
  });

  it('sends a box for its own eye only, as whole camera px', async () => {
    const sent = [];
    const live_monitor = await page(camera(setupOf()), { sent: sent });
    const box = row(live_monitor, 'search_limits_left');
    box.querySelectorAll('input')[2].value = '140';
    buttonIn(box, 'Set').onclick();
    await settle();
    assert.equal(sent[0].action, 'search_limits_left');
    assert.equal(sent[0].eye, 'left');
    assert.deepEqual(sent[0].value, { left: 40, top: 20, right: 140, bottom: 80 });
    buttonIn(box, 'Clear').onclick();
    await settle();
    assert.equal(sent[1].value, null);
  });

  it('sends nothing for a box that is not one', async () => {
    const sent = [];
    const live_monitor = await page(camera(setupOf()), { sent: sent });
    const box = row(live_monitor, 'search_limits_left');
    box.querySelectorAll('input')[2].value = '10';
    buttonIn(box, 'Set').onclick();
    await settle();
    assert.deepEqual(sent, []);
    assert.match(live_monitor.byId('notice').textContent, /left < right/);
  });

  it('keeps the numeric settings on the request an older session reads', async () => {
    const sent = [];
    const live_monitor = await page(camera(setupOf()), { sent: sent });
    const up = buttonIn(row(live_monitor, 'led_intensity'), '+');
    up.onpointerdown({ button: 0 });
    await settle();
    const { request_id, ...body } = sent[0];
    assert.deepEqual(body, { setting: 'led_intensity', value: 5 });
    assert.ok(request_id);
  });

  it('sends no click made on an image that is not live', async () => {
    const sent = [];
    const live_monitor = await page(camera(setupOf()), { sent: sent });
    buttonIn(row(live_monitor, 'pointer_click'), 'Select in image').onclick();
    const canvas = card(live_monitor).querySelector('canvas.camera');
    canvas.onclick({ clientX: 10, clientY: 10 });
    await settle();
    assert.deepEqual(sent, []);
    assert.match(live_monitor.byId('notice').textContent, /not live/);
  });
});

describe('the page-only view of the image', () => {
  it('maps a pointer onto the frame pixel under it, zoomed or not', async () => {
    const live_monitor = await page(camera(setupOf()));
    const at = live_monitor.get('cameraPointAt');
    const frame = { width: 320, height: 240 };
    // The canvas as drawn: 640 x 480 on screen, at (100, 50).
    assert.deepEqual({ ...at({ left: 100, top: 50, width: 640, height: 480 }, frame, 100, 50) }, { x: 0, y: 0 });
    assert.deepEqual({ ...at({ left: 100, top: 50, width: 640, height: 480 }, frame, 739, 529) }, { x: 319, y: 239 });
    // Zoomed 2x about the middle: the canvas is twice the size and shifted.
    const zoomed = { left: 100 - 320, top: 50 - 240, width: 1280, height: 960 };
    assert.deepEqual({ ...at(zoomed, frame, 100 + 320, 50 + 240) }, { x: 160, y: 120 });
    assert.equal(at({ left: 100, top: 50, width: 640, height: 480 }, frame, 99, 60), null);
    assert.equal(at({ left: 100, top: 50, width: 640, height: 480 }, frame, 740, 60), null);
    assert.equal(at({ left: 0, top: 0, width: 0, height: 0 }, frame, 0, 0), null);
    assert.equal(at({ left: 0, top: 0, width: 10, height: 10 }, null, 1, 1), null);
  });

  it('never shows anything outside the frame, wherever the view is centred', async () => {
    const live_monitor = await page(camera(setupOf()));
    const transform = live_monitor.get('cameraViewTransform');
    assert.deepEqual({ ...transform(1, [0.5, 0.5]) }, { zoom: 1, x: 0, y: 0 });
    assert.deepEqual({ ...transform(2, [0.5, 0.5]) }, { zoom: 2, x: -50, y: -50 });
    assert.deepEqual({ ...transform(2, [0, 1]) }, { zoom: 2, x: 0, y: -100 });
    assert.deepEqual({ ...transform(3, [0.25, 0.5]) }, { zoom: 3, x: -25, y: -100 });
  });

  it('sends nothing when the view changes', async () => {
    const sent = [];
    const live_monitor = await page(camera(setupOf()), { sent: sent });
    const bar = card(live_monitor).querySelector('.camera-view-bar');
    buttonIn(bar, 'Left').onclick();
    buttonIn(bar, '3×').onclick();
    await settle();
    assert.deepEqual(sent, []);
    assert.ok(buttonIn(bar, 'Left').classList.contains('active'));
    assert.ok(buttonIn(bar, '3×').classList.contains('active'));
    assert.ok(!buttonIn(bar, 'Full').classList.contains('active'));
  });
});

describe('colour frames beside grey ones', () => {
  const frame = (format, bytes) => ({
    ok: true,
    status: 200,
    headers: {
      get: (name) => ({
        'X-Frame-Width': '2', 'X-Frame-Height': '1', 'X-Frame-Seq': '7', 'X-Frame-Time': '1.5',
        ...(format ? { 'X-Frame-Format': format } : {}),
      })[name] ?? null,
    },
    arrayBuffer: async () => Uint8Array.from(bytes).buffer,
  });

  it('asks for colour and keeps the bytes of a colour frame as colour', async () => {
    const frames = [frame('rgb8', [1, 2, 3, 4, 5, 6])];
    const live_monitor = await page(camera(setupOf()), { frames: frames });
    await settle();
    assert.match(frames.asked, /format=rgb/);
    const got = live_monitor.get('cameraFrame');
    assert.equal(got.format, 'rgb8');
    assert.equal(got.bytes.length, 6);
    assert.equal(got.seq, 7);
    assert.equal(live_monitor.get('cameraProblem'), '');
  });

  it('takes a frame from a server that names no format as grey', async () => {
    const live_monitor = await page(camera(setupOf()), { frames: [frame(null, [9, 8])] });
    await settle();
    assert.equal(live_monitor.get('cameraFrame').format, 'gray8');
    assert.equal(live_monitor.get('cameraProblem'), '');
  });

  it('refuses a colour frame of the wrong length, and says so', async () => {
    const live_monitor = await page(camera(setupOf()), { frames: [frame('rgb8', [1, 2])] });
    await settle();
    assert.equal(live_monitor.get('cameraFrame'), null);
    assert.match(live_monitor.get('cameraProblem'), /Camera stream failed/);
  });
});


describe('EyeLink operator keys', () => {
  it('omits locked keys and the duplicate acknowledgement log, and sends one image request', async () => {
    const sent = [];
    const setup = setupOf({ device: 'eyelink', slots: [{slot:'eye', entries:[
      entry('image_request','eye','action',{label:'Show camera'}),
      entry('sample_rate_cycle','eye','action',{label:'Sample rate', disabled_reason:'Not verified on this rig'}),
    ]}], outcomes: Array(3).fill({line:'Show camera: sent, not verified',status:'unverified'}) });
    const view = await page(camera(setup), {sent});
    const root = card(view);
    assert.equal(root.querySelectorAll('.camera-outcome').length, 0);
    assert.equal(buttonIn(root,'Sample rate'), undefined);
    const button = buttonIn(root,'Show camera');
    assert.ok(button);
    button.onclick(); button.onclick(); await settle();
    assert.equal(button.disabled, true);
    assert.deepEqual(sent.map(r => r.action), ['image_request']);
  });
});
