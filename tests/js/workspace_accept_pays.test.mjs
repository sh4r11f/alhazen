/* When an accepted calibration target is paid (reward.accept_pays), in the
 * task-settings editor: drawn as a choice with its plain label and help,
 * and saved as chosen.
 */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { answersFrom, fixture, loadWorkspace } from './load_workspace.mjs';

const SCHEMA = {
  $defs: {RewardPolicy: {additionalProperties: false, properties: {
    validation_pays: {default: 'fixation', enum: ['fixation', 'within_limit'], title: 'Validation Pays', type: 'string'},
    accept_pays: {default: null, anyOf: [{enum: ['measured', 'press'], type: 'string'}, {type: 'null'}], title: 'Accept Pays'},
    scale: {default: 1.0, minimum: 0, title: 'Scale', type: 'number'},
  }, title: 'RewardPolicy', type: 'object'}},
  properties: {reward: {$ref: '#/$defs/RewardPolicy', default: {scale: 1.0}}},
  title: 'PaidParams', type: 'object', 'x-alhazen-task': 'paid',
};

const radios = (box) => [...box.querySelectorAll('input[type=radio]')];
const chosen = (box) => radios(box).find((r) => r.checked)?.value;

async function editor(reward) {
  const fx = fixture('current');
  const proj = fx.experiments.projects.find((p) => p.id === fx.experiments.active) || fx.experiments.projects[0];
  Object.assign(proj, {
    tasks: [{name: 'paid', params: 'configs/task-paid.yaml'}], default_task: 'paid',
    parameter_sets: [{label: 'paid', task: 'paid', params: 'configs/task-paid.yaml'}],
    default_parameter_set: 'paid', parameter_sets_error: null,
  });
  fx.task_schema = SCHEMA;
  const posted = [];
  const rest = answersFrom(fx, (path, body) => {
    if (path.startsWith('/api/config')) return {text: '', values: {reward}, sha256: 'paid-sha'};
    if (path.startsWith('/api/task-settings')) { posted.push(body); return {values: body.values, label: body.selected}; }
    throw Object.assign(new Error('Not found'), {status: 404});
  });
  const answer = (path, body) => (path.split('?')[0] === '/api/schema' && body === undefined ? SCHEMA : rest(path, body));
  const page = await loadWorkspace({answer, project: proj.id});
  await page.open('params', 'paid');
  const box = page.document.querySelector('[data-fld="reward.accept_pays"]');
  const save = async () => { await page.act(page.document.querySelector('[data-do="cfg-update"]')); return posted.at(-1).values; };
  return {page, box, save};
}

test('the choice is drawn with At the press first and selected by default', async () => {
  const {page, box, save} = await editor({scale: 1.0});
  assert.ok(box, 'reward.accept_pays is drawn');
  const html = box.outerHTML;
  assert.match(html, /Calibration accept pays/);
  assert.match(html, /When measured/);
  assert.match(html, /At the press/);
  assert.match(box.querySelector('.fhint').textContent, /When measured: once the tracker has sampled or measured it\. At the press: the moment SPACE/);
  assert.match(box.querySelector('.fhint').textContent, /default when targets are paid/);
  assert.deepEqual(radios(box).map((r) => r.value), ['press', 'measured']);
  assert.equal(chosen(box), 'press');
  assert.equal((await save()).reward.accept_pays, undefined);
  assert.deepEqual(page.problems(), []);
});

test('a null mode also shows the conditional default without opting in', async () => {
  const {box, save} = await editor({scale: 1.0, accept_pays: null});
  assert.equal(chosen(box), 'press');
  assert.equal((await save()).reward.accept_pays, null);
});

test('a file that says at the press is shown so', async () => {
  const {box} = await editor({scale: 1.0, accept_pays: 'press'});
  assert.equal(chosen(box), 'press');
});

test('a file that explicitly says when measured keeps that choice', async () => {
  const {box, save} = await editor({scale: 1.0, accept_pays: 'measured'});
  assert.equal(chosen(box), 'measured');
  assert.equal((await save()).reward.accept_pays, 'measured');
});

test('choosing at the press saves it, and choosing when measured saves that', async () => {
  const {page, box, save} = await editor({scale: 1.0});
  const pick = async (v) => {
    for (const r of radios(box)) r.checked = r.value === v;
    const hit = radios(box).find((r) => r.checked);
    hit.dispatchEvent({type: 'input', target: hit});
    await page.settle();
  };
  await pick('press');
  assert.equal((await save()).reward.accept_pays, 'press');
  await pick('measured');
  assert.equal((await save()).reward.accept_pays, 'measured');
  assert.deepEqual(page.problems(), []);
});
