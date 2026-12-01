/* Task settings of a task that is not the experiment's default.
 *
 * The page is loaded with one task schema: run.py's default task's. A
 * parameter set of another task has to be drawn from that task's own schema
 * (/api/schema?task=…), or its fields (a reward block, here) are missing, the
 * default task's are drawn in their place, and a save sends the default
 * task's values into the other task's file.
 *
 * A synthetic experiment of two tasks: `plain` (the default) and `paid`.
 */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { answersFrom, fixture, loadWorkspace } from './load_workspace.mjs';

const PLAIN = {properties: {plain_only: {default: 1, title: 'Plain Only', type: 'integer'}}, title: 'PlainParams', type: 'object', 'x-alhazen-task': 'plain'};
const PAID = {
  $defs: {RewardPolicy: {additionalProperties: false, properties: {scale: {default: 1.0, minimum: 0, title: 'Scale', type: 'number'}, pay_recycled_once: {default: false, title: 'Pay Recycled Once', type: 'boolean'}}, title: 'RewardPolicy', type: 'object'}},
  properties: {paid_only: {default: 5, title: 'Paid Only', type: 'integer'}, reward: {$ref: '#/$defs/RewardPolicy', default: {scale: 1.0, pay_recycled_once: false}}},
  title: 'PaidParams', type: 'object', 'x-alhazen-task': 'paid',
};
const FILES = {'configs/task-plain.yaml': {text: 'plain_only: 3\n', values: {plain_only: 3}, sha256: 'plain-sha'}, 'configs/task-paid.yaml': {text: 'paid_only: 7\n', values: {paid_only: 7, reward: {scale: 2.0}}, sha256: 'paid-sha'}};

async function twoTasks({schemaError = null} = {}) {
  const fx = fixture('current');
  const proj = fx.experiments.projects.find((p) => p.id === fx.experiments.active) || fx.experiments.projects[0];
  Object.assign(proj, {
    tasks: [{name: 'plain', params: 'configs/task-plain.yaml'}, {name: 'paid', params: 'configs/task-paid.yaml'}], default_task: 'plain',
    parameter_sets: [{label: 'plain', task: 'plain', params: 'configs/task-plain.yaml'}, {label: 'paid', task: 'paid', params: 'configs/task-paid.yaml'}],
    default_parameter_set: 'plain', parameter_sets_error: null,
  });
  fx.task_schema = PLAIN;
  const asked = [], posted = [];
  const rest = answersFrom(fx, (path, body) => {
    const q = new URLSearchParams(path.split('?')[1] || '');
    if (path.startsWith('/api/config')) return FILES[q.get('path')];
    if (path.startsWith('/api/task-settings')) { posted.push(body); return {values: body.values, label: body.selected}; }
    throw Object.assign(new Error('Not found'), {status: 404});
  });
  const answer = (path, body) => {
    if (path.split('?')[0] !== '/api/schema' || body !== undefined) return rest(path, body);
    const task = new URLSearchParams(path.split('?')[1]).get('task');
    asked.push(task);
    if (task && schemaError) throw new Error(schemaError);
    return task === 'paid' ? PAID : PLAIN;
  };
  const page = await loadWorkspace({answer, project: proj.id});
  assert.deepEqual(page.problems(), []);
  const drawn = () => [...new Set([...page.dialog().matchAll(/data-fld="?([\w.]+)/g)].map((m) => m[1]))];
  return {page, asked, posted, drawn};
}

test('a set of a task that is not the default is drawn from its own task’s schema', async () => {
  const {page, asked, drawn} = await twoTasks();
  await page.open('params', 'paid');
  assert.ok(asked.includes('paid'), 'the paid task’s schema was asked for by name');
  assert.ok(drawn().includes('paid_only'));
  assert.ok(drawn().some((n) => n.startsWith('reward')), `the reward fields are drawn: ${drawn()}`);
  assert.ok(!drawn().includes('plain_only'), 'none of the default task’s fields');
  assert.deepEqual(page.problems(), []);
});

test('saving it sends its own fields and none of the default task’s', async () => {
  const {page, posted} = await twoTasks();
  await page.open('params', 'paid');
  await page.act(page.document.querySelector('[data-do="cfg-update"]'));
  assert.equal(posted.length, 1);
  const {action, selected, values, sha256} = posted[0];
  assert.deepEqual({action, selected, sha256}, {action: 'update', selected: 'paid', sha256: 'paid-sha'});
  assert.equal(values.paid_only, 7);
  assert.equal(values.reward.scale, 2);
  assert.ok(!('plain_only' in values), `the default task’s field is not written: ${JSON.stringify(values)}`);
  assert.deepEqual(page.problems(), []);
});

test('the default task’s set is still drawn from the schema the page was loaded with', async () => {
  const {page, asked, posted, drawn} = await twoTasks();
  await page.open('params', 'plain');
  assert.deepEqual(drawn().filter((n) => /_only$/.test(n)), ['plain_only']);
  assert.ok(!drawn().some((n) => n.startsWith('reward')));
  assert.ok(asked.every((t) => t === null), 'no second read for the default task');
  await page.act(page.document.querySelector('[data-do="cfg-update"]'));
  assert.deepEqual(posted[0].values, {plain_only: 3});
});

test('a task whose schema cannot be read is said, not drawn with the default task’s fields', async () => {
  const {page, drawn} = await twoTasks({schemaError: 'PaidParams failed to import'});
  await page.open('params', 'paid');
  assert.deepEqual(drawn(), []);
  assert.match(page.dialog(), /could not be read/);
  assert.match(page.dialog(), /PaidParams failed to import/);
  assert.equal(page.document.querySelector('[data-do="cfg-update"]'), null);
});
