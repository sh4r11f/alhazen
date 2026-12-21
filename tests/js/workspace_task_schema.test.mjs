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

/* An experiment with no parameter file runs on the defaults written in its code: run.py's default_params= or the
 * task's own default file. The set's Settings open on those values, read in the experiment's interpreter; the
 * schema's bare defaults leave out what that file sets (a required field, here), and the task then refuses them. */
async function noFile({defaults = {values: {plain_only: 1, n_blocks: 3}}} = {}) {
  const fx = fixture('current');
  const proj = fx.experiments.projects.find((p) => p.id === fx.experiments.active) || fx.experiments.projects[0];
  Object.assign(proj, {tasks: [], default_task: null, parameter_sets: [{label: 'Task defaults', task: null, params: null}], default_parameter_set: 'Task defaults', parameter_sets_error: null});
  fx.task_schema = {properties: {plain_only: {default: 1, title: 'Plain Only', type: 'integer'}, n_blocks: {title: 'N Blocks', type: 'integer'}}, required: ['n_blocks'], title: 'Params', type: 'object'};
  const posted = [];
  const answer = answersFrom(fx, (path, body) => {
    if (path.startsWith('/api/task-settings')) { posted.push(body); if (body.action !== 'defaults') return {values: body.values}; if (defaults instanceof Error) throw defaults; return defaults; }
    if (path === '/api/projects' && body) return {};
    throw Object.assign(new Error('Not found'), {status: 404});
  });
  const page = await loadWorkspace({answer, project: proj.id});
  assert.deepEqual(page.problems(), []);
  return {page, posted, proj};
}

test('a set with no file opens on the task’s own defaults, not the schema’s bare ones', async () => {
  const {page, posted, proj} = await noFile();
  await page.open('params', 'Task defaults');
  assert.deepEqual(posted.filter((b) => b.action === 'defaults'), [{action: 'defaults', project: proj.id, selected: 'Task defaults'}]);
  assert.doesNotMatch(page.dialog(), /kept in <span class="mono"><\/span>/);
  assert.match(page.dialog(), /no parameter file/);
  await page.act(page.document.querySelector('[data-do="cfg-use"]'));
  const use = posted.find((b) => b.action === 'use');
  assert.ok(use, 'Use for this run was sent');
  assert.equal(use.values.n_blocks, 3);
  assert.equal(posted.filter((b) => b.action === 'defaults').length, 1, 'the defaults are read once');
  assert.deepEqual(page.problems(), []);
});

test('a task that declares no default file still opens, on the schema’s defaults', async () => {
  const {page, posted} = await noFile({defaults: {values: null}});
  await page.open('params', 'Task defaults');
  await page.act(page.document.querySelector('[data-do="cfg-use"]'));
  assert.equal(posted.find((b) => b.action === 'use').values.plain_only, 1);
});

test('the Run page names the task’s own defaults where there is no file to name', async () => {
  const {page} = await noFile();
  const line = () => page.document.querySelector('[data-r4=taskline]').innerHTML;
  assert.equal(line(), 'Runs with the task’s own defaults.');
  await page.open('params', 'Task defaults');
  const box = page.document.querySelector('#u5dialog [data-fld="plain_only"] input[data-fpath]');
  box.value = '5'; for (const e of ['input', 'change']) box.dispatchEvent(new page.window.Event(e, {bubbles: true}));
  await page.act(page.document.querySelector('[data-do="cfg-use"]'));
  assert.equal(line(), 'Runs with the task’s own defaults, changed for this run.');
});

test('a duration is sent with its one unit, and typed back to the saved value is not a change', async () => {
  /* Editing a duration wrote {ms: 750, frames: null} into the file, and 500 typed back over a saved {ms: 500} still read Changed. */
  const fx = fixture('current');
  const proj = fx.experiments.projects.find((p) => p.id === fx.experiments.active) || fx.experiments.projects[0];
  Object.assign(proj, {tasks: [{name: 'timed', params: 'configs/task.yaml'}], default_task: 'timed', parameter_sets: [{label: 'timed', task: 'timed', params: 'configs/task.yaml'}], default_parameter_set: 'timed', parameter_sets_error: null});
  fx.task_schema = {$defs: {Duration: {properties: {ms: {anyOf: [{type: 'number'}, {type: 'null'}], default: null}, frames: {anyOf: [{type: 'integer'}, {type: 'null'}], default: null}}, title: 'Duration', type: 'object'}}, properties: {iti: {$ref: '#/$defs/Duration', default: {ms: 500}}}, title: 'TimedParams', type: 'object', 'x-alhazen-task': 'timed'};
  const posted = [];
  const page = await loadWorkspace({project: proj.id, answer: answersFrom(fx, (path, body) => {
    if (path.startsWith('/api/config')) return {text: 'iti: {ms: 500}\n', values: {iti: {ms: 500}}, sha256: 'sha'};
    if (path.startsWith('/api/task-settings')) { posted.push(body); return {values: body.values, label: body.selected}; }
    throw Object.assign(new Error('Not found'), {status: 404});
  })});
  await page.open('params', 'timed');
  const d = page.document.getElementById('u5dialog'), fld = d.querySelector('[data-fld="iti"]');
  assert.ok(fld && fld.querySelector('[data-part=n]'), `iti is drawn as a duration: ${page.dialog().slice(0, 400)}`);
  const type = (v) => { const box = fld.querySelector('[data-part=n]'); box.value = v; for (const e of ['input', 'change']) box.dispatchEvent(new page.window.Event(e, {bubbles: true})); };
  type('750');
  assert.equal(fld.querySelector('[data-fchg]').hidden, false);
  type('500');
  assert.equal(fld.querySelector('[data-fchg]').hidden, true, 'the saved value typed back is not a change');
  type('750');
  await page.act(page.document.querySelector('[data-do="cfg-update"]'));
  assert.deepEqual(posted[0].values.iti, {ms: 750});
  assert.deepEqual(page.problems(), []);
});

test('Use for this run with the saved values put back is no change to the run', async () => {
  /* The Run page went on saying "changed for this run" after the draft was reset and used again. */
  const {page, posted} = await twoTasks();
  const line = () => page.document.querySelector('[data-r4=taskline]').innerHTML;
  const use = async (v) => {
    await page.open('params', 'plain');
    const box = page.document.querySelector('#u5dialog [data-fld="plain_only"] input[data-fpath]');
    box.value = v; for (const e of ['input', 'change']) box.dispatchEvent(new page.window.Event(e, {bubbles: true}));
    await page.act(page.document.querySelector('[data-do="cfg-use"]'));
  };
  await use('9');
  assert.match(line(), /changed for this run/);
  await use('3');
  assert.doesNotMatch(line(), /changed for this run/);
  assert.equal(posted.filter((b) => b.action === 'use').length, 2, 'the values are still checked');
  assert.deepEqual(page.problems(), []);
});

test('a dialog with its Save as new open is still open after the dashboard reads its state again', async () => {
  /* The menu is put back a task later, and the dialog waited with it: its own close event came first and took it out of the address for good. */
  const {page} = await twoTasks();
  await page.open('params', 'plain');
  const d = () => page.document.getElementById('u5dialog');
  page.U.popover(d().querySelector('[data-pop="saveas"]'), page.document.getElementById('pop-saveas'), 'saveas');
  assert.match(page.hash, /[?&]menu=saveas/);
  page.K.rerender(true); await page.settle();
  assert.ok(d().open, 'the dialog is still open');
  assert.match(page.hash, /[?&]dlg=params/, 'and the address still names it');
  assert.deepEqual(page.problems(), []);
});

test('a dialog that holds edits keeps its Save as new over that redraw as well', async () => {
  const {page} = await twoTasks();
  await page.open('params', 'plain');
  const d = () => page.document.getElementById('u5dialog');
  const box = d().querySelector('[data-fld="plain_only"] input[data-fpath]');
  box.value = '9'; for (const e of ['input', 'change']) box.dispatchEvent(new page.window.Event(e, {bubbles: true}));
  const key = d().querySelector('[data-pop="saveas"]');
  /* The test page has no clicks: the key's own is the popover it opens. */
  key.click = () => page.U.popover(key, page.document.getElementById('pop-saveas'), 'saveas');
  key.click();
  page.K.rerender(true); await page.settle();
  assert.ok(d().open);
  assert.equal(page.window.Forms.of(d()).form.values.plain_only, 9, 'what was typed is still there');
  assert.match(page.hash, /[?&]menu=saveas/, 'and Save as new is open again');
  assert.equal(page.document.getElementById('pop-saveas').hidden, false);
  assert.deepEqual(page.problems(), []);
});

test('a menu open in a dialog is the same menu after that redraw, not one opened in its place', async () => {
  const {page} = await twoTasks();
  await page.open('params', 'plain');
  const d = () => page.document.getElementById('u5dialog');
  const key = d().querySelector('[data-pop="saveas"]'), el = page.document.getElementById('pop-saveas');
  let opened = 0;
  key.click = () => { opened += 1; page.U.popover(key, el, 'saveas'); };
  key.click();
  const form = page.window.Forms.of(d()).form;
  page.K.rerender(true); await page.settle();
  assert.ok(d().open);
  assert.equal(page.window.Forms.of(d()).form, form, 'the same dialog');
  assert.equal(opened, 1, 'the menu was not opened a second time');
  assert.equal(el.hidden, false); assert.equal(key.getAttribute('aria-expanded'), 'true');
  assert.match(page.hash, /[?&]menu=saveas/);
  assert.deepEqual(page.problems(), []);
});

test('defaults that could not be read are said, not replaced by the schema’s bare ones', async () => {
  const {page} = await noFile({defaults: new Error('run.py could not be imported')});
  await page.open('params', 'Task defaults');
  assert.match(page.dialog(), /The defaults of the task could not be read: run\.py could not be imported/);
  assert.equal(page.document.querySelector('[data-do="cfg-use"]'), null, 'nothing to use or save');
});

test('Re-check environment and a saved interpreter forget the task’s defaults, read in the experiment’s interpreter', async () => {
  const {page, posted} = await noFile();
  const reads = () => posted.filter((b) => b.action === 'defaults').length;
  const OTHER = '/api/schema?project=x&task=other';
  await page.open('params', 'Task defaults'); assert.equal(reads(), 1);
  for (const [name, values] of [['recheck', null], ['project-save', {python: ''}]]) {
    /* The page is read again after either; this fixture answers only the part under test. */
    const load = page.window.Boot.load, again = []; page.window.Boot.load = async (...keys) => { again.push(...keys.flat()); };
    page.K.need(OTHER); await page.settle(); const schemas = () => page.asked.filter((p) => p === OTHER).length, was = schemas();
    try { await page.window.A.DO[name](page.document.createElement('button'), {values}); } finally { page.window.Boot.load = load; }
    await page.open('params', 'Task defaults'); await page.settle();
    assert.equal(reads(), name === 'recheck' ? 2 : 3, name);
    /* The parameter choices the new defaults are checked against are read again with them: the page's own, and another task's. */
    assert.ok(again.includes('task_schema'), name);
    page.K.need(OTHER); await page.settle(); assert.equal(schemas(), was + 1, name);
  }
});
