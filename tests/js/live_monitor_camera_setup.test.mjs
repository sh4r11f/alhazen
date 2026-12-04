/* The Camera panel on a TRACKPixx3: the mark on each corneal reflection, the
 * three states of an eye, the suggested iris size with its button, the steps
 * of 2 and of 10, the guidance, and the set-up's quiet lines.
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
const ok = (json) => ({ ok: true, status: 200, json: async () => json, text: async () => '', headers: { get: () => null } });

const SUGGESTION = {
  px: 157,
  text: 'Suggested: 157 px (12 mm iris, 50 mm lens at 60 cm, as the device reports them)',
  guidance: 'Fit the circle to the outer edge of the iris, not the pupil.',
  note: null,
};
const IRIS = { setting: 'iris_size_px', label: 'Iris size', unit: 'px', min: 1, max: 512, step: 2, coarse_step: 10, value: 90 };
const streamed = (extra) => ({
  title: 'Camera',
  data: { form: 'image', stream: true, controls: [IRIS], iris_suggestion: SUGGESTION, ...extra },
});
const still = (extra) => ({
  title: 'Camera',
  data: {
    form: 'image', pixels: Buffer.alloc(32).toString('base64'), width: 8, height: 4, marks_eyes: true,
    ...extra,
  },
});

async function livePage(panel, sent) {
  const live_monitor = loadLiveMonitor({
    staticState: null,
    search: '?token=abc',
    fetch: (url, init) => {
      if (url.startsWith('/api/state')) return ok(stateWith([panel], { status: 'paused' }));
      if (url.startsWith('/api/streams')) return ok({ gaze_traces: true, camera: true });
      if (url.startsWith('/api/tracker')) { sent.push(JSON.parse(init.body)); return ok({}); }
      return pending();
    },
  });
  await settle();
  return live_monitor;
}
const button = (live_monitor, text) =>
  grid(live_monitor).querySelectorAll('button').find((node) => node.textContent === text);

describe('the corneal reflection on the camera image', () => {
  const eyes = [
    { eye: 'left', x: 2, y: 1.5, iris_px: 3, reflection: [2.5, 1.25] },
    { eye: 'right', x: 6, y: 2, iris_px: 3, reflection: null },
  ];

  it('marks the reflection the tracker took, apart from the iris circle', () => {
    const svg = card(loadLiveMonitor({ staticState: stateWith([still({ eyes: eyes, marks_reflections: true })]) }))
      .querySelector('svg.camera-eyes');
    const marks = svg.querySelectorAll('rect');
    assert.equal(marks.length, 1);
    assert.equal(marks[0].getAttribute('class'), 'camera-reflection');
    // Centred on the reflection, in the image's own px.
    const half = Number(marks[0].getAttribute('width')) / 2;
    assert.equal(Number(marks[0].getAttribute('x')) + half, 2.5);
    assert.equal(Number(marks[0].getAttribute('y')) + half, 1.25);
    assert.equal(marks[0].getAttribute('transform'), 'rotate(45 2.5 1.25)');
  });

  it('draws a pupil without a reflection dashed, and one with it solid', () => {
    const svg = card(loadLiveMonitor({ staticState: stateWith([still({ eyes: eyes, marks_reflections: true })]) }))
      .querySelector('svg.camera-eyes');
    const circles = svg.querySelectorAll('circle').map((node) => node.getAttribute('class'));
    assert.deepEqual(circles, ['camera-eye', 'camera-eye camera-eye-no-reflection']);
  });

  it('explains the mark in the key only where the tracker reads reflections', () => {
    const withMarks = card(loadLiveMonitor({ staticState: stateWith([still({ eyes: eyes, marks_reflections: true })]) }));
    assert.match(withMarks.querySelector('.legend-slot').textContent, /Corneal reflection the tracker took/);
    assert.match(withMarks.querySelector('.legend-slot').textContent, /The iris the tracker is looking for/);
    const plain = [{ eye: 'left', x: 2, y: 1.5, iris_px: 3 }];
    const without = card(loadLiveMonitor({ staticState: stateWith([still({ eyes: plain })]) }));
    assert.doesNotMatch(without.querySelector('.legend-slot').textContent, /Corneal reflection/);
    // A tracker that does not read it: a solid circle and no mark, as before.
    const svg = without.querySelector('svg.camera-eyes');
    assert.equal(svg.querySelectorAll('rect').length, 0);
    assert.deepEqual(svg.querySelectorAll('circle').map((node) => node.getAttribute('class')), ['camera-eye']);
  });
});

describe('the iris size control', () => {
  it('shows the suggestion, the guidance and no note when the held value is near', async () => {
    const live_monitor = await livePage(streamed({}), []);
    const box = card(live_monitor).querySelector('.iris-suggestion');
    assert.match(box.textContent, /Suggested: 157 px \(12 mm iris, 50 mm lens at 60 cm, as the device reports them\)/);
    assert.equal(box.querySelector('.iris-guidance').textContent, 'Fit the circle to the outer edge of the iris, not the pupil.');
    assert.equal(box.querySelector('.iris-note'), null);
  });

  it('applies the suggestion only when its button is pressed', async () => {
    const sent = [];
    const live_monitor = await livePage(streamed({}), sent);
    assert.deepEqual(sent, []);
    button(live_monitor, 'Apply 157 px').onclick();
    await settle();
    assert.deepEqual(sent.map((body) => [body.setting, body.value]), [['iris_size_px', 157]]);
  });

  it('steps by 2 and by 10, and takes a typed value', async () => {
    const sent = [];
    const live_monitor = await livePage(streamed({}), sent);
    button(live_monitor, '+').onpointerdown({ button: 0 });
    button(live_monitor, '+10').onpointerdown({ button: 0 });
    button(live_monitor, '−10').onpointerdown({ button: 0 });
    button(live_monitor, '−').onpointerdown({ button: 0 });
    const input = grid(live_monitor).querySelector('input[data-setting="iris_size_px"]');
    assert.equal(input.type, 'number');
    /* Any whole number is a valid entry, not only every second one. */
    assert.equal(Number(input.step), 1);
    input.value = '160';
    input.onchange();
    await settle();
    assert.deepEqual(sent.map((body) => body.value), [92, 102, 92, 90, 160]);
  });

  it('says quietly when the held value is far from the suggestion', async () => {
    const note = 'The device holds 90 px, under 70% of the suggested 157 px.';
    const live_monitor = await livePage(streamed({ iris_suggestion: { ...SUGGESTION, note: note } }), []);
    assert.equal(card(live_monitor).querySelector('.iris-note').textContent, note);
  });

  it('offers no button where there is no suggestion, and says why', async () => {
    const why = 'No suggestion: the starting value is for a 12 mm human iris, and this rig says species: nhp.';
    const live_monitor = await livePage(streamed({ iris_suggestion: { ...SUGGESTION, px: null, text: why } }), []);
    assert.match(card(live_monitor).querySelector('.iris-suggestion').textContent, /species: nhp/);
    assert.equal(card(live_monitor).querySelector('.iris-suggestion-apply'), null);
  });

  it('is inert on a saved page', () => {
    const live_monitor = loadLiveMonitor({ staticState: stateWith([streamed({})]) });
    assert.equal(card(live_monitor).querySelector('.iris-suggestion-apply').disabled, true);
    assert.equal(button(live_monitor, '+10').disabled, true);
  });

  it('a setting without a coarse step keeps its two buttons', async () => {
    const plain = { ...IRIS, setting: 'led_intensity', label: 'IR', coarse_step: undefined };
    const live_monitor = await livePage(streamed({ controls: [plain], iris_suggestion: undefined }), []);
    assert.deepEqual(
      card(live_monitor).querySelector('.tracker-control').querySelectorAll('button').map((node) => node.textContent),
      ['−', '+'],
    );
    assert.equal(card(live_monitor).querySelector('.iris-suggestion'), null);
  });
});

describe('the camera set-up notes', () => {
  const limits = 'search limits set: left eye [10, 20, 300, 200], right eye [0, 0, 0, 0]';
  const species = 'eyetracker.species is not set: the TRACKPixx3 keeps whatever species mode it holds, and that cannot be read back. To state it, set eyetracker.species to human, or nhp for a monkey';

  it('say the search limits and an unset species under the controls, on the stream and on a still', async () => {
    const live = await livePage(streamed({ search_limits_note: limits, species_note: species }), []);
    assert.deepEqual(card(live).querySelectorAll('.camera-setup-note').map((node) => node.textContent), [limits, species]);
    const saved = loadLiveMonitor({ staticState: stateWith([still({ search_limits_note: limits, species_note: species })]) });
    assert.deepEqual(card(saved).querySelectorAll('.camera-setup-note').map((node) => node.textContent), [limits, species]);
  });

  it('say nothing when there is nothing to say', async () => {
    const live = await livePage(streamed({}), []);
    assert.equal(card(live).querySelector('.camera-setup-note'), null);
  });
});
