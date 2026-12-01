/* The staircase block in Task settings: weighted steps, the reversals left
 * out of the threshold, and a start for each interleaved staircase.
 *
 * The fields are made from the task's schema; STAIRCASE is what
 * StaircaseConfig (paradigms/config.py) answers as its JSON schema on this
 * branch.
 */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { answersFrom, fixture, loadWorkspace } from './load_workspace.mjs';

const STAIRCASE = {"additionalProperties":false,"description":"A transformed up-down staircase over one condition parameter.","properties":{"parameter":{"title":"Parameter","type":"string"},"start":{"title":"Start","type":"number"},"step":{"title":"Step","type":"number"},"n_up":{"default":1,"title":"N Up","type":"integer"},"n_down":{"default":2,"title":"N Down","type":"integer"},"step_up":{"anyOf":[{"type":"number"},{"type":"null"}],"default":null,"title":"Step Up"},"step_down":{"anyOf":[{"type":"number"},{"type":"null"}],"default":null,"title":"Step Down"},"discard_reversals":{"default":4,"title":"Discard Reversals","type":"integer"},"n_reversals":{"anyOf":[{"type":"integer"},{"type":"null"}],"default":null,"title":"N Reversals"},"n_trials":{"anyOf":[{"type":"integer"},{"type":"null"}],"default":null,"title":"N Trials"},"min_value":{"anyOf":[{"type":"number"},{"type":"null"}],"default":null,"title":"Min Value"},"max_value":{"anyOf":[{"type":"number"},{"type":"null"}],"default":null,"title":"Max Value"},"interleave_by":{"anyOf":[{"type":"string"},{"type":"null"}],"default":null,"title":"Interleave By"},"starts":{"anyOf":[{"additionalProperties":{"type":"number"},"type":"object"},{"type":"null"}],"default":null,"title":"Starts"}},"required":["parameter","start","step"],"title":"StaircaseConfig","type":"object"};

async function staircaseFields() {
  const fx = fixture('current');
  fx.task_schema.$defs.StaircaseConfig = STAIRCASE;
  const page = await loadWorkspace({answer: answersFrom(fx)});
  assert.deepEqual(page.problems(), []);
  const all = page.window.O5.task().flatMap((s) => s.fields);
  const field = (k) => all.find((d) => d.path === 'paradigm.staircase.' + k);
  const pick = (kind) => { const v = {paradigm: {kind, staircase: null, quest: null}}; all.find((d) => d.path === 'paradigm.kind').onChange(v); return v; };
  return {page, field, pick};
}

test('a new staircase block leaves out four reversals and steps by the step size', async () => {
  const {page, field, pick} = await staircaseFields();
  const s = pick('staircase').paradigm.staircase;
  assert.equal(s.discard_reversals, 4);
  assert.equal(s.step_up, null);
  assert.equal(s.step_down, null);
  assert.equal(s.starts, null);
  assert.equal(field('discard_reversals').label, 'First reversals left out of the threshold');
  assert.equal(field('step_up').label, 'Step up');
  assert.equal(field('step_up').none, 'The step size');
  assert.equal(page.U.check(field('step_up'), 0), 'The step up must be more than 0.');
  assert.equal(page.U.check(field('step_down'), 0.1), '');
  assert.equal(page.U.check(field('discard_reversals'), -1), 'The number of reversals left out must be 0 or more.');
});

test('2 down, 1 up is said to converge on 70.7%', async () => {
  const {field} = await staircaseFields();
  assert.match(field('n_down').hint, /70\.7%/);
  assert.doesNotMatch(field('n_down').hint, /71%/);
});

test('a start for each staircase is offered only when they are interleaved, and is a map of numbers', async () => {
  const {field, pick} = await staircaseFields();
  const v = pick('staircase'), starts = field('starts');
  assert.equal(starts.label, 'Starting value of each staircase');
  assert.equal(starts.when(v), false);
  v.paradigm.staircase.interleave_by = 'start';
  assert.equal(starts.when(v), true);
  assert.equal(starts.check(null), '');
  assert.equal(starts.check({easy: 0.9, hard: 0.1}), '');
  assert.match(starts.check({easy: 'high'}), /a map from a level to a number/);
  assert.match(starts.check([0.9, 0.1]), /a map from a level to a number/);
});

test('every dialog is drawn on the staircase schema of this branch', async () => {
  const {page} = await staircaseFields();
  for (const name of Object.keys(page.U.dialogs)) { await page.open(name); page.close(); }
  assert.deepEqual(page.problems(), []);
});
