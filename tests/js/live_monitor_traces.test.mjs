/* The eye-trace panel (panels.py's "traces" form): one line per trial,
 * newest on top at full strength, a gap in the samples a gap in the line,
 * the legend by condition, and a table of the trials.
 *
 * Run: node --test "tests/js/*.test.mjs"
 */

import assert from 'node:assert/strict';
import { beforeEach, describe, it } from 'node:test';

import { hostFor, loadLiveMonitor } from './load_live_monitor.mjs';

let live_monitor;
beforeEach(() => {
  live_monitor = loadLiveMonitor();
});

const path = (tx, ty) => [[0, 0], [tx * 0.3, ty * 0.3], [tx * 0.8, ty * 0.8], [tx, ty]];

const DATA = {
  form: 'traces',
  series: [
    { name: 'down', display_name: 'Down', slot: 1 },
    { name: 'up', display_name: 'Up', slot: 2 },
  ],
  traces: [
    { trial: 1, s: 0, level: 'down', duration_ms: 310, segments: [path(6, 6)] },
    { trial: 2, s: 1, level: 'up', duration_ms: 290, segments: [path(-6, -6)] },
    // A blink: two segments, never joined.
    { trial: 3, s: 0, level: 'down', duration_ms: 305, segments: [[[0, 0], [1, 1]], [[4, 4], [6, 6]]] },
  ],
  targets: [[6, 6], [-6, -6]],
  limit: 8,
  latest: 3,
  x_label: 'Gaze x (°)',
  y_label: 'Gaze y (°)',
  color_label: 'motion',
  display_color_label: 'Motion',
};

describe('drawTraces', () => {
  it('draws every segment as its own line and the newest on top', () => {
    const host = hostFor(live_monitor, 480);
    const legendHost = hostFor(live_monitor);
    live_monitor.get('drawTraces')(legendHost, host, DATA);
    const svg = host.querySelector('svg');
    const lines = svg.querySelectorAll('path').filter((p) => p.classList.contains('trace'));
    // Trials 1 and 2 one segment each, trial 3 two: four lines, no jump across the gap.
    assert.equal(lines.length, 4);
    const latest = lines.filter((p) => p.classList.contains('latest'));
    assert.equal(latest.length, 2);
    assert.ok(lines.indexOf(latest[0]) > lines.indexOf(lines.find((p) => !p.classList.contains('latest'))),
      'the latest trial is drawn after the older ones');
    assert.match(latest[0].getAttribute('style'), /stroke-width:2\.2/);
    lines.forEach((p) => assert.doesNotMatch(p.getAttribute('d'), /NaN/));
    const titles = svg.querySelectorAll('text').map((t) => t.textContent);
    assert.ok(titles.includes('Gaze x (°)') && titles.includes('Gaze y (°)'));
  });

  it('names the levels, the latest trial and the targets in the legend', () => {
    const host = hostFor(live_monitor, 480);
    const legendHost = hostFor(live_monitor);
    live_monitor.get('drawTraces')(legendHost, host, DATA);
    const legend = legendHost.querySelector('div.legend');
    const names = legend.children.filter((i) => !i.classList.contains('legend-title'))
      .map((i) => i.children[1].textContent);
    assert.deepEqual(names, ['Down', 'Up', 'Latest trial', 'Target']);
  });

  it('keeps one scale on both axes', () => {
    const host = hostFor(live_monitor, 640);
    live_monitor.get('drawTraces')(hostFor(live_monitor), host, DATA);
    const latest = host.querySelector('svg').querySelectorAll('path')
      .filter((p) => p.classList.contains('latest'));
    // The last segment runs from (4, 4) to (6, 6): equal steps across and up.
    const [[x0, y0], [x1, y1]] = latest[1].getAttribute('d').slice(1).split('L')
      .map((pair) => pair.split(',').map(Number));
    assert.ok(Math.abs((x1 - x0) + (y1 - y0)) < 0.5, 'a degree right is as long as a degree up');
  });

  it('reads as a table, one row per trial', () => {
    const table = live_monitor.get('tableRows')(DATA);
    assert.deepEqual(Array.from(table.head), ['Trial', 'Motion', 'Duration (ms)', 'Points', 'Start (°)', 'End (°)']);
    const fmt = live_monitor.get('fmt');
    assert.deepEqual(Array.from(table.rows[2]),
      ['3', 'Down', '305', '4', fmt(0) + ', ' + fmt(0), fmt(6) + ', ' + fmt(6)]);
  });

  it('says so when there are no traces', () => {
    const host = hostFor(live_monitor, 400);
    live_monitor.get('drawTraces')(hostFor(live_monitor), host, { ...DATA, traces: [] });
    assert.match(host.textContent, /No data yet/);
  });
});
