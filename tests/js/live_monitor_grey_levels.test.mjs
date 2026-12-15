/* The Camera panel's grey levels beside the pupil threshold, the line that
 * says what they are, and the illuminator note; the Calibration panel's two
 * eyes side by side, and the line about the eye that fitted better.
 *
 * Run: node --test "tests/js/*.test.mjs"
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { SAVED_STATE, loadLiveMonitor, settle } from './load_live_monitor.mjs';

const stateWith = (panels, extra) => ({ ...SAVED_STATE, panels: panels, ...extra });
const grid = (live_monitor) => live_monitor.byId('grid');
const card = (live_monitor) => grid(live_monitor).children[0];
const pending = () => new Promise(() => {});

const THRESHOLD = { setting: 'pupil_threshold', label: 'Black threshold', unit: '', min: 0, max: 255, step: 1, value: 3, zero_label: 'auto' };
const LED = { setting: 'led_intensity', label: 'IR intensity', unit: '', min: 0, max: 8, step: 1, value: 5 };
const THRESHOLD_NOTE = 'Grey levels of this camera image, 0 (black) to 255 (white): the median inside each pupil, the median of its iris ring, and the image mean. VPixx does not state the scale the pupil threshold is on.';
const ILLUMINATOR_NOTE = 'VPixx: leave the illuminator at 8 and set the brightness with the lens aperture ring.';
const GREY = { mean: 28.0, eyes: [{ eye: 'left', pupil: 2.4, iris: 20.3 }, { eye: 'right', pupil: 3.0, iris: 18.0 }] };

const still = (extra) => ({
  title: 'Camera',
  data: {
    form: 'image', pixels: Buffer.alloc(32).toString('base64'), width: 8, height: 4,
    controls: [LED, THRESHOLD], shows_grey: true, threshold_note: THRESHOLD_NOTE, grey: GREY,
    ...extra,
  },
});
const saved = (extra) => card(loadLiveMonitor({ staticState: stateWith([still(extra)]) }));

function response({ json, headers = {}, bytes }) {
  return {
    ok: true,
    status: 200,
    json: async () => json,
    text: async () => '',
    headers: new Map(Object.entries(headers)),
    arrayBuffer: async () => new Uint8Array(bytes || []).buffer,
  };
}

/* The live page with a streamed Camera panel, answering /api/camera with
 * `frames` in turn (then never again). */
async function streaming(frames, extra) {
  const queue = [...frames];
  const panel = still({ pixels: undefined, grey: undefined, stream: true, ...extra });
  const live_monitor = loadLiveMonitor({
    staticState: null,
    search: '?token=abc',
    fetch: (url) => {
      if (url.startsWith('/api/state')) return response({ json: stateWith([panel], { status: 'paused' }) });
      if (url.startsWith('/api/streams')) return response({ json: { gaze_traces: true, camera: true } });
      if (url.startsWith('/api/camera')) return queue.length ? queue.shift() : pending();
      return pending();
    },
  });
  await settle();
  return live_monitor;
}
const frame = (seq, grey) => response({
  headers: {
    'X-Frame-Width': '2',
    'X-Frame-Height': '1',
    'X-Frame-Seq': String(seq),
    ...(grey === undefined ? {} : { 'X-Frame-Grey': grey }),
  },
  bytes: [10, 200],
});

describe('the grey levels beside the pupil threshold', () => {
  it('say each eye\'s pupil and iris under its shown name, and the image mean', () => {
    const line = saved().querySelector('.grey-levels');
    assert.match(line.textContent, /left pupil 2 · iris 20/);
    assert.match(line.textContent, /right pupil 3 · iris 18/);
    assert.match(line.textContent, /image mean 28/);
  });

  it('stand under a still image once, with the line that says what they are', () => {
    assert.equal(saved().querySelector('.threshold-note').textContent, THRESHOLD_NOTE);
    assert.equal(saved().querySelectorAll('.grey-levels').length, 1);
  });

  it('stand beside the pupil threshold\'s control on the stream, once', async () => {
    const live_monitor = await streaming([]);
    const nodes = card(live_monitor).querySelector('.plot').children;
    const at = (test) => nodes.findIndex(test);
    const control = at((node) => node.querySelector && node.querySelector('input[data-setting="pupil_threshold"]'));
    assert.ok(control >= 0);
    /* In the room kept under the control (.tracker-note-room). */
    const room = nodes[control + 1];
    assert.equal(room.className, 'tracker-note-room');
    assert.equal(room.children[0].className, 'grey-levels');
    assert.equal(room.children[1].textContent, THRESHOLD_NOTE);
    assert.equal(card(live_monitor).querySelectorAll('.grey-levels').length, 1);
  });

  it('name the camera\'s side where the rig does not say whose eye it is', () => {
    const line = saved({ eye_names_note: 'L and R are the sides of the camera image.' }).querySelector('.grey-levels');
    assert.match(line.textContent, /camera's left pupil 2 · iris 20/);
    assert.match(line.textContent, /camera's right pupil 3 · iris 18/);
  });

  it('say that no eye was found, and still the image mean', () => {
    const line = saved({ grey: { mean: 41.6, eyes: [] } }).querySelector('.grey-levels');
    assert.match(line.textContent, /no eye found/);
    assert.match(line.textContent, /image mean 42/);
  });

  it('show a dash for a region the image has no pixel of', () => {
    const line = saved({ grey: { mean: 28, eyes: [{ eye: 'left', pupil: null, iris: 20 }] } }).querySelector('.grey-levels');
    assert.match(line.textContent, /left pupil – · iris 20/);
  });

  it('are absent from a tracker that measures none', () => {
    const plain = saved({ shows_grey: undefined, threshold_note: undefined, grey: undefined });
    assert.equal(plain.querySelector('.grey-levels'), null);
    assert.equal(plain.querySelector('.threshold-note'), null);
  });

  it('follow each streamed frame, which brings its own', async () => {
    const live_monitor = await streaming([
      frame(1, JSON.stringify(GREY)),
      frame(2, JSON.stringify({ mean: 90, eyes: [{ eye: 'right', pupil: 12, iris: 70 }] })),
    ]);
    live_monitor.runFrames();
    await settle();
    live_monitor.runFrames();
    const line = card(live_monitor).querySelector('.grey-levels');
    assert.equal(line.textContent, 'right pupil 12 · iris 70   image mean 90');
  });

  it('wait for a frame on a stream that has sent none', async () => {
    const live_monitor = await streaming([]);
    assert.equal(card(live_monitor).querySelector('.grey-levels').textContent, 'Grey levels: no frame yet');
  });

  it('fail the frame, and say so, when they cannot be read', async () => {
    const live_monitor = await streaming([frame(1, '[1, 2]')]);
    live_monitor.runFrames();
    assert.equal(
      card(live_monitor).querySelector('.camera-live').textContent,
      'Camera stream failed: grey levels that are not an object: [1, 2]',
    );
  });
});

describe('the illuminator note', () => {
  it('is VPixx\'s advice, quietly, under a still image', () => {
    const note = saved({ illuminator_note: ILLUMINATOR_NOTE }).querySelector('.illuminator-note');
    assert.equal(note.textContent, ILLUMINATOR_NOTE);
    assert.match(note.className, /camera-setup-note/);
  });

  it('is under the illuminator\'s control on the stream, once', async () => {
    const live_monitor = await streaming([], { illuminator_note: ILLUMINATOR_NOTE });
    const nodes = card(live_monitor).querySelector('.plot').children;
    const control = nodes.findIndex((node) => node.querySelector && node.querySelector('input[data-setting="led_intensity"]'));
    assert.equal(nodes[control + 1].textContent, ILLUMINATOR_NOTE);
    assert.equal(card(live_monitor).querySelectorAll('.illuminator-note').length, 1);
  });

  it('is not there when the session sends none', () => {
    assert.equal(saved().querySelector('.illuminator-note'), null);
  });

  it('changes nothing: no request is sent for it', async () => {
    const sent = [];
    const live_monitor = loadLiveMonitor({
      staticState: null,
      search: '?token=abc',
      fetch: (url) => {
        if (url.startsWith('/api/state')) return response({ json: stateWith([still({ illuminator_note: ILLUMINATOR_NOTE })], { status: 'paused' }) });
        if (url.startsWith('/api/streams')) return response({ json: { gaze_traces: true, camera: true } });
        if (url.startsWith('/api/tracker')) sent.push(url);
        return pending();
      },
    });
    await settle();
    assert.equal(card(live_monitor).querySelector('.illuminator-note').textContent, ILLUMINATOR_NOTE);
    assert.deepEqual(sent, []);
  });
});

describe('the Calibration panel\'s two eyes', () => {
  const EYES = [
    { eye: 'left eye', role: 'read by the session', measured: '5 of 5', mean: '0.40°', worst: '0.90° at target 3', pupil: '90%', reflection: '85%' },
    { eye: 'right eye', role: 'not read', measured: '5 of 5', mean: '0.19°', worst: '0.30° at target 2', pupil: '100%', reflection: '100%' },
  ];
  const NOTE = 'The right eye, which this session does not read, fitted better: mean fitted error 0.19° against 0.40° for the left eye, with 5 of 5 targets measured. To read it, set eyetracker.eye: right in the rig file (and monocular: true to calibrate that eye alone).';
  const panel = (extra) => ({
    title: 'Calibration',
    data: { form: 'stat', value: 'calibrated', unit: '', secondary: 'eye: left · at 12 s', note: '', eye_results: EYES, ...extra },
  });
  const drawn = (extra) => card(loadLiveMonitor({ staticState: stateWith([panel(extra)]) }));
  const rows = (table) => table.querySelector('tbody').querySelectorAll('tr')
    .map((row) => [row.querySelector('th').textContent, ...row.querySelectorAll('td').map((cell) => cell.textContent)]);

  it('are side by side, each with what it is to the session', () => {
    const heads = drawn().querySelector('table.eye-results').querySelector('thead').querySelectorAll('th');
    assert.deepEqual(heads.slice(1).map((cell) => cell.textContent), ['left eyeread by the session', 'right eyenot read']);
    assert.deepEqual(heads.slice(1).map((cell) => cell.querySelector('.eye-role').textContent), ['read by the session', 'not read']);
  });

  it('show every number of each eye', () => {
    assert.deepEqual(rows(drawn().querySelector('table.eye-results')), [
      ['Targets measured', '5 of 5', '5 of 5'],
      ['Mean fitted error', '0.40°', '0.19°'],
      ['Worst fitted error', '0.90° at target 3', '0.30° at target 2'],
      ['Eye looks with a pupil', '90%', '100%'],
      ['With a pupil and a reflection', '85%', '100%'],
    ]);
  });

  it('say in one line when the eye not read fitted better, naming the rig fields', () => {
    const note = drawn({ eye_note: NOTE }).querySelector('.eye-note');
    assert.equal(note.textContent, NOTE);
    assert.match(note.textContent, /eyetracker\.eye: right/);
    assert.match(note.textContent, /monocular: true/);
  });

  it('say nothing without that line, and keep the verdict either way', () => {
    assert.equal(drawn().querySelector('.eye-note'), null);
    const withNote = drawn({ eye_note: NOTE });
    assert.equal(withNote.dataset.status, drawn().dataset.status);
  });

  it('mark the read eye\'s unmeasured targets', () => {
    const eyes = [{ ...EYES[0], measured: '4 of 5', status: 'critical' }, EYES[1]];
    const cells = drawn({ eye_results: eyes }).querySelector('tbody').querySelector('tr').querySelectorAll('td');
    assert.deepEqual(cells.map((cell) => cell.dataset.status), ['critical', undefined]);
  });

  it('show one column on a monocular rig', () => {
    const table = drawn({ eye_results: [EYES[0]] }).querySelector('table.eye-results');
    assert.equal(table.querySelector('thead').querySelectorAll('th').length, 2);
  });

  it('are shown with the fitted-gaze plot too', () => {
    const plot = drawn({
      form: 'scatter', series: [], targets: [], x_label: 'x', y_label: 'y', eye_note: NOTE,
    });
    assert.ok(plot.querySelector('table.eye-results'));
    assert.equal(plot.querySelector('.eye-note').textContent, NOTE);
  });

  it('are absent from a tracker that records no eyes', () => {
    assert.equal(drawn({ eye_results: undefined }).querySelector('table.eye-results'), null);
  });
});
