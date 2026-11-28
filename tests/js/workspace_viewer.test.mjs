/* A launch without trials (Demo, Record movies): Live session says what the launch does, not "Waiting for the first trial".
 *
 * Live session is drawn with a Demo running, then with a Simulate running: the Demo has its display, its keys and its
 * screenshots where the Simulate has the trial view and its counters. */
import test from 'node:test';
import assert from 'node:assert/strict';
import {loadWorkspace, answersFrom, fixture} from './load_workspace.mjs';

const RUN = 'a'.repeat(32);
const VIEWER = {kind: 'demo', showing: {name: 'coh-0.35-up', index: 1, count: 2},
  keys: [{key: '1', does: 'coh-0.35-up'}, {key: 'S', does: 'save a screenshot'}, {key: 'ESC or Q', does: 'quit'}],
  written: ['/state/runs/a/media/coh-0.35-up-01.png'], clips: []};
const text = (html) => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');

async function running(mode, detail = {}) {
  const fx = fixture('current'), pid = fx.experiments.projects[0].id;
  const launch = {id: RUN, project: pid, mode, status: 'running', started: new Date().toISOString(), finished: null, subject: '', session: 1, parameter_set: 'task'};
  fx.experiments.active = RUN;
  fx.sessions.launches = [launch];
  const page = await loadWorkspace({answer: answersFrom(fx, (path, body) => {
    if (body !== undefined) return {status: 'ok'};
    if (path.startsWith(`/api/runs/${RUN}/monitor`)) return {seq: {}, trial: null};
    if (path.startsWith(`/api/runs/${RUN}/live`)) return {available: false};
    if (path.startsWith(`/api/runs/${RUN}`)) return Object.assign({}, launch, {log: '', command: ['python', 'run.py'], artifacts: [], viewer: null}, detail);
    throw Object.assign(new Error('Not found'), {status: 404});
  })});
  return page.go('#/live');
}

test('a running Demo shows its display, its keys and its screenshots, and no trial counters', async () => {
  const page = await running('demo', {viewer: VIEWER, artifacts: [{path: 'media/coh-0.35-up-01.png'}]});
  const out = text(page.main());
  assert.match(out, /Display now showing/);
  assert.match(out, /coh-0\.35-up 1 of 2/);
  assert.match(out, /ESC or Q quit/);
  assert.match(out, /Screenshots saved/);
  assert.match(out, /coh-0\.35-up-01\.png/);
  for (const not of [/Waiting for the first trial/, /trial\s+[–-]\s+of/i, /Fixation breaks/, /Frame drops/, /Correct/, /Reward/])
    assert.doesNotMatch(out, not);
  assert.deepEqual(page.problems(), []);
});

test('a Demo of a project whose alhazen does not print its display says so, and still lists its keys', async () => {
  const page = await running('demo', {viewer: Object.assign({}, VIEWER, {showing: null})});
  const out = text(page.main());
  assert.match(out, /Not reported by this alhazen/);
  assert.match(out, /ESC or Q quit/);
  assert.doesNotMatch(out, /Waiting for the first trial|Fixation breaks/);
});

test('a movie run shows its clips', async () => {
  const page = await running('movie', {viewer: {kind: 'movie', showing: null, keys: [], written: [], clips: [{path: '/m/fixation-hold.mp4', seconds: 0.5}]}});
  const out = text(page.main());
  assert.match(out, /Clips saved/);
  assert.match(out, /fixation-hold\.mp4/);
  assert.doesNotMatch(out, /Waiting for the first trial|Fixation breaks/);
});

test('a running Simulate has the framed monitor and its counters, not a viewer', async () => {
  const page = await running('simulate');
  const out = text(page.main());
  assert.match(out, /Fixation breaks/);
  assert.match(out, /Frame drops/);
  assert.equal(page.document.querySelectorAll('[data-live="viewer"]').length, 0);
  assert.match(page.main(), /data-mon-frame/);
});

test('only a Demo, a movie and a script are read as launches without trials', async () => {
  const page = await loadWorkspace({hash: '#/setup', answer: answersFrom(fixture('current'))});
  for (const m of ['run', 'test', 'simulate', 'training', 'measure', undefined, null, '']) assert.equal(page.B.trialMode(m), true, String(m));
  for (const m of ['demo', 'movie', 'preview']) assert.equal(page.B.trialMode(m), false, m);
});
