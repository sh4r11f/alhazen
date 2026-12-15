/* The live monitor's calibration routine choice: manual or automated, drawn
 * from the session's state.calibration_routine (session/eyetracker.py). It is
 * offered while paused or calibrating, sends the choice as a tracker setting,
 * and only shows the automated routine's parameters (the rig config's).
 *
 * Run: node --test "tests/js/*.test.mjs"
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { SAVED_STATE, loadLiveMonitor, settle } from './load_live_monitor.mjs';

const ROUTINE = {
  setting: 'calibration_routine', advance: 'manual', rig_default: 'manual',
  fixation_ms: 500, settle_ms: 500, tracker_paced: false,
};
const pending = () => new Promise(() => {});

async function livePage(status, routine) {
  const page = loadLiveMonitor({
    staticState: null,
    search: '?token=abc',
    fetch: (url) => {
      if (url.startsWith('/api/state')) {
        return {
          ok: true, status: 200, text: async () => '', headers: new Map(),
          json: async () => ({ ...SAVED_STATE, revision: 1, status, calibration_routine: routine }),
        };
      }
      if (url === '/api/tracker') return { ok: true, status: 202, text: async () => 'accepted' };
      return pending();
    },
  });
  await settle();
  return page;
}

const shown = (element) => !element.hasAttribute('hidden');

describe('the calibration routine choice', () => {
  it('is offered while paused and while calibrating, with the one in force pressed', async () => {
    for (const status of ['paused', 'calibrating']) {
      const page = await livePage(status, ROUTINE);
      assert.ok(shown(page.byId('routine')), status);
      assert.equal(page.byId('routine-manual').getAttribute('aria-pressed'), 'true');
      assert.equal(page.byId('routine-auto').getAttribute('aria-pressed'), 'false');
    }
  });

  it('is not offered while trials run, or by a session that publishes none', async () => {
    assert.ok(!shown((await livePage('running', ROUTINE)).byId('routine')));
    assert.ok(!shown((await livePage('paused', null)).byId('routine')));
  });

  it('shows the fixation time from the rig config, with nothing to edit', async () => {
    const page = await livePage('paused', { ...ROUTINE, fixation_ms: 750 });
    const note = page.byId('routine-note').textContent;
    assert.match(note, /750 ms fixation/);
    assert.match(note, /rig config/);
    assert.equal(page.byId('routine').querySelectorAll('input').length, 0);
  });

  it('sends the automated routine as a tracker setting', async () => {
    const page = await livePage('calibrating', ROUTINE);
    page.byId('routine-auto').onclick();
    await settle();
    const sent = page.fetches.filter((f) => f.url === '/api/tracker');
    assert.equal(sent.length, 1);
    const body = JSON.parse(sent[0].init.body);
    assert.equal(body.setting, 'calibration_routine');
    assert.equal(body.value, 1);
    assert.match(page.byId('notice').textContent, /automated/);
  });

  it('sends nothing when the routine in force is pressed again', async () => {
    const page = await livePage('paused', ROUTINE);
    page.byId('routine-manual').onclick();
    await settle();
    assert.equal(page.fetches.filter((f) => f.url === '/api/tracker').length, 0);
  });

  it('says the tracker paces the automated routine on an EyeLink', async () => {
    const page = await livePage('paused', { ...ROUTINE, tracker_paced: true });
    assert.match(page.byId('routine-note').textContent, /the tracker accepts each target itself/);
  });
});
