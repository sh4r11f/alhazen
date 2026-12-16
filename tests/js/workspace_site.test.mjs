/* The Run page's recording site: its fields, what a launch sends, the last site of the subject shown beside them and
 * applied only by its Use key, the refusals, and the site in a session's record on History. */
import test from 'node:test';
import assert from 'node:assert/strict';
import {loadWorkspace, answersFrom, fixture} from './load_workspace.mjs';

const SITE = {rf_center_dva: [-3.5, 2], rf_size_dva: 4, area: 'V4', note: 'chamber left', source: 'operator'};

async function load(change = () => {}) {
  const fx = fixture('current'), posts = [];
  for (const p of fx.experiments.projects) p.takes_site = true;
  fx.experiments.active = null; change(fx);
  const page = await loadWorkspace({answer: answersFrom(fx, (path, body) => {
    if (body !== undefined) { posts.push({path, body}); return {ok: true}; }
    throw Object.assign(new Error('Not found'), {status: 404});
  })});
  return {page, fx, posts, $: (q) => page.document.querySelector(q), $$: (q) => [...page.document.querySelectorAll(q)]};
}
/* A subject of the fixture with a recorded session, given a site on its newest session. */
function withLastSite(fx, site = SITE) {
  const d = (fx.sessions.sessions || []).find((s) => s.subject); assert.ok(d, 'the fixture has a session with a subject');
  d.site = site; return String(d.subject).replace(/^sub-/, '');
}
const type = (t, name, value) => { const el = t.$(`[data-site="${name}"]`); assert.ok(el, `the ${name} field is drawn`); el.value = value;
  el.dispatchEvent({type: 'change', target: el}); };

test('the Run page has the site fields, empty, and an empty site sends none', async () => {
  const t = await load(); await t.page.go('#/run');
  for (const name of ['x', 'y', 'size', 'area', 'note']) { const el = t.$(`[data-site="${name}"]`); assert.ok(el, name); assert.equal(el.value, ''); }
  assert.equal(t.page.S4.site(), null);
  for (const m of ['run', 'test', 'simulate']) assert.equal('site' in t.page.S4.request(m), false, m);
  assert.deepEqual(t.page.problems(), []);
});

test('a typed site is what the launch sends, for modes that run trials only', async () => {
  const t = await load(); await t.page.go('#/run');
  type(t, 'x', '-3.5'); type(t, 'y', '2'); type(t, 'size', '4'); type(t, 'area', ' V4 '); type(t, 'note', 'chamber left');
  const want = {rf_center_dva: [-3.5, 2], rf_size_dva: 4, area: 'V4', note: 'chamber left'};
  assert.deepEqual(JSON.parse(JSON.stringify(t.page.S4.site())), want);
  for (const m of ['run', 'test', 'simulate', 'training']) assert.deepEqual(JSON.parse(JSON.stringify(t.page.S4.request(m).site)), want, m);
  for (const m of ['demo', 'movie', 'measure']) assert.equal('site' in t.page.S4.request(m), false, m);
  assert.deepEqual(t.page.problems(), []);
});

test('a site that is not one blocks the start and says what is missing', async () => {
  const t = await load(); await t.page.go('#/run');
  t.page.K.setSetup('mode', 'simulate');
  const before = t.page.S4.blocker('simulate');
  type(t, 'area', 'V4');
  assert.equal(before, '');
  assert.match(t.page.S4.blocker('simulate'), /A recording site needs its RF centre \(x and y\) and a diameter above 0/);
  type(t, 'x', '1'); type(t, 'y', '1'); type(t, 'size', '0');
  assert.ok(t.page.S4.site().error, 'a diameter of 0 is not a site');
  type(t, 'size', '2');
  assert.equal(t.page.S4.site().error, undefined);
  assert.equal(t.page.S4.blocker('simulate'), '');
  assert.equal('site' in t.page.S4.request('simulate'), true);
});

test('an experiment whose alhazen takes no site cannot be started with one', async () => {
  for (const v of [false, null, undefined]) {
    const t = await load((fx) => { for (const p of fx.experiments.projects) { if (v === undefined) delete p.takes_site; else p.takes_site = v; } });
    await t.page.go('#/run'); t.page.K.setSetup('mode', 'simulate');
    assert.equal(t.page.S4.blocker('simulate'), '');
    type(t, 'x', '1'); type(t, 'y', '1'); type(t, 'size', '2');
    assert.match(t.page.S4.blocker('simulate'), /does not take a recording site/);
    t.page.K.acts['r4-site-clear']();
    assert.equal(t.page.S4.blocker('simulate'), '');
  }
});

test('the last site of the subject is shown beside the fields and never applied on its own', async () => {
  let who = '';
  const t = await load((fx) => { who = withLastSite(fx); }); await t.page.go('#/run');
  t.page.K.setSetup('usubject', who);
  const line = t.$('[data-r4="lastsite"]');
  assert.ok(line.textContent.includes(`Last site for sub-${who}: (-3.5, 2) dva, diameter 4 dva, V4`), line.textContent);
  assert.ok(line.querySelector('[data-act="r4-site-last"]'), 'the Use key is offered');
  /* Shown, not applied: the fields are empty and the launch sends no site. */
  for (const name of ['x', 'y', 'size', 'area', 'note']) assert.equal(t.$(`[data-site="${name}"]`).value, '');
  assert.equal(t.page.S4.site(), null);
  assert.equal('site' in t.page.S4.request('simulate'), false);
  assert.equal('site' in t.page.S4.request('run'), false);
});

test('Use fills the fields with the last site, which the operator can then change', async () => {
  let who = '';
  const t = await load((fx) => { who = withLastSite(fx); }); await t.page.go('#/run');
  t.page.K.setSetup('usubject', who);
  t.page.K.acts['r4-site-last']();
  assert.equal(t.$('[data-site="x"]').value, '-3.5'); assert.equal(t.$('[data-site="size"]').value, '4'); assert.equal(t.$('[data-site="area"]').value, 'V4');
  assert.deepEqual(JSON.parse(JSON.stringify(t.page.S4.request('simulate').site)), {rf_center_dva: [-3.5, 2], rf_size_dva: 4, area: 'V4', note: 'chamber left'});
  type(t, 'size', '5');
  assert.equal(t.page.S4.request('simulate').site.rf_size_dva, 5);
  t.page.K.acts['r4-site-clear']();
  assert.equal(t.page.S4.site(), null); assert.equal(t.$('[data-site="x"]').value, '');
});

test('another subject is not offered this subject’s site', async () => {
  const t = await load((fx) => { withLastSite(fx); }); await t.page.go('#/run');
  t.page.K.setSetup('usubject', 'nobody-else');
  const line = t.$('[data-r4="lastsite"]');
  assert.ok(line.textContent.includes('No site recorded for sub-nobody-else'), line.textContent);
  assert.equal(line.querySelector('[data-act="r4-site-last"]'), null);
  assert.equal(t.page.K.lastSite('nobody-else'), null);
  t.page.K.acts['r4-site-last']();
  assert.equal(t.page.S4.site(), null, 'Use with nothing to use changes nothing');
});

test('the site is not kept in the saved form: a reload starts with empty fields', async () => {
  const t = await load(); await t.page.go('#/run');
  type(t, 'x', '1'); type(t, 'y', '1'); type(t, 'size', '2');
  for (const k of ['x', 'y', 'size', 'area', 'note', 'site']) assert.equal(k in t.page.K.setup, false, k);
  assert.equal(JSON.stringify(t.page.K.setup).includes('rf_center'), false);
});

test('a session’s record on History shows its site, and a session without one has no Site row', async () => {
  const t = await load((fx) => { withLastSite(fx, {...SITE, source: {rfmap: 'maps/today.json', sha256: 'ab', channel: 2}}); });
  const s = t.page.K.sessions.find((x) => x.site); assert.ok(s, 'the session keeps its site');
  const html = t.page.B.sessionSetup(s);
  assert.match(html, /<dt>Site<\/dt>/);
  assert.ok(html.includes('(-3.5, 2) dva, diameter 4 dva, V4')); assert.ok(html.includes('centre from maps/today.json')); assert.ok(html.includes('chamber left'));
  const other = t.page.K.sessions.find((x) => !x.site); assert.ok(other);
  assert.equal(t.page.B.sessionSetup(other).includes('<dt>Site</dt>'), false);
});

test('a launch’s own record supplies the site when the session folder has none', async () => {
  const launch = {id: 'abc1234567', mode: 'test', status: 'completed', started: '2026-01-05T10:00:00Z', finished: '2026-01-05T10:20:00Z', subject: 'q9', session: 3, site: SITE};
  const t = await load((fx) => { fx.sessions.launches = [launch, ...(fx.sessions.launches || [])]; });
  const s = t.page.K.sessions.find((x) => x.launch === launch.id); assert.ok(s);
  assert.deepEqual(JSON.parse(JSON.stringify(s.site)), SITE);
  assert.equal(t.page.K.lastSite('q9'), s, 'and it is that subject’s last site');
  assert.match(t.page.B.sessionSetup(s), /<dt>Site<\/dt>/);
});

/* Typing: the browser fires `input` on every keystroke, `change` and `focusout` only when the field is left. */
const keys = (t, name, value) => { const el = t.$(`[data-site="${name}"]`); el.value = value; el.dispatchEvent({type: 'input', target: el}); };
const leave = (t, name) => { const el = t.$(`[data-site="${name}"]`); el.dispatchEvent({type: 'focusout', target: el}); };
const startKey = (t) => { const m = /<button[^>]*data-act="r4-start"[^>]*>/.exec(t.page.launch()); assert.ok(m, 'the Start key is drawn'); return m[0]; };
const invalid = (t) => t.$$('[data-site]').filter((n) => n.getAttribute('aria-invalid') === 'true').map((n) => n.dataset.site);

test('the site is checked as it is typed: Start is disabled with the reason until the site is whole', async () => {
  const t = await load(); await t.page.go('#/run');
  t.page.K.setSetup('mode', 'simulate');
  assert.doesNotMatch(startKey(t), / disabled/, 'nothing typed: Start is free');
  keys(t, 'area', 'V');
  assert.match(startKey(t), / disabled/, 'one keystroke in Area, the field still focused');
  assert.match(t.page.launch(), /Cannot start\.<\/b> A recording site needs its RF centre \(x and y\) and a diameter above 0/);
  keys(t, 'x', '-3.5'); keys(t, 'y', '2'); keys(t, 'size', '0');
  assert.match(startKey(t), / disabled/, 'a diameter of 0');
  keys(t, 'size', '4');
  assert.doesNotMatch(startKey(t), / disabled/, 'whole on the keystroke that completes it');
  assert.doesNotMatch(t.page.launch(), /Cannot start/);
  assert.deepEqual(JSON.parse(JSON.stringify(t.page.S4.request('simulate').site)), {rf_center_dva: [-3.5, 2], rf_size_dva: 4, area: 'V', note: ''});
  keys(t, 'x', '-');
  assert.match(startKey(t), / disabled/, 'and disabled again on the keystroke that breaks it');
  assert.deepEqual(t.page.problems(), []);
});

test('a field’s own error is drawn only once the operator has been in it', async () => {
  const t = await load(); await t.page.go('#/run');
  t.page.K.setSetup('mode', 'simulate');
  const err = t.$('[data-r4="siteerr"]');
  keys(t, 'area', 'V4');
  assert.equal(err.hidden, true, 'x, y and diameter are untouched');
  assert.deepEqual(invalid(t), []);
  keys(t, 'x', '1');
  leave(t, 'x');
  assert.equal(err.hidden, true, 'x was left with a number in it');
  keys(t, 'size', '0');
  assert.equal(err.hidden, true, 'still typing the diameter');
  leave(t, 'size');
  assert.equal(err.hidden, false);
  assert.equal(err.textContent, 'RF diameter needs a number above 0, in degrees.');
  assert.deepEqual(invalid(t), ['size']);
  keys(t, 'size', '4');
  assert.equal(err.hidden, true, 'a touched field clears as it is typed');
  keys(t, 'size', '');
  assert.equal(err.hidden, false, 'and shows again as it is typed');
  assert.match(startKey(t), / disabled/, 'y is still missing');
});

test('a start asked with a site that is not one is refused and marks every wrong field', async () => {
  const t = await load(); await t.page.go('#/run');
  t.page.K.setSetup('mode', 'simulate');
  keys(t, 'area', 'V4');
  await t.page.K.acts['r4-start']();
  assert.deepEqual(t.posts.filter((p) => p.path === '/api/runs'), [], 'nothing is sent');
  assert.deepEqual(invalid(t), ['x', 'y', 'size']);
  const err = t.$('[data-r4="siteerr"]');
  assert.equal(err.hidden, false);
  assert.match(err.textContent, /RF centre x needs a number.*RF centre y needs a number.*RF diameter needs a number above 0/);
  t.page.K.acts['r4-site-clear']();
  assert.equal(err.hidden, true); assert.deepEqual(invalid(t), []);
  assert.doesNotMatch(startKey(t), / disabled/);
});

test('the last-site line keeps each token whole and may break between them', async () => {
  let who = '';
  const t = await load((fx) => { who = withLastSite(fx); }); await t.page.go('#/run');
  t.page.K.setSetup('usubject', who);
  const line = t.$('[data-r4="lastsite"]'), whole = line.querySelectorAll('.nb').map((n) => n.textContent);
  assert.deepEqual(whole.slice(0, 4), ['Last site for', `sub-${who}:`, '(-3.5, 2) dva,', 'diameter 4 dva,']);
  assert.match(whole[4], /^· ses \S+$/, 'the session number stays with its label');
  assert.equal(whole.length, 5);
  assert.ok(line.classList.contains('lastsite'));
});

test('leaving a field does not replace the Use and Clear keys: a click that began on one still lands', async () => {
  let who = '';
  const t = await load((fx) => { who = withLastSite(fx); }); await t.page.go('#/run');
  t.page.K.setSetup('usubject', who);
  keys(t, 'area', 'V');
  const line = t.$('[data-r4="lastsite"]'), clear = line.querySelector('[data-act="r4-site-clear"]'), use = line.querySelector('[data-act="r4-site-last"]');
  assert.ok(clear && use);
  /* The press on Clear takes focus from Area first; the release must find the same key. */
  leave(t, 'area');
  assert.equal(line.querySelector('[data-act="r4-site-clear"]'), clear, 'the Clear key is the one that was pressed');
  assert.equal(line.querySelector('[data-act="r4-site-last"]'), use);
  keys(t, 'size', '0'); leave(t, 'size');
  assert.equal(line.querySelector('[data-act="r4-site-clear"]'), clear, 'also with a field error drawn');
  t.page.K.acts['r4-site-clear']();
  assert.equal(line.querySelector('[data-act="r4-site-clear"]'), null, 'and it goes once the fields are empty');
  assert.equal(t.$('[data-site="area"]').value, '');
});

test('leaving a site field does not redraw the launch row: a click that began on Start run still lands', async () => {
  const t = await load(); await t.page.go('#/run');
  t.page.K.setSetup('mode', 'simulate');
  keys(t, 'x', '-3.5'); keys(t, 'y', '2'); keys(t, 'size', '4'); keys(t, 'area', 'V4');
  const start = () => t.$('[data-launch="row"] [data-act="r4-start"]'), pressed = start();
  assert.ok(pressed, 'Start run is drawn'); assert.equal(pressed.disabled, false);
  /* The press takes focus from Area: the browser fires change, then focusout, before the release. */
  const area = t.$('[data-site="area"]');
  area.dispatchEvent({type: 'change', target: area}); leave(t, 'area');
  assert.equal(start(), pressed, 'the Start key is the one that was pressed');
  /* A wrong field left shows its error without redrawing the row either. */
  keys(t, 'size', '0');
  const blocked = start(); leave(t, 'size');
  assert.equal(start(), blocked);
  assert.equal(t.$('[data-r4="siteerr"]').hidden, false);
  assert.deepEqual(t.page.problems(), []);
});
