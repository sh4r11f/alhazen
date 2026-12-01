/* The QUEST+ block in Task settings: the guess rate is asked for, never assumed.
 *
 * The fields are made from the task's schema; QUEST is what QuestConfig
 * (paradigms/config.py) answers as its JSON schema on this branch.
 */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { answersFrom, fixture, loadWorkspace } from './load_workspace.mjs';

const QUEST = {"additionalProperties":false,"description":"A QUEST+ staircase: the grids its posterior lives on.\n\nThe prior is uniform over every combination of the four grids\n(``paradigms/questplus.py``).","properties":{"parameter":{"title":"Parameter","type":"string"},"intensities":{"items":{"type":"number"},"title":"Intensities","type":"array"},"thresholds":{"items":{"type":"number"},"title":"Thresholds","type":"array"},"slopes":{"default":[3.5],"items":{"type":"number"},"title":"Slopes","type":"array"},"lower_asymptotes":{"anyOf":[{"items":{"type":"number"},"type":"array"},{"type":"null"}],"default":null,"title":"Lower Asymptotes"},"n_alternatives":{"anyOf":[{"type":"integer"},{"type":"null"}],"default":null,"title":"N Alternatives"},"lapse_rates":{"default":[0.02],"items":{"type":"number"},"title":"Lapse Rates","type":"array"},"lapse_grid":{"anyOf":[{"const":"monkey","type":"string"},{"type":"null"}],"default":null,"title":"Lapse Grid"},"n_trials":{"default":60,"title":"N Trials","type":"integer"},"scale":{"default":"linear","enum":["linear","log10","dB"],"title":"Scale","type":"string"},"interleave_by":{"anyOf":[{"type":"string"},{"type":"null"}],"default":null,"title":"Interleave By"},"interleave_order":{"default":"random","enum":["random","round_robin"],"title":"Interleave Order","type":"string"}},"required":["parameter","intensities","thresholds"],"title":"QuestConfig","type":"object"};

async function questFields() {
  const fx = fixture('current');
  fx.task_schema.$defs.QuestConfig = QUEST;
  const page = await loadWorkspace({answer: answersFrom(fx)});
  assert.deepEqual(page.problems(), []);
  const O = page.window.O5, all = O.task().flatMap((s) => s.fields);
  const field = (k) => all.find((d) => d.path === 'paradigm.quest.' + k);
  const pick = (kind) => { const v = {paradigm: {kind, staircase: null, quest: null}}; all.find((d) => d.path === 'paradigm.kind').onChange(v); return v; };
  return {page, field, pick};
}

test('a new QUEST+ block assumes no guess rate and says one is needed', async () => {
  const {page, field, pick} = await questFields();
  const v = pick('questplus'), q = v.paradigm.quest;
  assert.equal(q.lower_asymptotes, null);
  assert.equal(q.n_alternatives, null);
  assert.equal(q.interleave_order, 'random');
  assert.equal(q.lapse_grid, null);
  assert.equal(JSON.stringify(q.lapse_rates), '[0.02]');
  const n = field('n_alternatives');
  assert.equal(n.label, 'Alternatives in a forced choice');
  assert.match(n.check(q.n_alternatives, v), /number of alternatives or the guess rates/);
  q.n_alternatives = 2;
  assert.equal(n.check(2, v), '');
  assert.equal(page.U.check(n, 1), 'A forced choice has 2 or more alternatives.');
  q.n_alternatives = null; q.lower_asymptotes = [0];
  assert.equal(n.check(null, v), '', 'a detection task gives its guess rate instead');
});

test('guess rates that disagree with the alternatives are refused in the form', async () => {
  const {field, pick} = await questFields();
  const v = pick('questplus'), q = v.paradigm.quest, g = field('lower_asymptotes');
  q.n_alternatives = 2; q.lower_asymptotes = [0.05];
  assert.match(g.check(q.lower_asymptotes, v), /With 2 alternatives the guess rate is 0\.5/);
  assert.equal(g.check([0.5], v), '');
  /* A saved block holds the rate its alternatives came to: changing the alternatives drops it. */
  q.n_alternatives = 4; field('n_alternatives').onChange(v);
  assert.equal(q.lower_asymptotes, null);
  assert.equal(g.check(null, v), '');
});

test('the lapse grid and the order of interleaved staircases are choices', async () => {
  const {field, pick} = await questFields();
  const v = pick('questplus'), q = v.paradigm.quest;
  const grid = field('lapse_grid'), order = field('interleave_order'), rates = field('lapse_rates');
  assert.equal(grid.type, 'enum');
  assert.equal(grid.nullable, true);
  assert.equal(grid.options.map((o) => o[0]).join(), 'monkey');
  assert.equal(order.options.map((o) => o[0]).join(), 'random,round_robin');
  assert.equal(order.when(v), false, 'one staircase has no order to choose');
  assert.equal(rates.when(v), true);
  q.interleave_by = 'side'; q.lapse_grid = 'monkey';
  assert.equal(order.when(v), true);
  assert.equal(rates.when(v), false, 'the named grid stands in for the lapse rates');
});

test('every dialog is drawn on the QUEST+ schema of this branch', async () => {
  const {page} = await questFields();
  for (const name of Object.keys(page.U.dialogs)) { await page.open(name); page.close(); }
  assert.deepEqual(page.problems(), []);
});
