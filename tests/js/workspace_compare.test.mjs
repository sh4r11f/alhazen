/* Results' Compare (workspace_compare.js, cli/workspace_compare.py): two saved sessions on one scale, one linked
 * condition, B minus A; what cannot be paired is said, never drawn. The answers are in the server's shape. */
import test from 'node:test';
import assert from 'node:assert/strict';
import {loadWorkspace, answersFrom, fixture} from './load_workspace.mjs';

const side = (value, n = 12) => ({value, low: value - 0.2, high: value + 0.2, n});
const row = (label, a, b) => ({key: ['', label], label, series: '', a: a == null ? null : side(a), b: b == null ? null : side(b),
  diff: a == null || b == null ? null : b - a, status: a == null ? 'only_b' : b == null ? 'only_a' : 'paired'});
const BIAS = {id: 'bias', title: 'Bias by coherence', title_b: '', measure: 'Bias (°)', by: 'Coherence (%)', unit: '°', error: 'Mean ± s.e.m.', scale: [0, 3.2], baseline: null,
  status: 'partial', reason: '3 of 4 conditions are in both sessions; the others have one value and no difference.',
  rows: [row('0', 0.25, 0.15), row('10', 0.7, 0.4), row('40', 2.54, 1.58), row('80', 3.0, null)]};
const RT = {id: 'rt', title: 'Median RT', title_b: '', measure: 'Median RT', by: '', unit: 'ms', error: '', scale: [280, 420], baseline: null, status: 'paired', reason: '',
  rows: [{key: ['', ''], label: '', series: '', a: {value: 310, low: null, high: null, n: null}, b: {value: 402, low: null, high: null, n: null}, diff: 92, status: 'paired'}]};
const UNIT = {id: 'gain', title: 'Gain', title_b: '', measure: 'Gain', by: '', unit: 'ms', error: '', scale: null, baseline: null, rows: [], status: 'incompatible',
  reason: 'The sessions measure different things here: A is Gain in ms, B is Gain in s. They are not set against each other.'};
const OK = {status: 'ok', reason: '', fields: [BIAS, RT, UNIT], a: {task: 'demo', trials: 40, left_out: ['Reaction time']}, b: {task: 'demo', trials: 44, left_out: ['Reaction time']}};

async function compare(answer = () => structuredClone(OK)) {
  const fx = fixture('current'), asked = [], wrote = [];
  const page = await loadWorkspace({answer: answersFrom(fx, (path, body) => {
    if (body !== undefined) { wrote.push(path); return {ok: true}; }
    if (path.startsWith('/api/data/compare')) { asked.push(path); return answer(path); }
    throw Object.assign(new Error('Not found'), {status: 404});
  })});
  const all = page.K.sessions.filter((x) => x.hasData);
  assert.ok(all.length >= 2, 'the fixture has two sessions with data');
  page.window.Compare.pick({field: '', row: ''});
  const $ = (q) => page.document.querySelector(q), $$ = (q) => [...page.document.querySelectorAll(q)];
  return {page, all, asked, wrote, $, $$, a: all[0], b: all[1]};
}
const text = (t, q) => t.$(q).textContent;

test('Results keeps its single session, and offers Compare beside it', async () => {
  const t = await compare();
  await t.page.go(`#/results/${t.a.id}`);
  assert.ok(t.$('select[name="results-session"]'), 'the session select stays');
  assert.ok(t.$('.resgrid'), 'the dials, figures, notes and upload stay');
  assert.equal(t.$('[data-cmp-open]').getAttribute('href'), `#/results/${t.a.id}/compare`);
  assert.equal(t.asked.length, 0, 'nothing is compared until asked');
});

test('Compare asks for nothing until a second session is chosen, and refuses a session against itself', async () => {
  const t = await compare();
  await t.page.go(`#/results/${t.a.id}/compare`);
  assert.match(text(t, '[data-cmp-root]'), /Choose a second session/);
  assert.equal(t.$('[data-cmp-swap]').getAttribute('aria-disabled'), 'true');
  await t.page.go(`#/results/${t.a.id}/compare/${t.a.id}`);
  assert.match(text(t, '[data-cmp-root]'), /same session/);
  assert.equal(t.asked.length, 0);
});

test('Compare draws both sessions on one scale with the linked condition, both values and B minus A in its unit', async () => {
  const t = await compare();
  await t.page.go(`#/results/${t.a.id}/compare/${t.b.id}`);
  assert.equal(t.asked.length, 1);
  assert.ok(t.asked[0].includes(`run=${encodeURIComponent(t.a.dataId)}`) && t.asked[0].includes(`run_b=${encodeURIComponent(t.b.dataId)}`));
  assert.equal(t.$$('.cmp-plot').length, 2);
  /* The same ticks on both plots: one scale. */
  const ticks = (s) => t.$$(`.cmp-side[data-side="${s}"] .cmp-tick`).map((n) => `${n.textContent}@${n.getAttribute('y')}`);
  assert.deepEqual(ticks('a'), ticks('b'));
  assert.equal(text(t, '[data-cmp-value="a"]'), '0.25°');
  assert.equal(text(t, '[data-cmp-value="b"]'), '0.15°');
  assert.equal(text(t, '[data-cmp-diff]'), '\u22120.10°');
  assert.match(text(t, '.cmp-diff-k'), /B minus A at Coherence 0$/);
  assert.match(text(t, '.cmp-note'), /3 of 4 conditions/);
  assert.match(text(t, '.cmp-side[data-side="a"] .cmp-name'), new RegExp(t.a.name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')));
  assert.deepEqual(t.page.problems(), []);
});

test('Compare: choosing a condition moves both plots, both values and the difference together, without another request', async () => {
  const t = await compare();
  await t.page.go(`#/results/${t.a.id}/compare/${t.b.id}`);
  t.page.window.Compare.select(t.$('[data-cmp-root]'), 2);
  assert.equal(text(t, '[data-cmp-value="a"]'), '2.54°');
  assert.equal(text(t, '[data-cmp-value="b"]'), '1.58°');
  assert.equal(text(t, '[data-cmp-diff]'), '\u22120.96°');
  assert.match(text(t, '.cmp-diff-k'), /at Coherence 40/);
  for (const s of ['a', 'b']) assert.deepEqual(t.$$(`.cmp-side[data-side="${s}"] [data-cmp-mark]`).map((g) => g.hasAttribute('data-on')), [false, false, true, false]);
  assert.equal(t.asked.length, 1);
  /* The page drawn again (a late answer elsewhere) keeps the condition. */
  await t.page.go(`#/results/${t.a.id}/compare/${t.b.id}?again`);
  assert.equal(text(t, '[data-cmp-diff]'), '\u22120.96°');
});

test('Compare: a condition only one session ran is shown on that side, with no value and no difference on the other', async () => {
  const t = await compare();
  await t.page.go(`#/results/${t.a.id}/compare/${t.b.id}`);
  t.page.window.Compare.select(t.$('[data-cmp-root]'), 3);
  assert.equal(text(t, '[data-cmp-value="b"]'), 'no value');
  assert.equal(text(t, '[data-cmp-diff]'), 'No difference');
  assert.match(text(t, '[data-cmp-why]'), /Session B has no value/);
  assert.equal(t.$$('.cmp-side[data-side="b"] .cmp-dot').length, 3, 'no dot is drawn for it');
  assert.match(t.$('.cmp-seg label.cmp-lone').textContent, /A only/);
});

test('Compare: Swap exchanges A and B, asks again for that pair and keeps the chosen panel and condition', async () => {
  const t = await compare();
  await t.page.go(`#/results/${t.a.id}/compare/${t.b.id}`);
  t.page.window.Compare.select(t.$('[data-cmp-root]'), 2);
  const swap = t.$('[data-cmp-swap]').getAttribute('href');
  assert.equal(swap, `#/results/${t.b.id}/compare/${t.a.id}`);
  await t.page.go(swap);
  assert.equal(t.asked.length, 2, 'the swapped pair is its own question: no answer of the other pair is reused');
  assert.ok(t.asked[1].includes(`run=${encodeURIComponent(t.b.dataId)}`) && t.asked[1].includes(`run_b=${encodeURIComponent(t.a.dataId)}`));
  assert.match(text(t, '.cmp-diff-k'), /at Coherence 40/, 'the condition is kept by its key');
  assert.equal(t.$('select[name="compare-a"]').value, swap);
});

test('Compare: while a pair is being read nothing of another pair is shown', async () => {
  let hold = true;
  const t = await compare(() => { if (hold) throw Object.assign(new Error('The run could not be read'), {status: 500}); return structuredClone(OK); });
  await t.page.go(`#/results/${t.a.id}/compare/${t.b.id}`);
  assert.equal(t.$$('.cmp-plot').length, 0);
  assert.match(text(t, '[data-cmp-root]'), /could not be read/);
  hold = false;
  await t.page.go(`#/results/${t.b.id}/compare/${t.a.id}`);
  assert.equal(t.$$('.cmp-plot').length, 2);
});

test('Compare: another panel is chosen from the answer already read; a single number has no condition selector', async () => {
  const t = await compare();
  await t.page.go(`#/results/${t.a.id}/compare/${t.b.id}`);
  assert.deepEqual(t.$$('[data-cmp-choose]').map((i) => i.value), ['bias', 'rt'], 'only fields with values can be chosen');
  t.page.window.Compare.pick({field: 'rt'});
  await t.page.go(`#/results/${t.a.id}/compare/${t.b.id}?rt`);
  assert.equal(text(t, '[data-cmp-value="a"]'), '310 ms');
  assert.equal(text(t, '[data-cmp-diff]'), '+92 ms');
  assert.equal(t.$('.cmp-linked'), null);
  assert.equal(t.asked.length, 1);
});

test('Compare says what it did not compare and why: another unit, and the panels with no condition to pair on', async () => {
  const t = await compare();
  await t.page.go(`#/results/${t.a.id}/compare/${t.b.id}`);
  const left = text(t, '.cmp-left');
  assert.match(left, /Gain/); assert.match(left, /Not comparable/); assert.match(left, /A is Gain in ms, B is Gain in s/);
  assert.match(left, /Both sessions.*Reaction time/);
});

for (const [name, answer, said] of [
  ['a session without a saved monitor', {status: 'missing', reason: 'Session B saved no live monitor page this release can read.', fields: []}, /Session B saved no live monitor page/],
  ['two different tasks', {status: 'different_tasks', reason: 'Session A ran demo and session B other. Panels of different tasks are not paired.', fields: []}, /different tasks are not paired/],
  ['sessions with nothing in common', {status: 'ok', reason: '', fields: [UNIT], a: {left_out: []}, b: {left_out: []}}, /no saved panel with values in both/],
]) test(`Compare: ${name} is said in words, and no plot is drawn`, async () => {
  const t = await compare(() => structuredClone(answer));
  await t.page.go(`#/results/${t.a.id}/compare/${t.b.id}`);
  assert.equal(t.$$('.cmp-plot').length, 0);
  assert.match(text(t, '[data-cmp-root]'), said);
  assert.deepEqual(t.page.problems().filter((p) => !/compare/.test(p)), []);
});

test('Comparing writes nothing', async () => {
  const t = await compare();
  const before = t.wrote.length;
  await t.page.go(`#/results/${t.a.id}/compare/${t.b.id}`);
  t.page.window.Compare.select(t.$('[data-cmp-root]'), 1);
  await t.page.go(`#/results/${t.b.id}/compare/${t.a.id}`);
  assert.deepEqual(t.wrote.slice(before), []);
});

/* A saved page's own words for a condition, where it has them. */
const named = (over) => ({...BIAS, by: 'Coherence (%)', by_unit: '%', series_by: 'Direction',
  rows: [['left', '0.2'], ['left', '0.4'], ['right', '0.2'], ['right', '0.4']].map(([s, l], i) => ({...row(l, i, i + 1), key: [s === 'left' ? '-1' : '1', l], series: s})), ...over});
const pick = (html, i) => html.split('data-cmp-pick="' + i + '"')[1].split('</label>')[0];

test('Compare names a condition as the saved page does: the series by its factor and name, the level with its unit', async () => {
  const { Compare } = (await compare()).page.window;
  const html = Compare.html({status: 'ok', fields: [named()], left_out: []}, {a: 'A', b: 'B'});
  assert.match(html, /B minus A<span data-cmp-at> at Direction left, Coherence 0\.2%</);
  assert.match(pick(html, 2), /aria-label="Direction right, Coherence 0\.2%">0\.2%$/);
  assert.doesNotMatch(html, /-1 · 0\.2/);
  /* One row of chips a series, named once: two rows here, not one long strip. */
  assert.deepEqual([...html.matchAll(/class="cmp-seg-name">([^<]*)</g)].map((m) => m[1]), ['Direction left', 'Direction right']);
  /* What is matched and kept is still the raw key. */
  assert.match(html, /&quot;key&quot;:\[&quot;-1&quot;,&quot;0\.2&quot;\]/);
});

test('Compare falls back to the raw key where the page saved no names', async () => {
  const { Compare } = (await compare()).page.window;
  const bare = named({by: '', by_unit: '', series_by: ''});
  bare.rows.forEach((r) => { r.series = r.key[0]; });
  const html = Compare.html({status: 'ok', fields: [bare], left_out: []}, {a: 'A', b: 'B'});
  assert.match(html, /<span data-cmp-at> at -1, 0\.2</);
  assert.match(pick(html, 3), /aria-label="1, 0\.4">0\.4$/);
});
