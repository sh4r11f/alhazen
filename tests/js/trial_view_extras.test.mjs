/* The Trial view's additions for alhazen 3.9: words drawn at their true size
 * and shapes in their own colours, the response strip (the trial's choices,
 * then what was chosen and the result's line, kept through the inter-trial
 * interval), the filmstrip of the trial's frames lit by /api/trial_state,
 * a stream strip, the readout's scale and counter, keyboard sets (no eye
 * tracker), and grouped means on a log axis.
 *
 * Run: node --test "tests/js/*.test.mjs"
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { SAVED_STATE, hostFor, loadLiveMonitor, settle } from './load_live_monitor.mjs';

function response({ status = 200, json, text = '', headers = {} }) {
  return {
    ok: status >= 200 && status < 300,
    status: status,
    json: async () => json,
    text: async () => text,
    headers: new Map(Object.entries(headers)),
  };
}
const pending = () => new Promise(() => {});
const plain = (value) => JSON.parse(JSON.stringify(value));

/* A keyboard 2AFC trial on a 40 × 30 dva screen: a fixation cross, a
 * coloured word stimulus shown only in the "stimulus" frame, a mask in the
 * "mask" frame. */
const VIEW = {
  trial_index: 7,
  attempt: 1,
  t: 50,
  screen: { width_dva: 40, height_dva: 30 },
  source: 'task',
  shapes: [
    { kind: 'circle', role: 'stimulus', name: 'fixation', center: [0, 0], radius: 0.2 },
    { kind: 'text', role: 'stimulus', name: 'word', at: [0, 2], text: 'RED', height_dva: 1.5,
      color: '#00ff00', phase: 'stimulus' },
    { kind: 'rect', role: 'stimulus', name: 'mask', center: [0, 2], size: [6, 2], phase: ['mask'] },
  ],
  undrawn: [],
  condition: { congruent: 0 },
  gaze: false,
  camera: null,
  choices: [
    { key: 'f', label: 'Red', correct: false },
    { key: 'j', label: 'Green', correct: true },
  ],
  frames: [
    { name: 'fixation', duration: '500 ms', event: 'FIXATION_ON' },
    { name: 'stimulus', duration: 'until response', event: 'STIMULUS_ON' },
    { name: 'mask', duration: '100 ms', event: 'MASK_ON' },
  ],
};

function drawn(view, setup) {
  const live_monitor = loadLiveMonitor();
  if (setup) setup(live_monitor);
  live_monitor.get('trialView').view = view;
  live_monitor.byId('trial-stage').clientWidth = 800;
  live_monitor.get('drawTrialStage')();
  return live_monitor;
}
const shapesOf = (live_monitor) => live_monitor.byId('trial-stage').querySelector('g.trial-shapes').children;

describe('shapes: true-size words, colours and frames', () => {
  it('draws a Text stimulus at its size in degrees, in its own colour', () => {
    const live_monitor = drawn(VIEW);
    const fit = live_monitor.get('trialView').fit;
    const text = live_monitor.byId('trial-stage').querySelector('text.trial-text');
    assert.ok(text, 'the word is drawn');
    // Its own text; the name is in its <title>, for hover.
    assert.equal(text.ownText, 'RED');
    assert.equal(text.querySelector('title').textContent, 'word');
    assert.equal(Number(text.getAttribute('x')), 20 * fit.scale);
    assert.equal(Number(text.getAttribute('y')), 13 * fit.scale);
    assert.match(text.getAttribute('style'), new RegExp('font-size: ' + 1.5 * fit.scale + 'px'));
    assert.match(text.getAttribute('style'), /fill: #00ff00/);
    assert.ok(text.classList.contains('coloured'));
    assert.equal(text.getAttribute('data-phase'), 'stimulus');
  });

  it('fills a coloured stimulus, outlines a coloured window, and ignores anything but #rrggbb', () => {
    const colourStyle = loadLiveMonitor().get('colourStyle');
    assert.equal(colourStyle({ kind: 'circle', role: 'stimulus' }, '#112233'), 'fill: #112233; stroke: #112233');
    assert.equal(colourStyle({ kind: 'circle', role: 'region' }, '#112233'), 'stroke: #112233');
    assert.equal(colourStyle({ kind: 'line', role: 'stimulus' }, '#112233'), 'stroke: #112233');
    const trialColour = loadLiveMonitor().get('trialColour');
    assert.equal(trialColour('#A0b0C0'), '#a0b0c0');
    assert.equal(trialColour('red'), null);
    assert.equal(trialColour('#fff; background: url(x)'), null);
    const live_monitor = drawn({ ...VIEW, shapes: [{ ...VIEW.shapes[0], color: 'red; x' }] });
    assert.equal(shapesOf(live_monitor)[0].getAttribute('style'), null);
  });

  it('fills the screen with its own background when the task sends one', () => {
    const live_monitor = drawn({ ...VIEW, screen: { ...VIEW.screen, color: '#808080' } });
    const screen = live_monitor.byId('trial-stage').querySelector('rect.trial-screen');
    assert.equal(screen.getAttribute('style'), 'fill: #808080');
  });

  it('shows every shape until the trial says which frame is on screen, then only that frame’s', () => {
    const live_monitor = drawn(VIEW);
    const off = () => shapesOf(live_monitor).filter((s) => s.classList.contains('off-phase')).map((s) => s.localName);
    assert.deepEqual(off(), []);
    live_monitor.get('takeTrialState')({ trial_index: 7, attempt: 1, phase: 'stimulus', values: {}, seq: 1 });
    assert.deepEqual(off(), ['polygon'], 'the mask is not on screen during the stimulus');
    live_monitor.get('takeTrialState')({ trial_index: 7, attempt: 1, phase: 'mask', values: {}, seq: 2 });
    assert.deepEqual(off(), ['text']);
    // A phase that is not one of the frames (the inter-trial interval): everything.
    live_monitor.get('takeTrialState')({ trial_index: 7, attempt: 1, phase: 'iti', values: {}, seq: 3 });
    assert.deepEqual(off(), []);
    // Another trial's state never filters this picture.
    live_monitor.get('takeTrialState')({ trial_index: 8, attempt: 1, phase: 'mask', values: {}, seq: 4 });
    assert.deepEqual(off(), []);
  });
});

describe('the filmstrip', () => {
  it('draws one small picture per frame with the shapes on screen in it', () => {
    const live_monitor = drawn(VIEW);
    const strip = live_monitor.byId('trial-frames');
    assert.equal(strip.hasAttribute('hidden'), false);
    const frames = strip.querySelectorAll('figure.trial-frame');
    assert.deepEqual(frames.map((f) => f.dataset.frame), ['fixation', 'stimulus', 'mask']);
    const kinds = frames.map((f) => f.querySelector('g.trial-shapes').children.map((s) => s.localName));
    assert.deepEqual(plain(kinds), [['circle'], ['circle', 'text'], ['circle', 'polygon']]);
    assert.deepEqual(frames.map((f) => f.querySelector('figcaption').textContent),
      ['fixation500 ms', 'stimulusuntil response', 'mask100 ms']);
    const svg = frames[0].querySelector('svg');
    assert.ok(Number(svg.getAttribute('width')) <= 96 && Number(svg.getAttribute('height')) <= 72);
  });

  it('lights the frame the trial is in, and keeps a state that came before its picture', () => {
    const live_monitor = drawn(null);
    live_monitor.get('takeTrialState')({ trial_index: 7, attempt: 1, phase: 'stimulus', values: {}, seq: 1 });
    live_monitor.get('trialView').view = VIEW;
    live_monitor.get('drawTrialStage')();
    const lit = () => live_monitor.byId('trial-frames').querySelectorAll('figure.trial-frame')
      .filter((f) => f.hasAttribute('aria-current')).map((f) => f.dataset.frame);
    assert.deepEqual(lit(), ['stimulus']);
    live_monitor.get('takeTrialState')({ trial_index: 7, attempt: 1, phase: 'mask', values: {}, seq: 2 });
    assert.deepEqual(lit(), ['mask']);
  });

  it('is hidden for a trial without frames, and for a procedure', () => {
    let live_monitor = drawn({ ...VIEW, frames: undefined });
    assert.equal(live_monitor.byId('trial-frames').hasAttribute('hidden'), true);
    live_monitor = drawn({ ...VIEW, procedure: { id: 1, title: 'Calibration' }, source: 'procedure' });
    assert.equal(live_monitor.byId('trial-frames').hasAttribute('hidden'), true);
    assert.equal(live_monitor.byId('trial-response').hasAttribute('hidden'), true);
  });
});

describe('the stream strip', () => {
  it('lists the items in order with the target and the probe marked', () => {
    const live_monitor = drawn({ ...VIEW, stream: [{ text: 'K' }, { text: 'W', mark: 'target' }, { text: 'X', mark: 'probe' }] });
    const items = live_monitor.byId('trial-stream').querySelectorAll('li.trial-stream-item');
    assert.deepEqual(items.map((i) => i.textContent), ['K', 'W', 'X']);
    assert.deepEqual(items.map((i) => i.dataset.mark || ''), ['', 'target', 'probe']);
    assert.equal(drawn(VIEW).byId('trial-stream').hasAttribute('hidden'), true);
  });
});

describe('the response strip', () => {
  const caps = (live_monitor) => live_monitor.byId('trial-response').querySelectorAll('span.trial-choice').map((c) => ({
    key: c.querySelector('kbd').textContent,
    label: (c.querySelector('span.trial-choice-label') || { textContent: '' }).textContent,
    correct: c.dataset.correct === 'true',
    chosen: c.dataset.chosen === 'true',
    verdict: c.dataset.verdict || '',
  }));
  const line = (live_monitor) => live_monitor.byId('trial-response').querySelector('p.trial-result-line').textContent;

  it('shows the choices with the correct one marked while the trial runs', () => {
    const live_monitor = drawn(VIEW);
    assert.equal(live_monitor.byId('trial-response').dataset.state, 'waiting');
    assert.deepEqual(caps(live_monitor), [
      { key: 'f', label: 'Red', correct: false, chosen: false, verdict: '' },
      { key: 'j', label: 'Green', correct: true, chosen: false, verdict: '' },
    ]);
    assert.equal(line(live_monitor), 'Waiting for the response…');
  });

  it('fills the chosen key, red when wrong, and keeps it through the interval until the next picture', () => {
    const live_monitor = drawn(VIEW);
    const svg = live_monitor.byId('trial-stage').querySelector('svg');
    const result = { outcome: 'WRONG', success: false, completed: true, chosen_key: 'f', chosen_label: 'Red',
      correct: false, rt_ms: 612.4, line: 'Red · wrong · RT 612 ms', values: {} };
    // A result alone, merged into the picture shown.
    live_monitor.get('takeTrialMessage')({ trial_index: 7, attempt: 1, result: result });
    assert.equal(live_monitor.byId('trial-response').dataset.state, 'answered');
    assert.deepEqual(caps(live_monitor).map((c) => [c.chosen, c.verdict]), [[true, 'wrong'], [false, '']]);
    assert.equal(line(live_monitor), 'Red · wrong · RT 612 ms');
    assert.equal(live_monitor.byId('trial-stage').querySelector('svg'), svg, 'the picture is not redrawn');
    // The inter-trial interval: a phase change does not clear it.
    live_monitor.get('takeTrialState')({ trial_index: 7, attempt: 1, phase: 'iti', values: {}, seq: 5 });
    assert.equal(line(live_monitor), 'Red · wrong · RT 612 ms');
    // A result for another trial is not merged.
    live_monitor.get('takeTrialMessage')({ trial_index: 6, result: { ...result, line: 'old' } });
    assert.equal(line(live_monitor), 'Red · wrong · RT 612 ms');
    // The next trial's picture clears it.
    live_monitor.get('takeTrialMessage')({ ...VIEW, trial_index: 8 });
    assert.equal(line(live_monitor), 'Waiting for the response…');
    assert.ok(caps(live_monitor).every((c) => !c.chosen));
  });

  it('takes the same picture republished with its result without redrawing the picture', () => {
    const live_monitor = drawn(VIEW);
    const svg = live_monitor.byId('trial-stage').querySelector('svg');
    live_monitor.get('takeTrialMessage')({ ...VIEW, result: { outcome: 'CORRECT', completed: true,
      chosen_key: 'j', chosen_label: 'Green', correct: true, rt_ms: 401, values: {} } });
    assert.equal(live_monitor.byId('trial-stage').querySelector('svg'), svg);
    assert.deepEqual(caps(live_monitor).map((c) => [c.chosen, c.verdict]), [[false, ''], [true, 'right']]);
    // No line from the session: one is built from the choice, verdict and RT.
    assert.equal(line(live_monitor), 'Green · correct · RT 401 ms');
  });

  it('tells gaze choices apart by label and shows a typed answer as its own cap', () => {
    const chosenChoice = loadLiveMonitor().get('chosenChoice');
    const gaze = [{ key: 'saccade', label: 'Left target', region: 'left' }, { key: 'saccade', label: 'Right target', region: 'right' }];
    assert.equal(chosenChoice(gaze, { chosen_key: 'saccade', chosen_label: 'Right target' }), 1);
    assert.equal(chosenChoice(gaze, { chosen_key: 'saccade' }), -1);
    assert.equal(chosenChoice(VIEW.choices, { chosen_label: 'Green' }), 1);
    assert.equal(chosenChoice(VIEW.choices, { chosen_key: 'space' }), -1);

    const typed = { ...VIEW, choices: [{ key: 'typed', label: 'Type the white letter' }] };
    const live_monitor = drawn(typed);
    live_monitor.get('takeTrialMessage')({ trial_index: 7, attempt: 1, result: { outcome: 'CORRECT', completed: true,
      chosen_key: 'typed', chosen_label: 'K', correct: true, line: 'K · correct', values: {} } });
    assert.deepEqual(caps(live_monitor), [
      { key: 'Typed', label: 'Type the white letter', correct: false, chosen: false, verdict: '' },
      { key: 'Typed', label: 'K', correct: false, chosen: true, verdict: 'right' },
    ]);
  });

  it('prints arrows as arrows and named keys as the controls do', () => {
    const choiceKeyText = loadLiveMonitor().get('choiceKeyText');
    assert.deepEqual(['left', 'right', 'up', 'down', 'space', 'f', '1', 'saccade'].map(choiceKeyText),
      ['←', '→', '↑', '↓', 'Space', 'f', '1', 'Saccade']);
  });

  it('says a trial with no response in words', () => {
    const resultLine = loadLiveMonitor().get('resultLine');
    assert.equal(resultLine({ outcome: 'NO_RESPONSE', completed: false, chosen_key: null, correct: null, rt_ms: null }),
      'No response');
  });
});

describe('the readout', () => {
  const READOUT = { name: 'contrast', label: 'Contrast', unit: '%', lo: 0.1, hi: 100, log: true, start: 50,
    group: '2 c/deg', record_key: 'threshold', history: [3, 5] };

  it('says the live value in the head and draws start, now and earlier trials on a log scale', () => {
    const live_monitor = drawn({ ...VIEW, readout: READOUT });
    assert.equal(live_monitor.byId('trial-counter').hasAttribute('hidden'), true, 'no value yet');
    live_monitor.byId('trial-readout').clientWidth = 428;
    live_monitor.get('takeTrialState')({ trial_index: 7, attempt: 1, phase: 'stimulus', values: { contrast: 10 }, seq: 1 });
    assert.equal(live_monitor.byId('trial-counter').textContent, 'Contrast 10 %');
    const host = live_monitor.byId('trial-readout');
    assert.equal(host.hasAttribute('hidden'), false);
    const live = host.querySelector('circle.readout-live');
    // 10 is two thirds of the way from 0.1 to 100 in log units: 14 + (2/3) × 400.
    assert.ok(Math.abs(Number(live.getAttribute('cx')) - (14 + (2 / 3) * 400)) < 1e-6);
    assert.equal(host.querySelectorAll('line.readout-history').length, 2);
    assert.ok(host.querySelector('path.readout-start'));
    assert.deepEqual(host.querySelector('div.readout-legend').children.map((c) => c.textContent),
      ['Contrast', 'Start', 'Now', 'Earlier trials (2 c/deg), 2']);
  });

  it('shows the final value once the result is in', () => {
    const live_monitor = drawn({ ...VIEW, readout: READOUT });
    live_monitor.get('takeTrialState')({ trial_index: 7, attempt: 1, phase: 'stimulus', values: { contrast: 10 }, seq: 1 });
    live_monitor.get('takeTrialMessage')({ trial_index: 7, attempt: 1, result: { outcome: 'DONE', completed: true,
      values: { threshold: 4.5 } } });
    assert.equal(live_monitor.byId('trial-counter').textContent, 'Contrast 4.50 %');
    assert.equal(live_monitor.byId('trial-readout').querySelector('circle.readout-live').dataset.final, 'true');
  });

  it('is a counter in the head alone when it has no range', () => {
    const live_monitor = drawn({ ...VIEW, readout: { name: 'alternations', label: 'Alternations', unit: '', lo: null, hi: null } });
    live_monitor.get('takeTrialState')({ trial_index: 7, attempt: 1, phase: 'stimulus', values: { alternations: 12 }, seq: 1 });
    assert.equal(live_monitor.byId('trial-counter').textContent, 'Alternations 12');
    assert.equal(live_monitor.byId('trial-readout').hasAttribute('hidden'), true);
  });
});

describe('keyboard sets', () => {
  it('hides the gaze line, the Trail menu and the camera, and says why', () => {
    const live_monitor = drawn(VIEW, (lm) => lm.get("state = { status: 'running', has_eye_tracker: false }"));
    const shown = (id) => !live_monitor.byId(id).hasAttribute('hidden');
    assert.equal(shown('trial-trail-label'), false);
    assert.equal(shown('trial-camera-panel'), false);
    assert.equal(shown('trial-status'), false);
    live_monitor.get('renderStreamSwitches')();
    assert.equal(shown('streams'), false);
    assert.equal(shown('streams-title'), false);
    assert.equal(live_monitor.byId('trial-set').textContent, 'Keyboard set: no eye tracker');
    assert.equal(live_monitor.byId('trial-view').dataset.keyboard, 'true');
    const legend = live_monitor.byId('trial-legend').children.map((i) => i.textContent);
    assert.ok(!legend.includes('Gaze') && !legend.includes('Trail'));
    // A failing stream is still said.
    live_monitor.get('trialView').problem = 'Trial stream failed: gone';
    live_monitor.get('paintGaze')();
    assert.equal(shown('trial-status'), true);
    assert.equal(live_monitor.byId('trial-status').textContent, 'Trial stream failed: gone');
  });

  it('keeps everything for a tracker set, and for an older server that does not say', () => {
    for (const tracker of ['true', 'undefined']) {
      const live_monitor = drawn({ ...VIEW, gaze: true }, (lm) => lm.get("state = { status: 'running', has_eye_tracker: " + tracker + ' }'));
      assert.equal(live_monitor.byId('trial-trail-label').hasAttribute('hidden'), false);
      assert.equal(live_monitor.byId('trial-camera-panel').hasAttribute('hidden'), false);
      assert.equal(live_monitor.byId('trial-set').hasAttribute('hidden'), true);
      assert.ok(live_monitor.byId('trial-legend').children.map((i) => i.textContent).includes('Gaze'));
    }
  });
});

describe('the trial-state channel', () => {
  async function livePage(states) {
    const queue = [...states];
    const live_monitor = loadLiveMonitor({
      staticState: null,
      search: '?token=abc',
      fetch: (url) => {
        if (url.startsWith('/api/state')) return response({ json: { ...SAVED_STATE, revision: 1, status: 'running' } });
        if (url.startsWith('/api/trial_state')) return queue.length ? queue.shift() : pending();
        if (url.startsWith('/api/trial?')) return pending();
        if (url.startsWith('/api/streams')) return response({ json: { gaze_traces: false, camera: false } });
        return pending();
      },
    });
    for (let i = 0; i < 4; i += 1) await settle();
    return live_monitor;
  }

  it('long-polls with the token and the last number it has, and takes each state', async () => {
    const live_monitor = await livePage([
      response({ json: { trial_index: 3, attempt: 1, phase: 'cue', values: { n: 1 }, seq: 9 } }),
      response({ status: 204 }),
    ]);
    const urls = live_monitor.fetches.map((f) => f.url).filter((u) => u.startsWith('/api/trial_state'));
    assert.deepEqual(urls.slice(0, 3), [
      '/api/trial_state?token=abc&after=0&wait_ms=2000',
      '/api/trial_state?token=abc&after=9&wait_ms=2000',
      '/api/trial_state?token=abc&after=9&wait_ms=2000',
    ]);
    assert.equal(live_monitor.get('trialView').live.phase, 'cue');
  });

  it('stops asking a server that has no such channel', async () => {
    const live_monitor = await livePage([response({ status: 404, text: 'not found' })]);
    const urls = live_monitor.fetches.map((f) => f.url).filter((u) => u.startsWith('/api/trial_state'));
    assert.equal(urls.length, 1);
    assert.equal(live_monitor.consoleErrors.length, 0);
  });
});

describe('grouped means on a log axis', () => {
  const DATA = {
    form: 'dots', y_label: 'RT (ms)', x_label: 'Set size', x_scale: 'log',
    groups: [1, 4, 16].map((n) => ({ label: String(n), mean: 500 + 10 * n, sem: 5, n: 8 })),
  };
  const centres = (host) => host.querySelectorAll('text.tick-text')
    .filter((t) => /^(1|4|16|a|b|c)$/.test(t.textContent)).map((t) => Number(t.getAttribute('x')));

  it('places the levels by the log of their value', () => {
    const live_monitor = loadLiveMonitor();
    const host = hostFor(live_monitor, 400);
    live_monitor.get('drawDots')(hostFor(live_monitor), host, DATA);
    const [a, b, c] = centres(host);
    // 4 is log-halfway between 1 and 16.
    assert.ok(Math.abs((b - a) - (c - b)) < 1e-6);
    assert.ok(host.querySelectorAll('text.axis-text').some((t) => t.textContent === 'Set size (log scale)'));
  });

  it('keeps even slots for levels that are not distinct positive numbers', () => {
    const logSlotShares = loadLiveMonitor().get('logSlotShares');
    assert.deepEqual(plain(logSlotShares(['1', '10', '100'])), [0, 0.5, 1]);
    assert.equal(logSlotShares(['0', '1']), null);
    assert.equal(logSlotShares(['a', 'b']), null);
    assert.equal(logSlotShares(['2', '2']), null);
    const live_monitor = loadLiveMonitor();
    const host = hostFor(live_monitor, 400);
    live_monitor.get('drawDots')(hostFor(live_monitor), host,
      { ...DATA, groups: ['a', 'b', 'c'].map((label, i) => ({ label: label, mean: i, sem: 0, n: 1 })) });
    const [a, b, c] = centres(host);
    assert.ok(Math.abs((b - a) - (c - b)) < 1e-6);
    assert.ok(!host.querySelectorAll('text.axis-text').some((t) => /log scale/.test(t.textContent)));
  });
});


describe('no-response strip regression (Stroop NCWd)', () => {
  it('does not fill a competing alternative for null chosen fields', () => {
    const live = drawn({ ...VIEW, choices: [
      { key: 'a', label: 'Red', correct: true },
      { key: 'l', label: 'Purple (competing)', correct: false },
    ], result: { outcome: 'NO_RESPONSE', completed: true, success: false,
      chosen_key: null, chosen_label: null, chosen_region: null, correct: null,
      line: 'No response · no response', rt_ms: null, values: {} } });
    const strip = live.byId('trial-response');
    assert.equal(strip.querySelectorAll('span.trial-choice').filter(c => c.dataset.chosen === 'true').length, 0);
    assert.equal(strip.querySelector('p.trial-result-line').textContent, 'No response · no response');
  });
});


describe('no-response planned mappings, every channel', () => {
  for (const [name, choices] of [
    ['Stroop', [{key:'a',label:'Red',correct:true},{key:'l',label:'Purple (competing)',correct:false}]],
    ['Treisman', [{key:'f',label:'Absent',correct:false},{key:'j',label:'Present',correct:true}]],
    ['Sperling', [{key:'typed',label:'Expected: W1M8',correct:null}]],
    ['saccade', [{key:'saccade',region:'left',label:'Left',correct:true}]],
  ]) {
    it(name + ' shows the outcome line without any filled choice', () => {
      const live=drawn({...VIEW, choices, result:{outcome:'NO_RESPONSE',completed:true,success:false,
        chosen_key:null,chosen_label:null,chosen_region:null,correct:null,rt_ms:null,
        line:'No response · no response',values:{}}});
      const strip=live.byId('trial-response');
      assert.equal(strip.querySelectorAll('span.trial-choice').filter(c=>c.dataset.chosen==='true').length,0);
      assert.equal(strip.querySelector('p.trial-result-line').textContent,'No response · no response');
    });
  }
});
