/* The operator's target map (live_monitor/assets/target_map.js): what it
 * draws of a validation's or calibration's targets, what it refuses to draw,
 * and that the live monitor keeps its plain plot for a payload without one. */
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import vm from 'node:vm';
import { Document } from './soft_dom.mjs';

const SOURCE = readFileSync(new URL('../../src/alhazen/live_monitor/assets/target_map.js', import.meta.url), 'utf8');

function load() {
  const document = new Document('<div id="map"></div>');
  const window = { document, JSON, Object, Array, String, Math, Number };
  window.window = window;
  vm.runInContext(SOURCE, vm.createContext(window), { filename: 'target_map.js' });
  return { TargetMap: window.TargetMap, document, host: document.querySelector('#map') };
}

const hit = (n, at, offset, error, state = 'collected') => ({ n, at, state, gaze: [at[0] + offset[0], at[1] + offset[1]], offset, error_deg: error });
const miss = (n, at, reason = '') => ({ n, at, state: 'missing', gaze: null, offset: null, error_deg: null, ...(reason ? { reason } : {}) });
const HV9 = [-10, 0, 10].flatMap((x, i) => [6, 0, -6].map((y, j) => [x, y, i * 3 + j + 1]));
const eye = (key, label, targets, more = {}) => ({ eye: key, label, targets, mean_deg: 0.25, worst_deg: 0.48, worst_target: 3, ...more });
const VALIDATION = {
  kind: 'validation', layout: 'HV9', unit: 'deg', limits: { mean_deg: 0.5, worst_deg: 1 },
  eyes: [eye('right', 'Right eye', HV9.map(([x, y, n]) => (n === 5 ? miss(n, [x, y], 'no gaze') : hit(n, [x, y], n === 3 ? [0.384, 0.288] : [0.1, -0.05], n === 3 ? 0.48 : 0.11))))],
};
const fire = (el, type, ev = {}) => (el.listeners?.[type] || el._listeners?.[type] || []).forEach((f) => f({ type, preventDefault() {}, ...ev }));
const targets = (host) => host.querySelectorAll('.tm-target');
const circleOf = (node) => { const c = node.querySelector('.tm-ring'); return [Number(c.getAttribute('cx')), Number(c.getAttribute('cy'))]; };

test('every target is drawn where it was: x to the right, y up, one scale for both', () => {
  const { TargetMap, host } = load();
  TargetMap.render(host, VALIDATION, { width: 600 });
  const spots = targets(host).map(circleOf);
  assert.equal(spots.length, 9);
  const by = (n) => spots[n - 1];
  assert.ok(by(1)[0] < by(4)[0] && by(4)[0] < by(7)[0], 'x grows to the right');
  assert.ok(by(1)[1] < by(2)[1] && by(2)[1] < by(3)[1], 'a higher target is nearer the top');
  const perDegX = (by(7)[0] - by(1)[0]) / 20;
  const perDegY = (by(3)[1] - by(1)[1]) / 12;
  assert.ok(Math.abs(perDegX - perDegY) < 0.01, 'the same px per degree across and up');
});

test('a layout that is not a grid keeps its own positions', () => {
  const { TargetMap, host } = load();
  const spots = [[0, 0], [-8.3, 2.7], [1.4, -6.5], [10.2, 2.3], [-3, -1]];
  TargetMap.render(host, { kind: 'validation', eyes: [eye('gaze', 'Gaze', spots.map((at, i) => hit(i + 1, at, [0.1, 0.1], 0.14)))] }, { width: 600 });
  const drawn = targets(host).map(circleOf);
  const scale = (drawn[3][0] - drawn[1][0]) / (10.2 + 8.3);
  spots.forEach((at, i) => {
    assert.ok(Math.abs((drawn[i][0] - drawn[0][0]) - at[0] * scale) < 0.02);
    assert.ok(Math.abs((drawn[0][1] - drawn[i][1]) - at[1] * scale) < 0.02);
  });
});

test('each target is a named button; a missed one has no gaze drawn and says so in words', () => {
  const { TargetMap, host } = load();
  TargetMap.render(host, VALIDATION, { width: 600 });
  const all = targets(host);
  assert.equal(all[2].getAttribute('aria-label'), 'Target 3: 0.48° off, 0.384° right, 0.288° up');
  assert.equal(all[2].getAttribute('role'), 'button');
  assert.equal(all[2].getAttribute('tabindex'), '0');
  assert.equal(all[4].dataset.state, 'missing');
  assert.equal(all[4].getAttribute('aria-label'), 'Target 5: no gaze measured (no gaze)');
  assert.equal(all[4].querySelector('.tm-gaze'), null);
  assert.ok(all[4].querySelector('.tm-miss'));
  assert.equal(all[4].querySelector('.tm-value').textContent, 'missed');
  assert.match(host.querySelector('.tm-field-head').textContent, /HV9 points \/ 8 of 9 measured/);
});

test('the offset is drawn in its own direction, at one stated scale on every target', () => {
  const { TargetMap, host } = load();
  TargetMap.render(host, VALIDATION, { width: 600 });
  const third = targets(host)[2];
  const [cx, cy] = circleOf(third);
  const gaze = third.querySelector('.tm-gaze');
  assert.ok(Number(gaze.getAttribute('cx')) > cx, 'right of the target');
  assert.ok(Number(gaze.getAttribute('cy')) < cy, 'above the target');
  assert.equal(TargetMap.ringDeg(TargetMap.usable(VALIDATION)), 1, 'the ring holds the worst limit');
  assert.match(host.querySelector('.tm-key-scale').textContent, /ring is 1°/);
});

test('choosing a target, by click or keys, fills the loupe; Find worst chooses the worst', () => {
  const { TargetMap, host } = load();
  TargetMap.chosen.validation = { eye: 0, n: null };
  TargetMap.render(host, VALIDATION, { width: 600 });
  assert.match(host.querySelector('.tm-loupe-head').textContent, /Target 3/, 'the worst, until one is chosen');
  fire(targets(host)[0], 'click');
  assert.equal(targets(host)[0].getAttribute('aria-pressed'), 'true');
  assert.match(host.querySelector('.tm-loupe-head').textContent, /Target 1/);
  fire(targets(host)[0], 'keydown', { key: 'ArrowRight' });
  assert.equal(targets(host)[1].getAttribute('aria-pressed'), 'true');
  fire(targets(host)[4], 'keydown', { key: 'Enter' });
  assert.match(host.querySelector('.tm-loupe').textContent, /No gaze was measured on this target: no gaze/);
  assert.equal(host.querySelector('.tm-loupe .tm-gaze'), null);
  fire(host.querySelector('.tm-worst'), 'click');
  assert.equal(targets(host)[2].getAttribute('aria-pressed'), 'true');
  const loupe = host.querySelector('.tm-loupe').textContent;
  assert.match(loupe, /Target 3/);
  assert.match(loupe, /0\.480°/);
  assert.match(loupe, /0\.384° right · 0\.288° up/);
  assert.match(loupe, /Outer ring 1°/);
});

test('the choice survives the panel being redrawn with the next state', () => {
  const { TargetMap, host } = load();
  TargetMap.chosen.validation = { eye: 0, n: 3 };
  TargetMap.render(host, JSON.parse(JSON.stringify(VALIDATION)), { width: 600 });
  assert.equal(targets(host)[2].getAttribute('aria-pressed'), 'true');
});

test('two eyes are two maps behind two named buttons, never one drawn as the other', () => {
  const { TargetMap, host } = load();
  const left = [hit(1, [0, 0], [0.1, 0], 0.1), hit(2, [5, 0], [0, 0.2], 0.2)];
  const right = [hit(1, [0, 0], [-0.3, 0], 0.3), miss(2, [5, 0])];
  const map = { kind: 'calibration', layout: 'HV5', fitted: true, limits: null, eyes: [
    eye('left', 'Left eye', left, { mean_deg: 0.15, worst_deg: 0.2, worst_target: 2 }),
    eye('right', 'Right eye', right, { mean_deg: 0.3, worst_deg: 0.3, worst_target: 1 }),
  ] };
  TargetMap.chosen.calibration = { eye: 0, n: null };
  TargetMap.render(host, map, { width: 600 });
  const tabs = host.querySelectorAll('.tm-eye');
  assert.deepEqual(tabs.map((b) => [b.textContent, b.getAttribute('aria-pressed')]), [['Left eye', 'true'], ['Right eye', 'false']]);
  assert.match(host.querySelector('.tm-map').getAttribute('aria-label'), /Left eye/);
  assert.match(host.querySelector('.tm-key').textContent, /Fitted gaze/);
  fire(tabs[1], 'click');
  assert.match(host.querySelector('.tm-map').getAttribute('aria-label'), /Right eye/);
  assert.equal(targets(host)[1].dataset.state, 'missing');
  assert.match(host.querySelector('.tm-totals').textContent, /0\.300°/);
});

test('mean and worst are the session’s numbers, flagged in words when over their limits', () => {
  const { TargetMap, host } = load();
  const map = JSON.parse(JSON.stringify(VALIDATION));
  map.eyes[0].mean_deg = 0.7;
  TargetMap.render(host, map, { width: 600 });
  const [mean, worst, missed] = host.querySelectorAll('.tm-totals div');
  assert.equal(mean.dataset.over, 'true');
  assert.match(mean.textContent, /0\.700°.*limit 0\.50°/);
  assert.equal(worst.dataset.over, undefined);
  assert.match(worst.textContent, /0\.480°.*target 3/);
  assert.match(missed.textContent, /1/);
});

test('a map without usable positions is refused, and nothing is drawn', () => {
  const { TargetMap, host } = load();
  for (const bad of [null, {}, { eyes: [] }, { eyes: [{ targets: [] }] },
    { eyes: [{ targets: [{ n: 1, at: null }] }] }, { eyes: [{ targets: [{ n: 1, at: [0, 'x'] }] }] }]) {
    assert.equal(TargetMap.usable(bad), null);
    assert.equal(TargetMap.render(host, bad, {}), null);
  }
  assert.equal(host.innerHTML, '');
});

test('a target said to be collected but sent with no offset is missing, not guessed', () => {
  const { TargetMap } = load();
  const view = TargetMap.usable({ eyes: [{ targets: [{ n: 1, at: [0, 0], state: 'collected', offset: null, error_deg: null }] }] });
  assert.equal(view.eyes[0].targets[0].state, 'missing');
  assert.equal(view.eyes[0].mean, null);
});

test('a walk in progress: each state its own mark, at the place it is given', () => {
  const { TargetMap, host } = load();
  const walk = [{ n: 1, at: [0, 0], state: 'collected' }, { n: 2, at: [5, 0], state: 'active' }, { n: 3, at: [5, 5], state: 'pending' }];
  host.innerHTML = '<svg>' + TargetMap.progress(walk, (at) => [100 + at[0] * 20, 100 - at[1] * 20], 30) + '</svg>';
  const drawn = host.querySelectorAll('.tm-target');
  assert.deepEqual(drawn.map((g) => g.dataset.state), ['collected', 'active', 'pending']);
  assert.deepEqual(drawn.map(circleOf), [[100, 100], [200, 100], [200, 0]]);
  assert.ok(drawn[0].querySelector('.tm-tick') && !drawn[1].querySelector('.tm-tick'));
  assert.ok(drawn[1].querySelector('.tm-halo') && !drawn[2].querySelector('.tm-halo'));
  assert.deepEqual(drawn.map((g) => g.querySelector('title').textContent),
    ['Target 1: collected', 'Target 2: on the subject’s screen', 'Target 3: to come']);
  assert.equal(TargetMap.progress(undefined, () => [0, 0], 30), '');
  assert.equal(TargetMap.progress([], () => [0, 0], 30), '');
});
