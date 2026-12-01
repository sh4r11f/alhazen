/* After a stop asked for here, the console ends with one line and the interrupt's traceback is folded under Details,
 * with every line of the log still in the page. A traceback of a run the dashboard did not stop is drawn as written. */
import test from 'node:test';
import assert from 'node:assert/strict';
import {loadWorkspace, answersFrom, fixture} from './load_workspace.mjs';

const RUN = 'b'.repeat(32);
const LOG = ['RIGHT or SPACE   next display', 'Traceback (most recent call last):', '  File "/exp/run.py", line 9, in <module>', '    display.flip()', 'KeyboardInterrupt', ''].join('\n');
const text = (html) => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();

async function ended(status, stop) {
  const fx = fixture('current'), pid = fx.experiments.projects[0].id;
  const launch = {id: RUN, project: pid, mode: 'demo', status, started: new Date(Date.now() - 20000).toISOString(), finished: new Date().toISOString(), subject: '', session: 1, parameter_set: 'task'};
  fx.sessions.launches = [launch];
  const detail = Object.assign({}, launch, {log: LOG, command: ['python', 'run.py'], artifacts: [], viewer: null, stop});
  const page = await loadWorkspace({answer: answersFrom(fx, (path, body) => {
    if (body !== undefined) return {status: 'ok'};
    if (path.startsWith(`/api/runs/${RUN}`)) return detail;
    throw Object.assign(new Error('Not found'), {status: 404});
  })});
  return {page, detail};
}

test('a stopped run of an older alhazen: the traceback is folded under Details and the console ends with the one line', async () => {
  const {page, detail} = await ended('cancelled', {folds: [[1, 4]], line: 'Stopped from the dashboard'});
  const html = page.K.consoleHtml(detail);
  const fold = html.match(/<details class="stopfold">([\s\S]*?)<\/details>/);
  assert.ok(fold, html);
  assert.match(fold[1], /<summary>Details /);
  assert.ok(!fold[0].includes(' open'), 'the fold starts closed');
  for (const line of ['Traceback (most recent call last):', 'File &quot;/exp/run.py&quot;, line 9, in &lt;module&gt;', 'display.flip()', 'KeyboardInterrupt']) assert.ok(fold[1].includes(line), line);
  const outside = html.replace(fold[0], '');
  assert.doesNotMatch(outside, /Traceback|KeyboardInterrupt/);
  assert.match(outside, /next display/);
  assert.ok(html.trim().endsWith('<div data-stop-line>Stopped from the dashboard</div>'), html);
  assert.equal(html.split('Stopped from the dashboard').length, 2, 'said once');
});

test('a run the dashboard did not stop keeps its traceback as written', async () => {
  for (const stop of [null, undefined]) {
    const {page, detail} = await ended('failed', stop);
    const html = page.K.consoleHtml(detail);
    assert.doesNotMatch(html, /<details|Stopped from the dashboard/);
    assert.equal(text(html), text(LOG.split('\n').map((l) => `<div>${page.K.esc(l)}</div>`).join('')));
  }
});

test('a run that said the line itself is drawn as written, once', async () => {
  const {page} = await ended('cancelled', {folds: [], line: null});
  const html = page.K.consoleHtml({log: 'showing: fixation (1 of 1)\nStopped from the dashboard\n', stop: {folds: [], line: null}});
  assert.equal(html, '<div>showing: fixation (1 of 1)</div><div>Stopped from the dashboard</div>');
});

test('the last lines of a console count the fold as one, and a fold out of range is ignored', async () => {
  const {page, detail} = await ended('cancelled', {folds: [[1, 4]], line: 'Stopped from the dashboard'});
  const two = page.K.consoleHtml(detail, 2);
  assert.match(two, /^<details class="stopfold">/);
  assert.match(two, /Stopped from the dashboard<\/div>$/);
  assert.doesNotMatch(page.K.consoleHtml(Object.assign({}, detail, {stop: {folds: [[3, 99], [-1, 2]], line: null}})), /<details/);
});

test('Run output of the stopped run draws without a problem', async () => {
  const {page} = await ended('cancelled', {folds: [[1, 4]], line: 'Stopped from the dashboard'});
  assert.deepEqual(page.problems(), []);
});
