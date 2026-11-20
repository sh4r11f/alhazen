/* Live session and Results (workspace_live.js): its pure helpers, and what it
 * draws from a live report and a saved session on the fake page. Nothing here
 * is drawn from a guess: a value the report or the session does not carry
 * leaves its element out. */
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, it } from 'node:test';
import vm from 'node:vm';

import { FakeDocument } from './fake_dom.mjs';

const ASSETS = new URL('../../src/alhazen/cli/assets/', import.meta.url);

/** workspace_live.js in a fresh context with a fake page holding its two
 *  containers (and Results'), and the page's element helper. */
function load() {
  const document = new FakeDocument();
  for (const id of ['live-side', 'live-phases', 'results-body', 'results-actions']) {
    const el = document.createElement(id === 'live-phases' ? 'ol' : 'div');
    el.setAttribute('id', id);
    document.body.appendChild(el);
  }
  const node = (tag, className, text) => {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text !== undefined) el.textContent = text;
    return el;
  };
  const context = vm.createContext({ document, JSON, Math, Number, Promise, Set, Map, String,
    URLSearchParams, encodeURIComponent, window: {} });
  vm.runInContext(readFileSync(new URL('workspace_live.js', ASSETS), 'utf8')
    + '\nthis.WL = WorkspaceLive;', context);
  const byId = (id) => document.getElementById(id);
  return { WL: context.WL, document, node, byId };
}

const plain = (value) => JSON.parse(JSON.stringify(value));

describe('the helpers', () => {
  const { WL } = load();

  it('writes a running time as a clock', () => {
    assert.equal(WL.clock(0), '00:00');
    assert.equal(WL.clock(372.9), '06:12');
    assert.equal(WL.clock(3725), '1:02:05');
    assert.equal(WL.clock(-1), '');
    assert.equal(WL.clock(Number.NaN), '');
  });

  it('names events and outcomes in words, toned by their meaning', () => {
    assert.equal(WL.eventName('FIX_ACQUIRED'), 'Fix acquired');
    assert.equal(WL.outcomeTone('CORRECT'), 'good');
    assert.equal(WL.outcomeTone('FIX_BREAK'), 'warn');
    assert.equal(WL.outcomeTone('NO_SACCADE'), '');
  });

  it('lays out the trials per condition from the grouped panel', () => {
    const grid = WL.conditionGrid({ groups: [
      { label: '0.35', series: 'Up', n: 3 }, { label: '0.1', series: 'Up', n: 2 },
      { label: '0.1', series: 'Down', n: 4 },
    ] });
    assert.deepEqual(plain(grid), { columns: ['0.1', '0.35'], rows: ['Up', 'Down'],
      cells: [[2, 3], [4, null]] });
    assert.equal(WL.conditionGrid({ groups: [] }), null);
  });

  it('reads a session’s trials file by its columns, and only those it has', () => {
    const stats = WL.trialStats({
      columns: ['trial_index', 'outcome', 'success', 'rt_ms', 'completed', 'rewarded'],
      rows: [
        ['1', 'CORRECT', 'True', '200', 'True', 'True'],
        ['2', 'CORRECT', 'True', '300', 'True', 'True'],
        ['3', 'FIX_BREAK', '', '', 'False', 'False'],
        ['4', 'CORRECT', 'False', '400', 'True', 'False'],
      ],
    });
    assert.equal(stats.trials, 4);
    assert.deepEqual(plain(stats.success), { success: 2, of: 3 });
    assert.equal(stats.rt.median, 300);
    assert.equal(stats.rt.q1, 250);
    assert.equal(stats.rt.q3, 350);
    assert.deepEqual(plain(stats.completed), { completed: 3 });
    assert.deepEqual(plain(stats.rewarded), { rewarded: 2, of: 4 });
    assert.deepEqual(plain(stats.outcomes.map((o) => [o.label, o.count])),
      [['CORRECT', 3], ['FIX_BREAK', 1]]);
    const bare = WL.trialStats({ columns: ['trial_index'], rows: [['1']] });
    assert.equal(bare.success, null);
    assert.equal(bare.rt, null);
    assert.deepEqual(plain(bare.outcomes), []);
  });

  it('shows one image per figure, PNG over SVG, with its notes when written', () => {
    const shown = WL.figures({
      images: ['figures/session.svg', 'figures/session.png', 'figures/eye_tracker.svg'],
      files: [{ name: 'figures/session.txt' }],
    });
    assert.deepEqual(plain(shown), [
      { path: 'figures/session.png', title: 'Session', text: 'figures/session.txt' },
      { path: 'figures/eye_tracker.svg', title: 'Eye tracker', text: null },
    ]);
  });
});

describe('Live session', () => {
  const RUN = { id: 'r1', status: 'running', started: '2026-11-19T10:00:00Z' };
  const REPORT = {
    available: true, stale: false, trials: 21,
    outcomes: [{ label: 'CORRECT', name: 'Correct', count: 19 },
      { label: 'FIX_BREAK', name: 'Fix break', count: 2 }],
    success: { success: 19, of: 19 },
    rt: { median: 280, x_label: 'RT (ms)', bins: [{ x0: 200, x1: 400, count: 19 }] },
    conditions: { title: 'Bias by coherence', y_label: 'Bias (°)', groups: [
      { label: '0.1', series: 'Up', mean: 0.2, low: -0.1, high: 0.5, n: 2 },
      { label: '0.2', series: 'Up', mean: 0.4, low: 0.1, high: 0.7, n: 3 },
    ] },
    last_trial: { index: 22, outcome: null, events: [{ event: 'TRIAL_START', ms: 0 },
      { event: 'STIM_ON', ms: 512 }] },
    reward: '5.70 s',
  };

  async function drawn(report, run = RUN, rigParts = []) {
    const page = load();
    const asked = [];
    await page.WL.renderLive({
      run, node: page.node, rigParts,
      api: async (url) => { asked.push(url); return report; },
    });
    return { ...page, asked };
  }

  it('draws the count, the outcomes, the dials, the grid and the means from the report', async () => {
    const { byId, asked } = await drawn(REPORT, RUN, [
      { key: 'display', name: 'Display', readout: '120.0 Hz', lamp: 'off' },
      { key: 'uploads', name: 'Uploads', readout: 'none', lamp: 'off' },
    ]);
    assert.deepEqual(asked, ['/api/runs/r1/live']);
    const side = byId('live-side');
    assert.equal(side.querySelector('.d-big').textContent, '0021');
    assert.deepEqual(plain(side.querySelectorAll('.d-count').map((c) => c.textContent)),
      ['Correct19', 'Fix break2']);
    assert.match(side.querySelector('.d-count-value.good').textContent, /19/);
    assert.deepEqual(plain(side.querySelectorAll('.dial-label').map((l) => l.textContent)),
      ['Correct', 'Median RT (ms)']);
    assert.deepEqual(plain(side.querySelectorAll('.dial-value').map((l) => l.textContent)),
      ['100%', '280']);
    assert.ok(side.querySelector('.cond-grid'));
    assert.ok(side.querySelector('.means-chart'));
    assert.match(side.textContent, /Reward so far: 5\.70 s/);
    /* The rig's lamps: the four parts Live session lists, not the uploads. */
    assert.deepEqual(plain(side.querySelectorAll('.check-name').map((n) => n.textContent)),
      ['Display']);
    const phases = byId('live-phases');
    assert.equal(phases.hidden, false);
    assert.deepEqual(plain(phases.children.map((li) => li.textContent)),
      ['Trial start+0 ms', 'Stim on+512 ms']);
    assert.equal(phases.children[1].classList.contains('current'), true);
  });

  it('leaves out what the report does not carry', async () => {
    const { byId } = await drawn({ available: true, stale: false, trials: 3, outcomes: [],
      success: null, rt: null, conditions: null, last_trial: null, reward: null });
    const side = byId('live-side');
    assert.equal(side.querySelector('.d-big').textContent, '0003');
    assert.equal(side.querySelector('.dial'), null);
    assert.equal(side.querySelector('.cond-grid'), null);
    assert.equal(side.querySelector('.means-chart'), null);
    assert.equal(byId('live-phases').hidden, true);
  });

  it('says what it waits for while the monitor has not reported, and keeps an ended run’s last report', async () => {
    const waiting = await drawn({ available: false, stale: false, problem: null });
    assert.match(waiting.byId('live-side').textContent, /Waiting for the session’s live monitor/);
    const ended = await drawn({ ...REPORT, stale: true }, { ...RUN, status: 'completed' });
    assert.match(ended.byId('live-side').textContent, /Trials, last report/);
    assert.match(ended.byId('live-side').textContent, /session has ended; these are the last counts/);
  });
});

describe('Results', () => {
  const PROJECT = { id: 'p' };
  const RUN = { id: 'l1', status: 'completed', mode: 'simulate' };
  const SAVED = {
    tables: [{ kind: 'trials', name: 'sub-01_trials.csv' }],
    images: ['figures/behavior.png', 'figures/behavior.svg'],
    files: [{ name: 'figures/behavior.txt' }],
    page: 'figures/live_monitor.html',
  };
  const TABLE = { columns: ['outcome', 'success', 'rt_ms', 'completed'], rows: [
    ['CORRECT', 'True', '250', 'True'], ['CORRECT', 'True', '350', 'True'],
    ['FIX_BREAK', '', '', 'False'],
  ] };

  function answers(overrides = {}) {
    const routes = {
      '/api/manage/history': { launches: [{ id: 'l1', session_folder: { root: 'data', run: 'v1/sub-01' } }] },
      '/api/data/run': SAVED,
      '/api/data/table': TABLE,
      '/api/data/text': { text: 'a  Reaction time. n 2\n' },
      ...overrides,
    };
    return async (url) => {
      const path = url.split('?')[0];
      if (!(path in routes)) throw new Error(`no route ${url}`);
      return routes[path];
    };
  }

  async function results(api, run = RUN) {
    const page = load();
    const link = (className, text, id, view) => {
      const a = page.node('a', className, text);
      a.href = `/?project=${id}&view=${view}`;
      return a;
    };
    await page.WL.renderResults({ project: PROJECT, run, api, node: page.node, link, token: 't' });
    await new Promise((resolve) => setImmediate(resolve));
    return page;
  }

  it('draws the dials from the trials file and each figure with its notes', async () => {
    const { byId } = await results(answers());
    const body = byId('results-body');
    assert.deepEqual(plain(body.querySelectorAll('.dial-label').map((l) => l.textContent)),
      ['Correct', 'Median reaction time', 'Completed of 3 trials']);
    assert.deepEqual(plain(body.querySelectorAll('.dial-value').map((l) => l.textContent)),
      ['100.0%', '300 ms', '2']);
    const figures = body.querySelectorAll('.result-figure');
    assert.equal(figures.length, 1);
    assert.equal(figures[0].querySelector('h2').textContent, 'Behavior');
    assert.match(figures[0].querySelector('img').src, /name=figures%2Fbehavior\.png/);
    assert.match(figures[0].querySelector('.figure-note').textContent, /Reaction time/);
    /* Open in Data, the saved monitor, and the trials file to download. */
    const actions = byId('results-actions');
    assert.deepEqual(plain(actions.children.map((a) => a.textContent)),
      ['Open in Data', 'Saved live monitor', 'Download trials']);
    assert.match(actions.children[2].href, /^\/data\/download\?.*name=sub-01_trials\.csv/);
  });

  it('says plainly when a run has no session folder, and while it still runs', async () => {
    const none = await results(answers({ '/api/manage/history': { launches: [{ id: 'l1', session_folder: null }] } }),
      { ...RUN, mode: 'movie' });
    assert.match(none.byId('results-body').textContent, /writes no session folder/);
    const running = await results(answers(), { ...RUN, status: 'running' });
    assert.match(running.byId('results-body').textContent, /still running/);
  });
});
