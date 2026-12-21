/* A rig config's measurements on the Rigs page (workspace_rig_measure.js):
 * the pure part on its own, and the section on the fake page through the real
 * Rigs page (workspace_manage.js) against the fake launcher. The server is
 * the authority (cli/rig_measurements.py); these tests hold the page to what
 * it is sent and what it sends. */
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, it, test } from 'node:test';
import vm from 'node:vm';

import { FakeDocument } from './fake_dom.mjs';

const plain = (v) => JSON.parse(JSON.stringify(v));

const ASSETS = new URL('../../src/alhazen/cli/assets/', import.meta.url);

function load() {
  const context = vm.createContext({});
  vm.runInContext(readFileSync(new URL('workspace_measure.js', ASSETS), 'utf8')
    + '\n' + readFileSync(new URL('workspace_rig_measure.js', ASSETS), 'utf8')
    + '\nthis.RigMeasure = RigMeasure; this.MeasureChoice = MeasureChoice;', context);
  return context;
}

const CATALOG = [
  { key: 'monitor.refresh', group: 'Monitor', title: 'Refresh rate', order: 10, requires: [],
    needs: ['display'], subject: 'none', affects: ['refresh rate', 'frame timing'] },
  { key: 'monitor.luminance', group: 'Monitor', title: 'Luminance & gamma', order: 60, requires: [],
    needs: ['display', 'operator'], subject: 'none', affects: ['gamma'] },
  { key: 'reward.volume', group: 'Reward', title: 'Juice per pulse', order: 70, requires: [],
    needs: ['reward', 'operator', 'display'], subject: 'none', affects: ['juice per pulse'] },
  { key: 'tracker.calibration', group: 'Eye tracker', title: 'Calibration', order: 80, requires: [],
    needs: ['tracker', 'display'], subject: 'required', affects: ['gaze calibration'] },
];

const PROJECT = Object.freeze({
  id: 'p', name: 'demo-folder', title: 'Demo task', slug: 'demo', title_error: null,
  path: 'C:/projects/demo', python: 'python', available: true,
  rigs: [], rigs_note: null, configs: ['configs/task.yaml'], scripts: [],
  parameter_sets: [{ label: 'task', task: null, params: 'configs/task.yaml' }],
  default_parameter_set: 'task', parameter_sets_error: null,
  machine_rig: { id: 'c-booth', name: 'booth', sha256: 'sha-booth', data_root: 'data' },
  machine_rigs: { default: 'c-booth', configs: [{ id: 'c-booth', name: 'booth', default: true, problem: null }] },
});

const REV2 = { id: 'c-booth', name: 'booth', revision: 2, sha256: 'sha-old' };
const REV3 = { id: 'c-booth', name: 'booth', revision: 3, sha256: 'sha-booth' };

function view(overrides = {}) {
  return {
    id: 'c-booth', name: 'booth', count: 2, catalog: CATALOG, run: null, measuring: null, busy: null,
    latest: {
      'monitor.refresh': { key: 'monitor.refresh', title: 'Refresh rate', state: 'passed', ok: true,
        summary: '120.0 Hz, no late frames', at: '2026-10-30T10:00:00', entry: 'e2', config: REV3,
        affects: ['refresh rate', 'frame timing'], later: null, source: { kind: 'rig' } },
      'monitor.luminance': { key: 'monitor.luminance', title: 'Luminance & gamma', state: 'measured',
        summary: 'gamma 2.210', at: '2026-10-20T10:00:00', entry: 'e1', config: REV2, affects: ['gamma'],
        later: { state: 'cancelled', summary: 'stopped at a prompt', at: '2026-10-30T10:00:00', entry: 'e2' } },
    },
    history: [
      { id: 'e2', at: '2026-10-30T10:00:00', source: { kind: 'rig' }, config: REV3,
        jobs: [{ key: 'monitor.refresh', title: 'Refresh rate', state: 'passed', summary: '120.0 Hz' },
          { key: 'monitor.luminance', title: 'Luminance & gamma', state: 'cancelled' }], applied: [] },
      { id: 'e1', at: '2026-10-20T10:00:00', source: { kind: 'experiment', name: 'amodal-averaging' },
        config: REV2, jobs: [{ key: 'monitor.luminance', title: 'Luminance & gamma', state: 'measured' },
          { key: 'reward.volume', title: 'Juice per pulse', state: 'measured' }],
        applied: [{ what: 'reward', config: REV2 }] },
    ],
    ...overrides,
  };
}

describe('the pure part', () => {
  test('one row per offered measurement in run order, never measured ones said so', () => {
    const { RigMeasure } = load();
    const rows = RigMeasure.rows(view());
    assert.deepEqual(plain(rows.map((r) => r.key)), ['monitor.refresh', 'monitor.luminance', 'reward.volume',
      'tracker.calibration']);
    assert.equal(rows[0].word, 'Passed');
    assert.equal(rows[2].measured, false);
    assert.equal(rows[2].word, 'Not measured');
    assert.deepEqual([...rows[1].affects], ['gamma']);
    assert.equal(rows[1].later.state, 'cancelled');
  });

  test('a measurement the page does not offer (an experiment’s) is still listed', () => {
    const { RigMeasure } = load();
    const v = view();
    v.latest['kde.bead'] = { key: 'kde.bead', title: 'Bead', state: 'passed', at: 'x', affects: [] };
    assert.equal(RigMeasure.rows(v).at(-1).key, 'kde.bead');
  });

  test('counts, where it came from and what it applied, in words', () => {
    const { RigMeasure } = load();
    const [newer, older] = view().history;
    assert.equal(RigMeasure.counts(newer), '1 passed · 1 cancelled');
    assert.equal(RigMeasure.sourceText(newer), 'Rigs page');
    assert.equal(RigMeasure.sourceText(older), 'Run page of amodal-averaging');
    assert.equal(RigMeasure.appliedText(older.applied[0]), 'Reward calibration stored with the config (revision 2)');
    assert.equal(RigMeasure.appliedText({ what: 'gamma', value: 2.214, config: REV3 }),
      'Gamma 2.21 applied to the config (revision 3)');
  });

  test('a measurement taken on an earlier version of the config says so', () => {
    const { RigMeasure } = load();
    const v = view();
    const config = { id: 'c-booth', name: 'booth', sha256: 'sha-booth' };
    assert.equal(RigMeasure.changedSince(v.latest['monitor.refresh'], config), '');
    assert.match(RigMeasure.changedSince(v.latest['monitor.luminance'], config), /revision 2.*changed since/);
    const last = RigMeasure.lastFor(v, config, (s) => s.slice(0, 10));
    assert.deepEqual(plain(last['monitor.refresh']), { text: 'Last on booth: Passed, 2026-10-30', tone: 'ok' });
    assert.match(last['monitor.luminance'].text, /Measured, 2026-10-20 \(config changed since\)/);
    assert.equal(last['reward.volume'], undefined);
  });

  test('a measurement with only an attempt that gave no value says no time or source of its own', () => {
    const { RigMeasure } = load();
    const v = view();
    v.latest['tracker.calibration'] = { key: 'tracker.calibration', title: 'Calibration', state: null, affects: [],
      later: { state: 'unavailable', summary: 'the tracker is a stand-in', at: '2026-10-30T10:00:00', entry: 'e2' } };
    const rows = RigMeasure.rows(v), date = (s) => new Date(s).toISOString().slice(0, 10);
    const attempt = rows.find((r) => r.key === 'tracker.calibration');
    assert.equal(RigMeasure.takenText(attempt, date), 'No value yet: the rig config holds what was typed in.');
    assert.equal(RigMeasure.takenText(rows[0], date), '2026-10-30 · from the Rigs page · config revision 3');
  });

  test('Apply gamma only for a luminance measurement with a result', () => {
    const { RigMeasure } = load();
    const [newer, older] = view().history;
    assert.equal(RigMeasure.canApplyGamma(newer), false);
    assert.equal(RigMeasure.canApplyGamma(older), true);
    // Readings made through the stored correction verify it: never a gamma to apply.
    const verified = { jobs: [{ key: 'monitor.luminance', state: 'passed', through: 'correction' }] };
    assert.equal(RigMeasure.canApplyGamma(verified), false);
    const fitted = { jobs: [{ key: 'monitor.luminance', state: 'measured', through: 'identity' }] };
    assert.equal(RigMeasure.canApplyGamma(fitted), true);
  });

  test('the Run page checklist shows what each measurement last said, ids kept apart', () => {
    const { MeasureChoice } = load();
    const doc = new FakeDocument();
    const box = doc.createElement('div');
    const state = MeasureChoice.create(CATALOG, ['monitor.refresh']);
    MeasureChoice.renderChecklist(box, state, { document: doc, idPrefix: 'rmx-a-',
      last: { 'monitor.refresh': { text: 'Last on booth: Passed', tone: 'ok' } } });
    const boxes = box.querySelectorAll('input');
    assert.equal(boxes[0].id, 'rmx-a-monitor-refresh');
    const lastLine = box.querySelectorAll('span').find((s) => s.className === 'mx-last mx-last-ok');
    assert.equal(lastLine.textContent, 'Last on booth: Passed');
  });
});

/* ---- a report, read ---- */

const TIMING = {
  key: 'monitor.refresh', title: 'Refresh rate & frame timing', state: 'failed', ok: false,
  summary: '494.75 Hz measured against 165 configured, 4 of 120 frames late',
  started: '2026-01-02T03:04:05+00:00', finished: '2026-01-02T03:04:07+00:00',
  detail: {
    n: 120, median: 0.002021243, max: 0.012023195, measured_hz: 494.74506507995847, nominal_hz: 165.0,
    n_dropped: 4, dropped_fraction: 0.03333333333333333, intervals_s: [0.002625, 0.002754],
    notes: ['Close other applications and re-run.'], duration_s: 1.553, something_new_px: 12,
  },
};

test('a report reads as a sentence, a state, a time and labelled numbers, never as JSON', () => {
  const { RigMeasure: R } = load();
  const r = plain(R.reportOf(TIMING));
  assert.equal(r.sentence, '494.75 Hz measured, 165 Hz configured: 4 of 120 frames late');
  assert.equal(r.state, 'failed');
  assert.equal(r.when, '2026-01-02T03:04:07+00:00');
  assert.deepEqual(r.notes, ['Close other applications and re-run.']);
  const rows = Object.fromEntries(r.rows);
  assert.equal(rows['Frames timed'], '120');
  assert.equal(rows['Median frame interval'], '2.02 ms');
  assert.equal(rows['Longest interval'], '12.02 ms');
  assert.equal(rows['Measured refresh rate'], '494.75 Hz');
  assert.equal(rows['Configured refresh rate'], '165 Hz');
  assert.equal(rows['Late frames, share'], '3.3 %');
  assert.equal(rows.Took, '1.6 s');
  assert.equal(rows['Something new'], '12 px');
  assert.equal(rows.Intervals, '2 readings, in the full report');
  for (const [label, value] of r.rows) assert.ok(!/[{}_]|undefined|NaN/.test(label + value), `${label}: ${value}`);
});

test('a measurement that says its own result keeps its words; one with none says so', () => {
  const { RigMeasure: R } = load();
  assert.equal(R.sentence({ summary: 'gamma 2.21 fitted from 17 readings' }), 'Gamma 2.21 fitted from 17 readings');
  assert.equal(R.sentence({ state: 'skipped' }), 'Not run.');
  assert.equal(R.sentence({}), 'No result was recorded.');
  assert.equal(plain(R.reportOf({})).rows.length, 0);
});

test('a report kept before jobs were recorded is read from its measurements', () => {
  const { RigMeasure: R } = load();
  const jobs = plain(R.jobsOf({ measurements: [{ name: 'display timing', ok: false, summary: 'late', n: 3 }] }));
  assert.deepEqual(jobs, [{ title: 'display timing', state: 'failed', summary: 'late', detail: { n: 3 } }]);
  assert.equal(R.jobsOf({ jobs: [TIMING] }).length, 1);
  assert.equal(R.jobsOf(null).length, 0);
});
