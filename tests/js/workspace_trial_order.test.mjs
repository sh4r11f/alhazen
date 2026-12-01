/* Task settings for trial order: where a trial that did not complete comes
 * back, conditions balanced over time, the other factors under an adaptive
 * method, a random recorded start for the method of adjustment, and a
 * recycled trial paid once.
 *
 * The fields are made from the task's schema; the properties added here are
 * what SchedulerConfig, AdjustmentConfig (paradigms/config.py) and
 * RewardPolicy (task/reward_policy.py) answer on this branch.
 */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { answersFrom, fixture, loadWorkspace } from './load_workspace.mjs';

const SCHEDULER = {
  retry: {default: 'end', enum: ['end', 'random_later'], title: 'Retry', type: 'string'},
  retry_min_distance: {default: 2, title: 'Retry Min Distance', type: 'integer'},
  balance_over_time: {default: false, title: 'Balance Over Time', type: 'boolean'},
  balance_other_factors: {default: false, title: 'Balance Other Factors', type: 'boolean'},
  adjustment: {anyOf: [{$ref: '#/$defs/AdjustmentConfig'}, {type: 'null'}], default: null},
};
const ADJUSTMENT = {additionalProperties: false, properties: {start_parameter: {title: 'Start Parameter', type: 'string'}, start_min: {title: 'Start Min', type: 'number'}, start_max: {title: 'Start Max', type: 'number'}}, required: ['start_parameter', 'start_min', 'start_max'], title: 'AdjustmentConfig', type: 'object'};
const REWARD = {additionalProperties: false, properties: {scale: {default: 1.0, minimum: 0, title: 'Scale', type: 'number'}, pay_recycled_once: {default: false, title: 'Pay Recycled Once', type: 'boolean'}}, title: 'RewardPolicy', type: 'object'};

async function fields() {
  const fx = fixture('current');
  const defs = fx.task_schema.$defs;
  Object.assign(defs.SchedulerConfig.properties, SCHEDULER);
  defs.AdjustmentConfig = ADJUSTMENT;
  defs.RewardPolicy = REWARD;
  fx.task_schema.properties.reward = {$ref: '#/$defs/RewardPolicy', default: {scale: 1.0, pay_recycled_once: false}};
  Object.assign(fx.task_schema.properties.paradigm.default, {retry: 'end', retry_min_distance: 2, balance_over_time: false, balance_other_factors: false, adjustment: null});
  const page = await loadWorkspace({answer: answersFrom(fx)});
  assert.deepEqual(page.problems(), []);
  const all = page.window.O5.task().flatMap((s) => s.fields);
  const field = (k) => all.find((d) => d.path === k);
  const values = (kind, more = {}) => {
    const v = {paradigm: {kind, staircase: null, quest: null, retry: 'end', retry_min_distance: 2, balance_over_time: false, balance_other_factors: false, adjustment: null, ...more}};
    return v;
  };
  return {page, field, values};
}

test('where a trial that did not complete comes back is offered for the queued methods only', async () => {
  const {page, field, values} = await fields();
  const retry = field('paradigm.retry'), distance = field('paradigm.retry_min_distance');
  assert.equal(retry.label, 'A trial that did not complete comes back');
  assert.equal(retry.options.map((o) => o[0]).join(), 'end,random_later');
  assert.equal(retry.when(values('constant')), true);
  assert.equal(retry.when(values('staircase')), false);
  assert.equal(distance.when(values('constant')), false);
  assert.equal(distance.when(values('constant', {retry: 'random_later'})), true);
  assert.equal(page.U.check(distance, -1), 'The number of trials must be 0 or more.');
  assert.equal(page.U.check(distance, 0), '');
});

test('balancing over time is for the queued methods, the other conditions for the adaptive ones', async () => {
  const {field, values} = await fields();
  const time = field('paradigm.balance_over_time'), others = field('paradigm.balance_other_factors');
  assert.equal(time.label, 'Every condition once before any comes again');
  assert.equal(others.label, 'Balance the task’s other conditions');
  assert.equal(time.when(values('sequence')), true);
  assert.equal(time.when(values('questplus')), false);
  assert.equal(others.when(values('sequence')), false);
  assert.equal(others.when(values('questplus')), true);
});

test('changing the method clears what the new method refuses', async () => {
  const {field, values} = await fields();
  const kind = field('paradigm.kind');
  const v = values('staircase', {retry: 'random_later', balance_over_time: true, adjustment: {start_parameter: 'start', start_min: 0, start_max: 1}});
  kind.onChange(v);
  assert.equal(v.paradigm.retry, 'end');
  assert.equal(v.paradigm.balance_over_time, false);
  assert.equal(v.paradigm.adjustment, null);
  const w = values('constant', {balance_other_factors: true});
  kind.onChange(w);
  assert.equal(w.paradigm.balance_other_factors, false);
});

test('a random recorded start is offered for the method of adjustment', async () => {
  const {field, values} = await fields();
  const block = field('paradigm.adjustment');
  assert.equal(block.label, 'Starting value of each trial');
  assert.equal(block.when(values('adjustment')), true);
  assert.equal(block.when(values('constant')), false);
  assert.equal(field('paradigm.adjustment.start_parameter').label, 'Condition parameter that holds the start');
  const high = field('paradigm.adjustment.start_max');
  const v = values('adjustment', {adjustment: {start_parameter: 'start', start_min: 0.5, start_max: 0.2}});
  assert.equal(high.check(0.2, v), 'The highest start must be above the lowest.');
  assert.equal(high.check(0.9, v), '');
});

test('paying a recycled trial once has a plain name, and every dialog still draws', async () => {
  const {page, field} = await fields();
  assert.equal(field('reward.pay_recycled_once').label, 'Pay a trial repeated for dropped frames once');
  for (const name of Object.keys(page.U.dialogs)) { await page.open(name); page.close(); }
  assert.deepEqual(page.problems(), []);
});
