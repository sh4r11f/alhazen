/* The live monitor page served by the dashboard (cli/monitor_proxy.py): it
 * asks under API_BASE, and stops asking, with no error, once the dashboard
 * answers that the session's monitor is gone. */
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { SAVED_STATE, loadLiveMonitor, settle } from './load_live_monitor.mjs';

const BASE = '/api/runs/r1/monitor';
const ok = (body) => ({ ok: true, status: 200, headers: new Map(), text: async () => '', json: async () => body,
  arrayBuffer: async () => new ArrayBuffer(0) });
const gone = () => ({ ok: true, status: 204, headers: new Map([['X-Alhazen-Monitor', 'gone']]), text: async () => '',
  json: async () => { throw new Error('no body'); }, arrayBuffer: async () => new ArrayBuffer(0) });

function live(answer, apiBase = BASE) {
  return loadLiveMonitor({
    staticState: null, search: '?token=abc&framed=1', apiBase,
    fetch: (url) => answer(url),
  });
}

test('every request goes under the dashboard’s path for the run', async () => {
  const page = live((url) => (url.includes('/api/state') ? ok({ ...SAVED_STATE, status: 'running' }) : new Promise(() => {})));
  await settle();
  assert.ok(page.fetches.length > 0);
  for (const f of page.fetches) assert.ok(f.url.startsWith(BASE + '/api/'), f.url);
});

test('the session’s own page asks its own server', async () => {
  const page = live((url) => (url.includes('/api/state') ? ok({ ...SAVED_STATE, status: 'running' }) : new Promise(() => {})), undefined);
  await settle();
  for (const f of page.fetches) assert.ok(f.url.startsWith('/api/'), f.url);
});

test('once the monitor is gone the page stops asking and logs nothing', async () => {
  let ended = false;
  const page = live((url) => (ended ? gone() : url.includes('/api/state') ? ok({ ...SAVED_STATE, status: 'running' }) : new Promise(() => {})));
  await settle();
  ended = true;
  for (let i = 0; i < 4; i++) { page.runTimers(); await settle(); }
  assert.equal(page.get('monitorGone'), true);
  const asked = page.fetches.length;
  for (let i = 0; i < 4; i++) { page.runTimers(); page.runFrames(); await settle(); }
  assert.equal(page.fetches.length, asked, 'nothing more is asked');
  assert.deepEqual(page.consoleErrors, []);
});
