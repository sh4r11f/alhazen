/* Where a run shows. Session setup: its state, clock and trial, the Console, the command and the way to Live session,
 * and nothing of the live view, in any mode; one line once it finished or was stopped; the reason and the Console
 * kept when it failed or was refused, until dismissed. Live session: the session's own live monitor framed, the bar
 * of its panel groups above it, the Console | Media switch under it. */
import test from 'node:test';
import assert from 'node:assert/strict';
import {loadWorkspace, answersFrom, fixture} from './load_workspace.mjs';

const RUN = 'b'.repeat(32);
const MONITOR = 'http://127.0.0.1:45000/?token=abc';
const text = (html) => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');
const LIVE_VIEW = [/data-mon-frame/, /data-monbar/, /data-live="viewer"/, /data-live="media"/, /data-otabs/, /data-live="phasestrip"/, /role="tablist"/];

async function started(mode, hash, detail = {}) {
  const fx = fixture('current'), pid = fx.experiments.projects[0].id;
  const launch = {id: RUN, project: pid, mode, status: 'running', started: new Date().toISOString(), finished: null, subject: '', session: 1, parameter_set: 'task'};
  fx.experiments.active = RUN;
  fx.sessions.launches = [launch];
  /* Each answer is a fresh copy, as from a server: the page reads its parts again in place. */
  const answers = answersFrom(fx, (path, body) => {
    if (body !== undefined) return {status: 'ok'};
    if (path.startsWith(`/api/runs/${RUN}/monitor`)) return {seq: {}, trial: null};
    if (path.startsWith(`/api/runs/${RUN}/live`)) return {available: false};
    if (path.startsWith(`/api/runs/${RUN}`)) return Object.assign({}, launch, {log: 'running dot-probe\n', command: ['python', 'run.py'], artifacts: [], viewer: null, monitor: MONITOR}, detail);
    throw Object.assign(new Error('Not found'), {status: 404});
  });
  const page = await loadWorkspace({answer: (path, body) => structuredClone(answers(path, body))});
  /* The run ends: the launcher reports it, and the page reads the runs again. */
  page.end = async (status, more = {}) => {
    Object.assign(launch, {status, finished: new Date().toISOString()}, more);
    fx.experiments.active = null;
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
    if (mode === 'simulate') assert.match(html, /data-live="trial"/); else assert.doesNotMatch(html, /data-live="trial"/);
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
  assert.equal(frame.src || frame.getAttribute('src'), MONITOR + '&framed=1');
  assert.equal(frame.hidden, false);
  const open = page.document.querySelector('[data-mon-open]');
  assert.equal(open.getAttribute('href'), MONITOR);
});

test('Live session frames the dashboard’s own monitor page for a run whose alhazen it can read', async () => {
  const page = await started('simulate', '#/live', {monitor_adapted: true, alhazen_version: '3.9.9'});
  const frame = page.document.querySelector('[data-mon-frame]');
  const src = frame.src || frame.getAttribute('src');
  assert.match(src, new RegExp(`/api/runs/${RUN}/monitor-page\\?token=[^&]+&framed=1$`));
  assert.doesNotMatch(src, /45000|token=abc/, 'neither the session’s server nor its token');
  assert.equal(page.document.querySelector('[data-mon-own]').hidden, true);
});

test('an alhazen the dashboard cannot read is framed as its own page, and the page says so in one line', async () => {
  const page = await started('simulate', '#/live', {monitor_adapted: false, alhazen_version: '3.2.0'});
  const frame = page.document.querySelector('[data-mon-frame]');
  assert.equal(frame.src || frame.getAttribute('src'), MONITOR + '&framed=1');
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
