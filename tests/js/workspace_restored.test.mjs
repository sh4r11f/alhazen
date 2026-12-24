/* What the dashboard before the redesign could do and this one does again: the pooled table on Data, the search in a
 * config editor, the Rewarded dial, the experiment's version in the sidebar, a figure at full size, a launch's records. */
import test from 'node:test';
import assert from 'node:assert/strict';
import {loadWorkspace, answersFrom, fixture} from './load_workspace.mjs';

const TABLE = {columns: ['run', 'trial_index', 'rt_ms', 'outcome', 'rewarded'], added: ['run'], files: [{run: 'a', name: 'a_trials.csv', rows: 4, loaded: 4}], problems: [], capped: false, total: 4, limit: 20000,
  rows: [['a', '10', '310.5', 'CORRECT', 'True'], ['a', '9', '', 'fix break', ''], ['a', '100', '95', 'Correct', 'False'], ['a', '2', '1e3', 'abort', 'True']]};

async function data(table = TABLE, frames = TABLE) {
  const fx = fixture('current'), asked = [];
  const page = await loadWorkspace({answer: answersFrom(fx, (path, body) => {
    if (body !== undefined) return {ok: true};
    if (path.startsWith('/api/data/table')) { asked.push(path); return structuredClone(path.includes('kind=frames') ? frames : table); }
    throw Object.assign(new Error('Not found'), {status: 404});
  })});
  await page.go('#/data');
  return {page, fx, asked, $: (q) => page.document.querySelector(q), $$: (q) => [...page.document.querySelectorAll(q)]};
}
const column = (t, i) => t.$$('[data-pool-table] tbody tr').map((r) => r.children[i].textContent);

test('Data: the folder chooser, the Version, Subject and Task filters and the folders not created yet are on the page', async () => {
  const t = await data();
  for (const f of ['root', 'version', 'subject', 'task']) assert.ok(t.$(`[data-filters="dataruns"] select[data-f="${f}"]`), `no ${f} filter`);
  assert.equal(t.$('select[data-f="root"]').querySelectorAll('option').length, 1 + t.fx.data_roots.roots.length);
  assert.match(t.page.main(), /1 more data folder not created yet/);
  assert.ok(t.page.main().includes(t.page.K.esc(t.fx.data_roots.missing[0].path)));
  const row = t.$('#dataruns [data-row]');
  assert.ok(row.dataset.root && row.dataset.version && row.dataset.task, 'a row carries what the filters read');
  assert.deepEqual(t.page.problems(), []);
});

test('Data: checked sessions are loaded and pooled into a table on the page, of the kind chosen', async () => {
  const t = await data(), pool = t.page.K.pool5, ids = t.$$('[data-pool-run]').slice(0, 2).map((c) => c.dataset.poolRun);
  assert.ok(t.$('[data-act="pool-load"]').disabled, 'nothing checked: nothing to load');
  ids.forEach((id) => pool.checked.add(id)); pool.kind = 'events';
  await t.page.act({dataset: {act: 'pool-load'}});
  assert.equal(t.asked.length, 1);
  assert.match(t.asked[0], /kind=events/);
  assert.equal(decodeURIComponent(/runs=([^&]+)/.exec(t.asked[0])[1]).split(',').length, 2);
  assert.equal(t.$('[data-pool-count]').textContent, '4 of 4 rows');
  assert.deepEqual(t.$$('[data-pool-table] th').map((h) => h.textContent.trim().split(/\s/)[0]), TABLE.columns);
  assert.ok(t.$('[data-do="pool-csv"]'), 'the pooled table can be downloaded');
  assert.ok(t.$('[data-name="pool"]'), 'the CSV download of the checked files stays');
  assert.deepEqual(t.page.problems(), []);
});

test('Data: a column of numbers sorts as numbers, a column of text as text, and a second press reverses it', async () => {
  const t = await data(), pool = t.page.K.pool5;
  pool.checked.add(t.$('[data-pool-run]').dataset.poolRun);
  await t.page.act({dataset: {act: 'pool-load'}});
  assert.deepEqual({...pool.numeric}, {run: false, trial_index: true, rt_ms: true, outcome: false, rewarded: true});
  const sort = (i) => t.page.act({dataset: {act: 'pool-sort', arg: String(i)}});
  await sort(1); assert.deepEqual(column(t, 1), ['2', '9', '10', '100']);
  assert.equal(t.$$('[data-pool-table] th')[1].getAttribute('aria-sort'), 'ascending');
  await sort(1); assert.deepEqual(column(t, 1), ['100', '10', '9', '2']);
  /* An empty cell is no number: it goes last. */
  await sort(2); assert.deepEqual(column(t, 2), ['95', '310.5', '1e3', '']);
  await sort(3); assert.deepEqual(column(t, 3), ['abort', 'CORRECT', 'Correct', 'fix break'].sort((a, b) => a.localeCompare(b, undefined, {numeric: true})));
  pool.filter = 'correct'; await sort(3);
  assert.equal(t.$('[data-pool-count]').textContent, '2 of 4 rows');
});

test('Results: a session whose trials say rewarded has the Rewarded dial, over the trials that were judged', async () => {
  const t = await data(), s = t.page.K.sessions.find((x) => x.hasData && !x.noTable);
  t.page.B.sessionDials(s); await t.page.settle();
  const html = t.page.B.sessionDials(s);
  assert.match(html, /Rewarded \(2 of 3\)/);
  assert.match(html, />67%</);
});

for (const [columns, rows, accuracy] of [
  [['success'], [['True'], ['True'], ['False'], [''], ['']], 'Correct (2 of 5 trial attempts): 40%'],
  [['success'], [], 'Correct (0 of 0 trial attempts): 0%'],
  [['outcome'], [['Fix break']], 'Trials: 1'],
]) {
  test(`Results labels the recorded attempts: ${accuracy}`, async () => {
    const {page} = await data({columns, rows}, {columns: ['dropped'], rows: [['False']], total: 4, frame_drops: 2});
    const session = page.K.sessions.find((x) => x.hasData && !x.noTable);
    page.B.sessionDials(session); await page.settle();
    page.B.sessionDials(session); await page.settle();
    const html = page.B.sessionDials(session);
    assert.ok(html.includes(`aria-label="${accuracy}"`));
    assert.ok(html.includes('aria-label="Dropped frames (50.0%): 2"'));
  });
}

test('Two session folders that end alike are two sessions', async () => {
  const t = await data(), ids = t.page.K.sessions.map((s) => s.id);
  assert.equal(new Set(ids).size, ids.length);
});

test('Sidebar: each experiment shows its version', async () => {
  const t = await data(), p = t.fx.experiments.projects[0];
  assert.ok(p.version, 'the fixture has a version');
  assert.equal(t.$('#tree a.exp .expver').textContent, `v${p.version}`);
  assert.ok(t.page.K.expLabel(Object.assign({}, p, {version: ''})).indexOf('expver') < 0);
});

test('A saved figure is a key that opens it at full size', async () => {
  const t = await data(), s = t.page.K.sessions.find((x) => x.hasData);
  t.page.B.sessionFigures(s); await t.page.settle();
  const html = t.page.B.sessionFigures(s);
  if (/<img /.test(html)) assert.match(html, /<img [^>]*tabindex="0" role="button" data-large="[^"]+"/);
});

test('A config editor filters its settings as the search is typed', async () => {
  for (const [name, arg, word, text] of [['rig-settings', (fx) => fx.rig_configs.configs[0].name, 'width', 'Search rig settings…'], ['params', () => '', '', 'Search parameters…']]) {
    const fx = fixture('current'), page = await loadWorkspace({answer: answersFrom(fx, (path, body) => { if (body === undefined && path.startsWith('/api/config')) return {values: {}}; if (body === undefined) throw Object.assign(new Error('Not found'), {status: 404}); return {ok: true}; })});
    await page.open(name, arg(fx)); await page.settle();
    const d = page.document.getElementById('u5dialog'), box = d.querySelector('[data-u5-find]');
    assert.ok(box, `${name} has no search`);
    assert.equal(box.getAttribute('placeholder'), text);
    if (!word) continue;
    const shown = () => [...d.querySelectorAll('.fld5')].filter((f) => !f.hasAttribute('data-miss')).map((f) => f.dataset.fld);
    const all = shown().length, type = async (v) => { box.value = v; box.dispatchEvent({type: 'input', target: box}); await page.settle(); };
    await type(word);
    assert.ok(shown().length > 0 && shown().length < all);
    assert.ok(shown().every((p) => /width/.test(p)), shown().join(' '));
    assert.ok([...d.querySelectorAll('.d5-sec')].some((x) => x.hasAttribute('data-miss')), 'a section with nothing left is hidden');
    await type('no such setting'); assert.equal(shown().length, 0); assert.equal(d.querySelector('[data-u5-none]').hidden, false);
    await type(''); assert.equal(shown().length, all); assert.equal(d.querySelector('[data-u5-none]').hidden, true);
  }
});

test('The session record lists what the dashboard kept of the launch, each readable', async () => {
  const fx = fixture('current'), d = fx.sessions.sessions[0], asked = [];
  d.launch = 'f79fe0b4760d435bb4dc14102edda867';
  fx.sessions.launches = [{id: d.launch, mode: 'simulate', status: 'completed', started: '2026-11-26T10:00:00', finished: '2026-11-26T10:02:00', subject: d.subject, session: d.session, files: ['console.log', 'launch.json', 'run.json', 'rig.yaml']}];
  const page = await loadWorkspace({answer: answersFrom(fx, (path, body) => { if (body === undefined && path.startsWith('/api/manage/launch-text')) { asked.push(path); return {name: 'run.json', size: 12, truncated: false, tail: false, text: '{"id": "f7"}'}; } if (body === undefined) throw Object.assign(new Error('Not found'), {status: 404}); return {ok: true}; })});
  const s = page.K.sessions.find((x) => x.launch === d.launch);
  await page.go(`#/sessions/${s.id}`);
  const keys = [...page.document.querySelectorAll('[data-name="launch-text"]')];
  assert.deepEqual(keys.map((k) => k.textContent), ['console.log', 'launch.json', 'run.json', 'rig.yaml']);
  await page.open('launch-text', keys[2].dataset.arg); await page.settle();
  assert.match(asked[0], new RegExp(`run=${d.launch}&name=run.json`));
  assert.ok(page.dialog().includes('{\n  &quot;id&quot;: &quot;f7&quot;\n}'));
});

test('A session no launch here started shows how its own record says it ended, and when', async () => {
  const fx = fixture('current'), [a, b, c] = fx.sessions.sessions;
  fx.sessions.launches = [];
  for (const d of fx.sessions.sessions) { d.launch = null; delete d.status; delete d.started; delete d.ended; }
  Object.assign(a, {status: 'stopped', started: '2026-11-26T10:00:05+00:00', ended: '2026-11-26T10:02:00+00:00'});
  Object.assign(b, {status: 'failed', started: '2026-11-25T09:00:00+00:00', ended: '2026-11-25T09:00:30+00:00'});
  const page = await loadWorkspace({answer: answersFrom(fx)});
  const of = (d) => page.K.sessions.find((s) => s.dataId === d.id && s.root === d.root);
  assert.deepEqual([of(a).status, of(a).started, of(a).finished, of(a).seconds], ['stopped', a.started, a.ended, 115]);
  assert.match(page.K.statusTag(of(a)), /Stopped/);
  assert.match(page.K.statusTag(of(b)), /Failed/);
  /* A card from before it kept them: the day, and nothing said against its having finished. */
  assert.deepEqual([of(c).status, of(c).started], ['completed', c.date || '']);
});

test('What an upload is asking stays where it was when the page is drawn again', async () => {
  const fx = fixture('current');
  fx.servers.servers = [{id: 'srv1', name: 'bench', protocol: 'local', localPath: '/archive'}];
  fx.servers.default = 'srv1';
  const posted = [];
  const page = await loadWorkspace({hash: '#/data', answer: answersFrom(fx, (path, body) => {
    if (body === undefined && path.startsWith('/api/upload/job')) return {job: null};
    if (body === undefined) throw Object.assign(new Error('Not found'), {status: 404});
    if (path.startsWith('/api/upload/')) posted.push(path);
    if (path === '/api/upload/preview') return {groups: []};
    return {ok: true};
  })});
  /* The session's own panel, below the table; the same key in a row's menu asks in the table's panel. */
  const key = () => page.document.querySelectorAll('main .c6 [data-act=do][data-do=upload]')[0];
  const box = () => page.document.querySelector(`main [data-up-box="${key().dataset.arg}"]`);
  assert.ok(key() && box(), 'the Data page has no upload for one session');
  await page.act(key());
  assert.deepEqual(posted, ['/api/upload/preview']);
  const asked = box(), go = () => [...box().querySelectorAll('button')].find((b) => /Upload now/.test(b.textContent));
  assert.ok(go(), asked.textContent);
  // Something read arrives, a run ends: the page is drawn again, and the question is still there, with its keys.
  page.K.rerender(true); await page.settle();
  assert.equal(box(), asked);
  assert.ok(page.document.getElementById('main').contains(asked));
  go().fire ? go().fire('click') : go().dispatchEvent({type: 'click', target: go()});
  await page.settle();
  assert.deepEqual(posted, ['/api/upload/preview', '/api/upload/start']);
  assert.equal(box().firstChild, null);
  assert.deepEqual(page.problems(), []);
});
