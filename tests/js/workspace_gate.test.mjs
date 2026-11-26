/* workspace_gate.js: the launch row agrees with what the backend would refuse. */
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import vm from 'node:vm';

const ASSETS = new URL('../../src/alhazen/cli/assets/', import.meta.url);
const context = vm.createContext({});
vm.runInContext(`${readFileSync(new URL('workspace_gate.js', ASSETS), 'utf8')}\nglobalThis.Gate = Gate;`, context);
const G = context.Gate;
const LINE = 'Rig config vpixx does not load: 5 settings are missing or invalid';

test('a rig config that does not load refuses the launch, with the field list as the fix', () => {
  const r = G.refusal({usesRig: true, rigLine: LINE});
  assert.equal(r.reason, `${LINE}.`);
  assert.equal(r.fix, 'r4-env');
});

test('a launch that uses no rig is not held by the rig config', () => {
  assert.equal(G.refusal({usesRig: false, rigLine: LINE}), null);
});

test('a rig config that loads does not refuse', () => {
  assert.equal(G.refusal({usesRig: true, rigLine: ''}), null);
  assert.equal(G.refusal(), null);
});

test('a refusal the estimate reports is the reason, in the backend\'s words', () => {
  const r = G.refusal({usesRig: true, rigLine: '', estimate: {status: 'refused', reason: 'Mouse as gaze needs a window.'}});
  assert.equal(r.reason, 'Mouse as gaze needs a window.');
  assert.equal(r.fix, '');
});

test('an estimate that is only unknown or in error does not refuse', () => {
  assert.equal(G.refusal({usesRig: true, estimate: {status: 'error', reason: 'x'}}), null);
  assert.equal(G.refusal({usesRig: true, estimate: {status: 'ok'}}), null);
});

test('the rig config comes before the estimate', () => {
  assert.equal(G.refusal({usesRig: true, rigLine: LINE, estimate: {status: 'refused', reason: 'x'}}).fix, 'r4-env');
});

test('the chip reads Ready only when the launch would start', () => {
  assert.deepEqual([...G.chip(false)], ['off', 'Ready']);
  assert.deepEqual([...G.chip(true)], ['bad', 'Cannot start']);
});

test('the summary says Will start only when Start run is enabled', () => {
  assert.equal(G.word(false, false), 'Will start');
  assert.equal(G.word(false, true), 'Selected');
  assert.equal(G.word(true, false), 'Running');
});

test('the launch row asks the gate for Start run, Simulate first and the chip', () => {
  const shell = readFileSync(new URL('workspace_shell.js', ASSETS), 'utf8');
  assert.match(shell, /const gate = S4\.gate\(m\); if \(gate\) return gate\.reason;/);
  assert.match(shell, /data-act="r4-simfirst"\$\{S4\.gate\('simulate'\) \? ' disabled/);
  assert.match(shell, /\$\{window\.Gate\.word\(active, !!blk\)\}: /);
  assert.doesNotMatch(shell, /Will start/);
  assert.match(shell, /ready: window\.Gate\.chip\(!!S4\.blocker\(\)\)/);
  assert.match(shell, /data-name="\$\{S4\.gate\(\)\.fix\}">Fix</);
});

test('the session number moves on when the run that held it ends', () => {
  assert.equal(G.nextSession('1', 1), '2');
  assert.equal(G.nextSession(4, '4'), '5');
  assert.equal(G.nextSession('7', 1), '7', 'a number typed meanwhile is kept');
  assert.equal(G.nextSession('1', undefined), '1', 'a run with no session number changes nothing');
  assert.equal(G.nextSession('', 1), '');
});

const SIZE = 'The fullscreen drawing surface is 4112x2658 pixels but the rig config says the monitor is 2056x1329. Every stimulus size is computed from that number, so running would make each one wrong by 2x.';

test('a fullscreen launch on a screen that is not the configured size is refused in the run\'s own sentence, with the rig editor as the fix', () => {
  const r = G.refusal({usesRig: true, rigLine: '', displayLine: SIZE, fullscreen: true});
  assert.equal(r.reason, SIZE);
  assert.equal(r.fix, 'r4-rig');
});

test('a launch that opens no fullscreen window is not held by the screen\'s size', () => {
  assert.equal(G.refusal({usesRig: true, rigLine: '', displayLine: SIZE, fullscreen: false}), null);
  assert.equal(G.refusal({usesRig: false, displayLine: SIZE, fullscreen: true}), null);
});
