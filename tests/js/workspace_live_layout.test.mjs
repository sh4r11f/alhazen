/* Where a run shows. Session setup: its state, clock and trial, the Console, the command and the way to Live session,
 * and nothing of the live view, in any mode; one line once it finished or was stopped; the reason and the Console
 * kept when it failed or was refused, until dismissed. Live session: the session's own live monitor framed, the bar
 * of its panel groups above it, the Console | Media switch under it. */
import test from 'node:test';
import assert from 'node:assert/strict';
import {loadWorkspace, answersFrom, fixture} from './load_workspace.mjs';

const RUN = 'b'.repeat(32);
const tickets = {n: 0};
const MONITOR = 'http://127.0.0.1:45000/?token=abc';
const text = (html) => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');
const LIVE_VIEW = [/data-mon-frame/, /data-monbar/, /data-live="viewer"/, /data-live="media"/, /data-otabs/, /data-live="phasestrip"/, /role="tablist"/];

async function started(mode, hash, detail = {}, report = {available: false}) {
  const fx = fixture('current'), pid = fx.experiments.projects[0].id;
  const launch = {id: RUN, project: pid, mode, status: 'running', started: new Date().toISOString(), finished: null, subject: '', session: 1, parameter_set: 'task'};
  fx.experiments.active = RUN;
  fx.sessions.launches = [launch];
  /* Each answer is a fresh copy, as from a server: the page reads its parts again in place. */
  const answers = answersFrom(fx, (path, body) => {
    if (body !== undefined) return {status: 'ok'};
    if (path.startsWith(`/api/runs/${RUN}/monitor`)) return {seq: {}, trial: null};
    if (path.startsWith(`/api/runs/${RUN}/live`)) return report;
    if (path.startsWith('/api/data/final')) return detail.final || {available: false};
    if (path.startsWith('/api/data/page')) return {url: '/data-page/ticket' + (++tickets.n) + (path.includes('framed=1') && !detail.unreadable ? '?framed=1' : '')};
    if (path.startsWith(`/api/runs/${RUN}`)) return Object.assign({}, launch, {log: 'running dot-probe\n', command: ['python', 'run.py'], artifacts: [], viewer: null, monitor: MONITOR}, detail);
    throw Object.assign(new Error('Not found'), {status: 404});
  });
  const page = await loadWorkspace({answer: (path, body) => structuredClone(answers(path, body))});
  /* The run ends: the launcher reports it, and the page reads the runs again. */
  page.end = async (status, more = {}) => {
    Object.assign(launch, {status, finished: new Date().toISOString()}, more);
    fx.experiments.active = null;
    if (more.data) fx.sessions.sessions = [Object.assign({}, fx.sessions.sessions[0], {launch: RUN}, more.data), ...fx.sessions.sessions.slice(1)];
    await page.S4.refreshRuns(true); await page.settle();
    await page.go('#/sessions'); await page.go('#/setup');
    return page;
  };
  return hash === '#/setup' ? page : page.go(hash);
}

for (const mode of ['simulate', 'demo', 'movie']) {
  test(`Session setup while a ${mode} runs: the status line, the Console, the command and Open Live session; no live view`, async () => {
    const page = await started(mode, '#/setup');
    const html = page.main(), out = text(html);
    assert.match(html, /data-setup-status/);
    assert.match(html, /data-live="state"/);
    assert.match(html, /data-r4-clock/);
    assert.match(html, /data-live="console"/);
    assert.match(out, /Command &amp; working directory/);
    assert.match(html, /<a class="key golive" href="#\/live[^"]*">.*Open Live session<\/a>/s);
    if (mode === 'simulate') assert.match(html, /data-live="trials"/); else assert.doesNotMatch(html, /data-live="trials"/);
    for (const not of LIVE_VIEW) assert.doesNotMatch(html, not);
    assert.doesNotMatch(out, /Fixation breaks|Frame drops|Display now showing/);
    assert.match(out, /Stop run/);
    assert.doesNotMatch(out, /Start run/);
    assert.deepEqual(page.problems(), []);
  });
}

for (const status of ['completed', 'stopped']) {
  test(`Session setup after a run ${status}: the form is back and one line is left`, async () => {
    const page = await (await started('simulate', '#/setup')).end(status);
    const html = page.main(), out = text(html);
    assert.match(html, /data-setup-ended/);
    assert.match(out, /Start run/);
    assert.match(html, /id="f-mode"|Mode/);
    assert.match(html, /data-setup-ended[^>]*>.*href="#\/sessions[^"]*">Sessions<\/a><\/p>/s);
    assert.doesNotMatch(html, /data-live="console"|role="log"|data-setup-status|golive/);
    for (const not of LIVE_VIEW.filter((r) => String(r) !== '/role="tablist"/')) assert.doesNotMatch(html, not);
    assert.deepEqual(page.problems(), []);
  });
}

for (const status of ['stopped', 'failed', 'cancelled']) {
  test(`Live session: a session that reports it ${status} has its monitor frame emptied, as live_monitor's own terminal statuses`, async () => {
    const page = await started('run', '#/live', {}, {available: false, status});
    const html = page.main();
    assert.match(html, /data-mon-frame=""[^>]* hidden=""/);
    assert.match(html, /The session is ending; its live monitor has closed\./);
    assert.deepEqual(page.problems(), []);
  });
}

test('Live session: a session still running keeps its monitor framed', async () => {
  const page = await started('run', '#/live', {}, {available: false, status: 'running'});
  assert.doesNotMatch(page.main(), /The session is ending; its live monitor has closed\./);
});

test('Session setup after a run failed: the reason and the Console stay until dismissed', async () => {
  const page = await (await started('simulate', '#/setup', {log: 'Traceback (most recent call last):\nValueError: no such stage\n'})).end('failed', {returncode: 1});
  let html = page.main();
  assert.match(html, /class="banner bad"/);
  assert.match(html, /role="log"/);
  assert.match(html, /no such stage/);
  assert.match(text(html), /Start run/);
  for (const not of LIVE_VIEW.filter((r) => String(r) !== '/role="tablist"/')) assert.doesNotMatch(html, not);
  const dismiss = page.document.querySelector('[data-act="r4-dismiss"]');
  assert.ok(dismiss, 'a Dismiss key');
  await page.act(dismiss);
  await page.go('#/sessions'); await page.go('#/setup');
  html = page.main();
  assert.doesNotMatch(html, /class="banner bad"|role="log"/);
  assert.match(text(html), /The run opens here when you press Start run/);
  assert.deepEqual(page.problems(), []);
});

test('Live session: the bar of the monitor’s panel groups is above the framed monitor, Console | Media under it', async () => {
  const page = await started('simulate', '#/live');
  const html = page.main();
  const at = (s) => { const i = html.indexOf(s); assert.ok(i >= 0, s); return i; };
  assert.ok(at('data-monbar') < at('data-mon-frame'), 'the plot bar comes before the monitor');
  assert.ok(at('data-mon-frame') < at('data-live="phasestrip"'), 'the phase strip is under the monitor');
  assert.ok(at('data-live="phasestrip"') < at('data-otabs'), 'the Console | Media switch is under the monitor');
  assert.ok(at('data-otabs') < at('data-live="console"'), 'the switch is joined to its pane');
  assert.equal(html.split('role="tablist"').length - 1, 2, 'one bar per level');
  const tabs = [...html.matchAll(/data-act="r4-otab" data-arg="(\w+)"/g)].map((m) => m[1]);
  assert.deepEqual(tabs, ['console', 'media']);
  assert.match(html, /What the session reports/);
  assert.match(html, /data-mon-open/);
  assert.doesNotMatch(html, /data-live="stage"|data-ptabs|data-live="rtchart"/);
  assert.deepEqual(page.problems(), []);
});

test('Live session frames the run’s own monitor, asked for framed', async () => {
  const page = await started('simulate', '#/live');
  const frame = page.document.querySelector('[data-mon-frame]');
  assert.ok(frame);
  assert.equal(frame.src || frame.getAttribute('src'), MONITOR + '&framed=1&theme=light', 'framed, in the dashboard’s theme');
  assert.equal(frame.hidden, false);
  const open = page.document.querySelector('[data-mon-open]');
  assert.equal(open.getAttribute('href'), MONITOR + '&theme=light');
});

test('Live session frames the dashboard’s own monitor page for a run whose alhazen it can read', async () => {
  const page = await started('simulate', '#/live', {monitor_adapted: true, alhazen_version: '3.9.9'});
  const frame = page.document.querySelector('[data-mon-frame]');
  const src = frame.src || frame.getAttribute('src');
  assert.match(src, new RegExp(`/api/runs/${RUN}/monitor-page\\?token=[^&]+&framed=1&theme=light$`));
  assert.doesNotMatch(src, /45000|token=abc/, 'neither the session’s server nor its token');
  assert.equal(page.document.querySelector('[data-mon-own]').hidden, true);
});

test('an alhazen the dashboard cannot read is framed as its own page, and the page says so in one line', async () => {
  const page = await started('simulate', '#/live', {monitor_adapted: false, alhazen_version: '3.2.0'});
  const frame = page.document.querySelector('[data-mon-frame]');
  assert.equal(frame.src || frame.getAttribute('src'), MONITOR + '&framed=1&theme=light', 'framed, in the dashboard’s theme');
  const own = page.document.querySelector('[data-mon-own]');
  assert.equal(own.hidden, false);
  assert.match(own.textContent, /^This experiment runs alhazen 3\.2\.0, whose live monitor the dashboard cannot read; its own page is shown as it is\.$/);
});

test('Live session of a Demo keeps its viewer and frames nothing', async () => {
  const page = await started('demo', '#/live', {viewer: {kind: 'demo', showing: null, keys: [], written: [], clips: []}});
  const html = page.main();
  assert.match(html, /data-live="viewer"/);
  assert.doesNotMatch(html, /data-mon-frame/);
  assert.match(html, /data-otabs/);
});

/* Trials ended early (a fixation break, an abort) are served again, so the session runs more trials than planned. */
const REPORT = {available: true, stale: false, status: 'running', outcomes: [], success: {success: 0, of: 0}, rt: null, last_trial: null, reward: null, controls: []};
test('Live session shows measured zero and later frame drops; old reports show a dash', async () => {
  const page = await started('simulate', '#/live', {}, {...REPORT, frame_drops: 0});
  await page.settle();
  const drops = () => page.document.querySelector('[data-live="drops"]').textContent;
  assert.equal(drops(), '0');
  page.Live.report = {...REPORT, frame_drops: 4};
  page.K.rerender(); await page.settle();
  assert.equal(drops(), '4');
  page.Live.report = {...REPORT};
  page.K.rerender(); await page.settle();
  assert.equal(drops(), '–');
});

for (const [success, correct, percent, label] of [
  [{success: 2, of: 3}, '2 / 3', '67%', 'Correct (2 of 3 completed trials)'],
  [{success: 0, of: 0}, '0 / 0', '–', 'Correct (0 of 0 completed trials)'],
  [null, '0 / 0', '–', 'Correct (completed trials)'],
]) {
  test(`Live Correct uses completed trials: ${JSON.stringify(success)}`, async () => {
    const page = await started('simulate', '#/live', {}, {...REPORT, trials: 5, completed: 3, success});
    await page.settle();
    const doc = page.document;
    const value = doc.querySelector('[data-live="correct"]');
    assert.equal(value.textContent, correct);
    assert.equal(value.nextElementSibling.textContent, label);
    assert.equal(doc.querySelector('[data-live-dial] svg').getAttribute('aria-label'), `${label}: ${percent}`);
  });
}

const counted = (page) => ({
  bar: page.document.querySelector('.out-head [data-live="trials"]').textContent,
  value: page.document.querySelector('.liveside [data-live="trials-n"]').textContent,
  label: page.document.querySelector('.liveside [data-live="trials-k"]').textContent,
});

test('repeated trials are said as repeated, the same in the bar and in the right column', async () => {
  const page = await started('simulate', '#/live', {}, {...REPORT, trials: 22, completed: 20});
  page.Live.total = 20; await page.Live.tick(); await page.settle();
  assert.deepEqual(counted(page), {bar: '20 of 20 done · 2 repeated', value: '20 of 20', label: 'Trials done · 2 repeated'});
  assert.doesNotMatch(text(page.main()), /22 of 20/);
});

test('no trial repeated: done of planned, and nothing about repeats', async () => {
  const page = await started('simulate', '#/live', {}, {...REPORT, trials: 7, completed: 7});
  page.Live.total = 20; await page.Live.tick(); await page.settle();
  assert.deepEqual(counted(page), {bar: '7 of 20 done', value: '7 of 20', label: 'Trials done'});
  assert.equal(page.document.querySelector('.liveside [data-live="breaks"]').textContent, '0');
});

for (const [name, counts, expected] of [
  ['wrong answers and early ends', {trials: 45, completed: 40, success: {success: 39, of: 40}}, '5'],
  ['no success count', {trials: 45, completed: 40, success: null}, '5'],
  ['unknown completion count', {trials: 45, completed: null}, '–'],
  ['missing trial count', {completed: 40}, '–'],
]) {
  test(`Live session counts fixation breaks and aborts with ${name}`, async () => {
    const page = await started('simulate', '#/live', {}, {...REPORT, ...counts});
    await page.Live.tick(); await page.settle();
    const read = (key) => page.document.querySelector(`.liveside [data-live="${key}"]`).textContent;
    assert.equal(read('breaks'), expected);
    if (expected === '5') assert.match(counted(page).label, /5 repeated$/);
    if (counts.success) assert.equal(read('correct'), '39 / 40');
  });
}

test('a session that does not say which trials completed: trials run beside trials planned, never “n of N”', async () => {
  const page = await started('simulate', '#/live', {}, {...REPORT, trials: 22, completed: null});
  page.Live.total = 20; await page.Live.tick(); await page.settle();
  assert.deepEqual(counted(page), {bar: '22 trials · 20 planned', value: '22', label: 'Trials · 20 planned'});
});

test('Session setup says the same count while the run goes on', async () => {
  const page = await started('simulate', '#/setup', {}, {...REPORT, trials: 22, completed: 20});
  page.Live.total = 20; await page.Live.tick(); await page.settle();
  assert.equal(page.document.querySelector('[data-setup-status] [data-live="trials"]').textContent, '20 of 20 done · 2 repeated');
});

test('a report that is late is said beside the monitor, so nothing above it changes height', async () => {
  const page = await started('simulate', '#/live', {}, {...REPORT, stale: true, trials: 3, completed: 3});
  await page.Live.tick(); await page.settle();
  const side = page.document.querySelector('.liveside [data-live="lag"]');
  assert.match(side.textContent, /Showing the last report kept/);
  for (const slot of page.document.querySelectorAll('[data-live="warn"]')) assert.equal(slot.textContent.trim(), '');
});

test('after the run ends the saved monitor is framed where the live one was, with the key for a new tab', async () => {
  const page = await (await started('simulate', '#/live')).end('completed', {data: {page: 'figures/live_monitor.html', trials: 20}});
  await page.go('#/live'); await page.settle();
  const frame = page.document.querySelector('[data-mon-frame]');
  assert.ok(frame, 'the frame stays');
  assert.equal(frame.hidden, false);
  assert.match(frame.dataset.src, /\/data-page\/ticket\d+\?framed=1$/);
  assert.equal(page.document.querySelector('[data-mon-note]').hidden, true);
  const keys = [...page.document.querySelectorAll('.out-head [data-do="open-page"]')];
  assert.deepEqual(keys.map((k) => k.textContent), ['Open saved live monitor']);
  assert.ok(page.document.querySelector('[data-monbar]'), 'the plot bar is there for the saved page’s groups');
  assert.deepEqual(page.problems(), []);
});

test('a run that left no saved monitor keeps the note and frames nothing', async () => {
  const page = await (await started('simulate', '#/live')).end('completed');
  await page.go('#/live'); await page.settle();
  const frame = page.document.querySelector('[data-mon-frame]');
  assert.ok(!frame || frame.hidden);
  assert.equal(page.document.querySelectorAll('[data-do="open-page"]').length, 0);
});

test('a saved monitor the dashboard cannot read is not framed; the key for a new tab stays', async () => {
  const page = await (await started('simulate', '#/live', {unreadable: true})).end('completed', {data: {page: 'figures/live_monitor.html', trials: 20}});
  await page.go('#/live'); await page.settle();
  const frame = page.document.querySelector('[data-mon-frame]');
  assert.ok(!frame || frame.hidden);
  assert.equal(page.document.querySelectorAll('.out-head [data-do="open-page"]').length, 1);
});

test('a saved monitor’s link taken long before Live session is opened is asked for again', async (t) => {
  const page = await (await started('simulate', '#/live')).end('completed', {data: {page: 'figures/live_monitor.html', trials: 20}});
  const before = tickets.n, now = Date.now();
  t.mock.method(Date, 'now', () => now + 130000);
  await page.go('#/live'); await page.settle();
  assert.ok(tickets.n > before, 'a new link');
  assert.match(page.document.querySelector('[data-mon-frame]').dataset.src, new RegExp(`ticket${tickets.n}\\?framed=1$`));
  /* Once the frame shows it, it is not asked for again. */
  const shown = tickets.n;
  await page.go('#/sessions'); await page.go('#/live'); await page.settle();
  assert.ok(tickets.n - shown <= 1);
});

test('after the run ends the bar, the right column and Session setup read the saved monitor’s numbers, not the last live report', async () => {
  const last = Object.assign({}, REPORT, {trials: 22, completed: 19, success: {success: 19, of: 19}, reward: '7.60 s', frame_drops: 4});
  const final = Object.assign({}, REPORT, {available: true, final: true, trials: 23, completed: 20, success: {success: 20, of: 20}, reward: '8.00 s', frame_drops: 5});
  const page = await (await started('simulate', '#/live', {final}, last)).end('completed', {data: {page: 'figures/live_monitor.html', trials: 23}});
  await page.settle(); await page.go('#/setup'); await page.settle();
  assert.match(text(page.document.querySelector('[data-setup-ended]').innerHTML), /20 (of \d+ )?done · 3 repeated/);
  await page.go('#/live'); await page.settle();
  const get = (k) => { const el = page.document.querySelector(`[data-live="${k}"]`); assert.ok(el, k + ' is drawn'); return el.textContent; };
  assert.match(get('trials'), /^20 (of \d+ )?done · 3 repeated$/);
  assert.match(get('trials-n'), /^20/); assert.equal(get('trials-k'), 'Trials done · 3 repeated');
  assert.equal(get('correct'), '20 / 20'); assert.equal(get('reward'), '8.00 s');
  assert.equal(get('drops'), '5');
  /* The page is drawn again (an answer arrives, the runs are read again): the numbers are put back. */
  page.K.rerender(); await page.settle();
  assert.match(get('trials'), /^20 (of \d+ )?done · 3 repeated$/); assert.equal(get('correct'), '20 / 20'); assert.equal(get('reward'), '8.00 s');
  assert.deepEqual(page.problems(), []);
});

test('Session setup while a run goes: Open the Live monitor in a new tab opens the Live monitor page of this experiment', async () => {
  const page = await started('simulate', '#/setup');
  const key = page.document.querySelector('main [data-act="r4-monitor"]');
  assert.equal(key.textContent.trim(), 'Open the Live monitor in a new tab');
  const opened = []; page.window.open = (...a) => { opened.push(a); return null; };
  await page.act(key);
  assert.equal(opened.length, 1);
  assert.match(opened[0][0], /#\/monitor\?project=/);
  /* Not noopener: the new tab is this dashboard's own page and needs this tab's API token (sessionStorage is copied only to a tab this one opened). */
  assert.deepEqual(opened[0].slice(1), ['_blank']);
  /* The page it opens frames the live monitor. */
  await page.go(opened[0][0].slice(opened[0][0].indexOf('#')));
  assert.match(page.main(), /data-mon-frame|data-mon\b/);
  /* No run: no key. */
  const idle = await loadWorkspace({answer: answersFrom(fixture('current'))});
  assert.equal(idle.document.querySelector('main [data-act="r4-monitor"]'), null);
});

test('the handlers no page drew a key for are gone, and every key a page draws has its handler', async () => {
  const page = await started('simulate', '#/setup');
  for (const name of ['simfirst', 'toast', 'theme', 'toggle', 'r4-dtab']) assert.equal(page.K.acts[name], undefined, name);
  assert.equal(typeof page.K.acts['r4-simfirst'], 'function');
  assert.equal(typeof page.K.acts['r4-monitor'], 'function');
  assert.equal(page.window.TrainingLadder.mount, undefined);
  assert.equal(typeof page.window.TrainingLadder.historyPanel, 'function');
  for (const hash of ['#/setup', '#/live', '#/sessions', '#/results', '#/general', '#/data', '#/overview', '#/settings/rigs', '#/settings/servers', '#/settings/experiments']) {
    await page.go(hash);
    for (const n of page.document.querySelectorAll('[data-act]')) assert.equal(typeof page.K.acts[n.dataset.act], 'function', `${hash}: ${n.dataset.act}`);
  }
});
