/* The Training panel (workspace_training.js) and Training mode on the Run
 * page (workspace.js): the ladder drawn in order, the stage the operator
 * chooses, the recommendation shown but never acted on, and what a launch
 * sends.
 *
 * Run: node --test "tests/js/*.test.mjs"
 */

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, it } from 'node:test';
import vm from 'node:vm';


const ASSETS = new URL('../../src/alhazen/cli/assets/', import.meta.url);

function pure() {
  const context = vm.createContext({});
  vm.runInContext(readFileSync(new URL('workspace_training.js', ASSETS), 'utf8'), context);
  return vm.runInContext('TrainingLadder', context);
}

const LADDER = Object.freeze({
  label: 'Pursuit (monkey)', file: 'configs/training-pursuit.yaml', name: 'pursuit',
  title: 'Pursuit training', description: 'From a held fixation to the real trial.',
  stages: [
    { id: 'fixate', number: 1, title: 'Fixate', description: 'Hold the point.', task: 'pursuit-training',
      params: 'task-pursuit-monkey.yaml', overrides: { 'training.mode': 'fixate' },
      success: 'FIXATION_HELD', reward: {}, criterion: null },
    { id: 'saccade', number: 2, title: 'Saccade to the dot', description: '', task: 'pursuit-training',
      params: 'task-pursuit-monkey.yaml', overrides: {}, success: 'LANDED',
      reward: { success: { n_pulses: 1, pulse_ms: 150, inter_pulse_ms: 200 } },
      criterion: { window: 100, min_trials: 50, promote_when: { success_rate: 0.8 }, demote_when: {} } },
  ],
});

const PROJECT = Object.freeze({
  id: 'p', name: 'kde', title: 'KDE vergence', slug: 'kde', title_error: null,
  path: 'C:/projects/kde', python: 'python', available: true, alhazen_version: '2.13.0',
  capabilities: ['training-mode'], trains: true, ladders: [LADDER], ladders_error: null,
  rigs: [{ name: 'lab', source: 'experiment', path: 'configs/rig-lab.yaml', shadowed: false,
           extends: null }],
  rigs_note: null, configs: ['configs/task.yaml'], scripts: [],
  parameter_sets: [{ label: 'task', task: null, params: 'configs/task.yaml' }],
  default_parameter_set: 'task', parameter_sets_error: null,
});

const HISTORY = Object.freeze({
  ladders: [{
    label: 'Pursuit (monkey)', ladder: 'pursuit', title: 'Pursuit training',
    stages: [
      { id: 'fixate', number: 1, title: 'Fixate', success: 'FIXATION_HELD', criterion: null,
        sessions: [], training_sessions: 0, rehearsal_sessions: 0, trials: 0, finished: 0,
        successes: 0, success_rate: null, subjects: {} },
      { id: 'saccade', number: 2, title: 'Saccade to the dot', success: 'LANDED',
        criterion: LADDER.stages[1].criterion,
        sessions: [{ kind: 'training', subject: 'm01', session: 3, run: 1, date: '20261008',
          created: '2026-10-08T10:00:00', success: 'LANDED', attempts: 60, finished: 50,
          successes: 42, faults: 0, success_rate: 0.84, path: 'x' }],
        training_sessions: 1, rehearsal_sessions: 0, trials: 60, finished: 50, successes: 42,
        success_rate: 0.84,
        subjects: { m01: { sessions: 1, finished: 50, successes: 42, last: '2026-10-08',
          recommendation: { verdict: 'advance', metrics: { success_rate: 0.84 }, trials: 50,
            window: 100, min_trials: 50, promote_when: { success_rate: 0.8 }, demote_when: {} } } } },
    ],
  }],
  error: null,
});

describe('the training panel, pure', () => {
  const T = pure();
  it('says a criterion in words', () => {
    assert.equal(T.criterionText(LADDER.stages[1].criterion),
      'success ≥ 80% over the last 100 trials (judged from 50)');
    assert.equal(T.criterionText({ window: 20, min_trials: 10, promote_when: {},
      demote_when: { completed_rate: 0.5 } }),
      'Judged over the last 20 trials (judged from 10); back if completed ≤ 50%');
    assert.equal(T.criterionText(null), null);
  });
  it('says a delivery in words', () => {
    assert.equal(T.pulses({ n_pulses: 1, pulse_ms: 150 }), '1 × 150 ms');
    assert.equal(T.pulses({ n_pulses: 0 }), 'nothing');
    assert.equal(T.pulses(null), null);
  });
});
