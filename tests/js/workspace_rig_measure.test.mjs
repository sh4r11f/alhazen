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
import { loadWorkspace, plain, settle } from './load_workspace.mjs';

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

  test('Apply gamma only for a luminance measurement with a result', () => {
    const { RigMeasure } = load();
    const [newer, older] = view().history;
    assert.equal(RigMeasure.canApplyGamma(newer), false);
    assert.equal(RigMeasure.canApplyGamma(older), true);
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

/* The Rigs page with one config, booth, whose measurements are `answer`. */
async function rigsWithMeasurements(answer) {
  const app = loadWorkspace({ search: '?view=rigs', measure: true });
  app.server.state = { projects: [PROJECT], runs: [], active: null };
  app.server.rigs = { booth: { name: 'booth', source: 'machine', extends: null, values: {} } };
  app.server.machineRigs = {
    machine: { id: 'mc_0123456789abcdef', label: 'bench' }, default: 'c-booth',
    configs: [{ id: 'c-booth', name: 'booth', default: true, file: 'C:/state/machine-rig/rig-booth.yaml',
      folder: 'C:/state/machine-rig', text: 'monitor: {}\n', sha256: 'sha-booth',
      values: { monitor: { width_px: 1920 }, display: { backend: 'psychopy' }, devices: {} },
      problem: null, revision: 3, saves: [], legacy: true,
      measured: { at: '2026-10-30T10:00:00', count: 2, results: 2, failed: 0, measuring: false },
      sync: { state: 'synced', platform_revision: 7 } }],
    sync: { connected: false, state: 'not-connected' }, migrated: null, error: null,
  };
  app.server.rigMeasurements = { 'c-booth': answer };
  await app.run('refresh()');
  await settle();
  await settle();
  const panel = app.document.querySelectorAll('section').find((s) => s.getAttribute('id') === 'm-machine');
  const row = panel.querySelectorAll('article').find((a) => a.dataset.config === 'c-booth');
  return { app, row };
}

const buttonIn = (where, text) => where.querySelectorAll('button').find((b) => b.textContent === text);

describe('the Measure section on the Rigs page', () => {
  it('says when the config was last measured and opens its measurements', async () => {
    const { app, row } = await rigsWithMeasurements(view());
    assert.match(row.textContent, /Measured/);
    assert.match(row.textContent, /2 with a result/);
    buttonIn(row, 'Measure').fire('click');
    await settle();
    await settle();
    const section = row.querySelector('.rmx');
    assert.ok(section, 'the Measure section is drawn under the config');
    assert.match(section.textContent, /Measure booth/);
    const latest = section.querySelector('.rmx-latest');
    assert.match(latest.textContent, /Refresh rate.*120\.0 Hz, no late frames.*Passed/);
    assert.match(latest.textContent, /Taken on revision 2; the config has changed since/);
    assert.match(latest.textContent, /Later: cancelled, stopped at a prompt/);
    assert.match(latest.textContent, /Juice per pulse.*Not measured/);
    assert.match(section.textContent, /Run page of amodal-averaging/);
    assert.match(section.textContent, /Reward calibration stored with the config \(revision 2\)/);
    assert.ok(buttonIn(section, 'Apply gamma'), 'offered for the measured luminance');
    assert.equal(app.fetches.filter((f) => f.url.includes('/api/machine-rigs/measurements?id=c-booth')).length, 1);
  });

  it('starts a measurement of the ticked jobs, with a subject when one is needed', async () => {
    const { app, row } = await rigsWithMeasurements(view());
    buttonIn(row, 'Measure').fire('click');
    await settle();
    await settle();
    const section = row.querySelector('.rmx');
    const start = buttonIn(section, 'Start');
    assert.equal(start.disabled, true, 'nothing ticked yet');
    const box = section.querySelectorAll('input').find((i) => i.value === 'tracker.calibration');
    box.checked = true;
    box.fire('change');
    const subject = section.querySelector('.rmx-field').querySelector('input');
    assert.ok(subject, 'a subject is asked for the tracker');
    subject.value = 's07';
    subject.fire('input');
    let sent = null;
    app.server.rigWrites = (path, body) => {
      if (path !== '/api/machine-rigs/measure') return undefined;
      sent = body;
      return view({ run: { id: 'r1', status: 'running', measurements: ['tracker.calibration'],
        measurement: { done: 0, total: 1, jobs: [{ key: 'tracker.calibration', title: 'Calibration', state: 'running' }] },
        live: 'http://127.0.0.1:5000/?token=abc' }, measuring: 'c-booth' });
    };
    app.server.rigMeasurements['c-booth'] = view({ run: { id: 'r1', status: 'running',
      measurements: ['tracker.calibration'], measurement: { done: 0, total: 1, jobs: [] } }, measuring: 'c-booth' });
    buttonIn(section, 'Start').fire('click');
    await settle();
    await settle();
    assert.deepEqual(plain(sent), { id: 'c-booth', measurements: ['tracker.calibration'], subject: 's07',
      windowed: false, answers: 'rig', inputs: {} });
    assert.match(section.textContent, /Measuring now/);
    assert.ok(buttonIn(section, 'Stop'));
    assert.ok(app.timers.length > 0, 'it polls while the run goes on');
  });

  it('declares parameters, then answers the run’s prompts on the page', async () => {
    const { app, row } = await rigsWithMeasurements(view({ catalog: [...CATALOG.filter((e) => e.key !== 'reward.volume'),
      { key: 'reward.volume', group: 'Reward', title: 'Juice per pulse', order: 70, requires: [],
        needs: ['reward', 'operator', 'display'], subject: 'none',
        inputs: ['trains (count)', 'volume_ml (mL)'], results: ['volume_ml'] }] }));
    buttonIn(row, 'Measure').fire('click');
    await settle();
    await settle();
    const section = row.querySelector('.rmx');
    const box = section.querySelectorAll('input').find((i) => i.value === 'reward.volume');
    box.checked = true;
    box.fire('change');
    const here = section.querySelectorAll('input').find((i) => i.type === 'radio' && i.value === 'dashboard');
    here.checked = true;
    here.fire('change');
    const trains = section.querySelectorAll('input').find((i) => i.dataset.parameter);
    assert.ok(trains, 'the trains are offered as a parameter');
    assert.equal(section.querySelectorAll('input').filter((i) => i.dataset.parameter).length, 1,
      'the beaker’s volume is not: it is read during the run');
    trains.value = '3';
    trains.fire('input');
    const sent = [];
    const waiting = view({ run: { id: 'r1', status: 'running', answers: 'dashboard', measurements: ['reward.volume'],
      measurement: { answers: 'dashboard', current: 'reward.volume', done: 0, total: 1,
        prompt: { id: 'p1', kind: 'confirm', text: 'ARM THE PUMP?' },
        jobs: [{ key: 'reward.volume', title: 'Juice per pulse', state: 'waiting', waiting_for: 'ARM THE PUMP?' }] } },
    measuring: 'c-booth' });
    app.server.rigWrites = (path, body) => {
      sent.push([path, plain(body)]);
      return path === '/api/measure/answer' ? { id: 'p1', answer: true } : waiting;
    };
    app.server.rigMeasurements['c-booth'] = waiting;
    buttonIn(section, 'Start').fire('click');
    await settle();
    await settle();
    assert.deepEqual(sent[0], ['/api/machine-rigs/measure', { id: 'c-booth', measurements: ['reward.volume'],
      subject: '', windowed: false, answers: 'dashboard', inputs: { 'reward.volume.trains': '3' } }]);
    assert.match(section.textContent, /Answer needed/);
    assert.match(section.textContent, /ARM THE PUMP\?/);
    buttonIn(section, 'Yes').fire('click');
    await settle();
    assert.deepEqual(sent.find(([p]) => p === '/api/measure/answer'), ['/api/measure/answer', { run: 'r1', prompt: 'p1', answer: true }]);
  });

  it('refuses to start while a session holds the rig, saying why', async () => {
    const { row } = await rigsWithMeasurements(view({ busy: 'A session is running. Finish or stop it before measuring a rig.' }));
    buttonIn(row, 'Measure').fire('click');
    await settle();
    await settle();
    const section = row.querySelector('.rmx');
    const box = section.querySelectorAll('input').find((i) => i.value === 'monitor.refresh');
    box.checked = true;
    box.fire('change');
    assert.equal(buttonIn(section, 'Start').disabled, true);
    assert.match(section.textContent, /A session is running/);
  });
});

describe('Measure rig on an experiment’s Run page', () => {
  it('shows what each measurement last said on the chosen config, and the way to them on Rigs', async () => {
    const app = loadWorkspace({ search: '?view=run', measure: true });
    app.server.state = { projects: [{ ...PROJECT, measurements: CATALOG, measurements_error: null }], runs: [],
      active: null };
    app.server.rigs = { booth: { name: 'booth', source: 'machine', extends: null, values: {} } };
    app.server.configs = { 'configs/task.yaml': { text: 'trials: 4\n', values: { trials: 4 } } };
    app.server.rigMeasurements = { 'c-booth': view() };
    await app.run('refresh()');
    await settle();
    app.byId('mode').value = 'measure';
    app.byId('mode').fire('change');
    for (let i = 0; i < 6; i += 1) await settle();
    await app.run('renderMeasurements()');
    for (let i = 0; i < 4; i += 1) await settle();
    const list = app.byId('measurement-list');
    assert.match(list.textContent, /Last on booth: Passed/);
    assert.match(list.textContent, /Last on booth: Measured, .*\(config changed since\)/);
    assert.equal(app.byId('measurements-kept').hidden, false);
    assert.match(app.byId('measurements-kept-text').textContent, /Kept with booth.*Last measured/);
  });
});
