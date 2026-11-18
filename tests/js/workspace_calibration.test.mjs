import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, it } from 'node:test';
import vm from 'node:vm';

import { loadWorkspace, plain, response, sessionRigFrom, settle } from './load_workspace.mjs';

const DEFAULTS = {
  appearance: 'standard', dot_size_px: 24, dot_color: '#000000',
  images: [], image_size_dva: 2.5, motion: 'still',
  pulse: { rate_hz: 1, min_scale: 1, max_scale: 1.4 },
};
const PRESETS = {
  presets: {
    'reward-dot': {
      label: 'Reward dot', target: { ...DEFAULTS, dot_size_px: 48, dot_color: '#ffad00' },
    },
    photos: {
      label: 'Photo target', target: { ...DEFAULTS, appearance: 'images', images: ['food_1'],
        motion: 'pulse' },
    },
  },
};
const PROJECT = {
  id: 'p', name: 'demo-folder', title: 'Demo task', slug: 'demo', title_error: null,
  path: 'C:/projects/demo', python: 'python', available: true, alhazen_version: '3.13.0',
  rigs: [{ name: 'lab', source: 'experiment', path: 'configs/rig-lab.yaml', shadowed: false,
           extends: null }],
  rigs_note: null, configs: ['configs/task.yaml'], scripts: [],
  parameter_sets: [{ label: 'task', task: null, params: 'configs/task.yaml' }],
  default_parameter_set: 'task', parameter_sets_error: null,
  calibration_targets: { dir: '/images', images: ['food_1', 'monkey_1'], defaults: DEFAULTS },
};

async function page({
  project = PROJECT, eyetracker = { backend: 'eyelink' }, catalog = PRESETS,
} = {}) {
  const app = loadWorkspace({});
  app.server.state = { projects: [project], runs: [], active: null };
  app.server.details = { launched: { id: 'launched', project: 'p', name: 'Demo task',
    mode: 'test', rig: 'configs/rig-lab.yaml', started: '2026-10-06T10:00:00', finished: null,
    status: 'running', returncode: null, command: [], cwd: '', directory: '', log: '',
    artifacts: [], monitor: null } };
  app.server.configs = { 'configs/task.yaml': { text: 'trials: 4\n', values: { trials: 4 } } };
  const rig = { name: 'lab', source: 'experiment', extends: null, values: {
    monitor: { width_px: 1920, height_px: 1080, refresh_rate_hz: 120, width_cm: 52.1,
               distance_cm: 57 },
    devices: { eyetracker },
    live_monitor: { enabled: false },
  } };
  app.server.rigs = { 'configs/rig-lab.yaml': rig };
  app.server.sessionRig = { ...sessionRigFrom(rig), calibration_presets: catalog };
  app.server.schemas = {};
  await app.run('refresh()');
  await settle();
  return app;
}

function chooseMode(app, mode) {
  app.byId('mode').value = mode;
  app.run('modeChanged()');
}

function choosePreset(app, id) {
  const menu = app.byId('calibration-preset');
  menu.value = id;
  menu.fire('change');
}

async function launchBody(app) {
  app.byId('subject').value = 's01';
  app.byId('initials').value = 'HD';
  app.server.posted.length = 0;
  app.byId('launch-form').fire('submit', { preventDefault() {} });
  await settle();
  await settle();
  const posts = app.server.posted.filter((p) => p.path === '/api/runs');
  assert.equal(posts.length, 1);
  return posts[0].body;
}

describe('the calibration preview', () => {
  const context = vm.createContext({});
  const asset = new URL('../../src/alhazen/cli/assets/workspace_calibration.js', import.meta.url);
  vm.runInContext(readFileSync(asset, 'utf8'), context);
  const C = vm.runInContext('CalibrationChoice', context);

  it('pulses with the formula the rig draws with', () => {
    const pulse = DEFAULTS.pulse;
    assert.equal(C.pulseScale(0, pulse), 1);
    assert.ok(Math.abs(C.pulseScale(0.25, pulse) - 1.2) < 1e-12);
    assert.ok(Math.abs(C.pulseScale(0.5, pulse) - 1.4) < 1e-12);
    assert.ok(Math.abs(C.pulseScale(1, pulse) - 1) < 1e-12);
    assert.equal(C.pulseScale(-1, pulse), 1);
  });

  it('fills partial rig settings from the model defaults', () => {
    const rig = { devices: { eyetracker: { calibration_target: {
      dot_size_px: 30, motion: 'pulse', pulse: { rate_hz: 0.5 },
    } } } };
    assert.deepEqual(plain(C.fromRig(rig, DEFAULTS)), {
      ...DEFAULTS, dot_size_px: 30, motion: 'pulse', pulse: { ...DEFAULTS.pulse, rate_hz: 0.5 },
    });
  });

  it('sizes dots in pixels and pictures with the rig geometry', () => {
    const monitor = { width_px: 1920, width_cm: 52.1, distance_cm: 57 };
    assert.equal(C.stillPx(DEFAULTS, monitor), 24);
    assert.equal(C.stillPx(PRESETS.presets['reward-dot'].target, {}), 48);
    const picture = PRESETS.presets.photos.target;
    assert.ok(Math.abs(C.stillPx(picture, monitor)
      - 2.5 * (1920 / 52.1) * 57 * Math.tan(Math.PI / 180)) < 1e-9);
    assert.equal(C.stillPx(picture, {}), null);
  });
});

describe('the Rig section’s calibration preset', () => {
  it('offers only a preset dropdown and defaults to the rig setting', async () => {
    const app = await page();
    chooseMode(app, 'test');
    assert.equal(app.byId('calibration').hidden, false);
    const menu = app.byId('calibration-preset');
    assert.deepEqual(menu.children.map((o) => o.textContent),
      ['Use rig default', 'Reward dot', 'Photo target']);
    assert.equal(menu.value, '');
    assert.equal('calibration_preset' in await launchBody(app), false);
  });

  it('updates the dot preview and sends only the selected preset name', async () => {
    const app = await page();
    chooseMode(app, 'test');
    choosePreset(app, 'reward-dot');
    const [target] = app.byId('calibration-stage').children;
    assert.equal(target.style.width, '48px');
    assert.match(target.style.backgroundImage, /#ffad00/);
    assert.match(app.byId('calibration-caption').textContent, /48 px across/);
    const body = await launchBody(app);
    assert.equal(body.calibration_preset, 'reward-dot');
    assert.equal('calibration_target' in body, false);
  });

  it('uses the edited target in the run’s rig copy and then restores the named preset', async () => {
    const app = await page();
    chooseMode(app, 'test');
    choosePreset(app, 'reward-dot');
    app.byId('calibration-settings').fire('click');
    const diameter = app.byId('calibration-setting-dot_size_px');
    diameter.value = '60';
    diameter.fire('input');
    const color = app.byId('calibration-setting-dot_color');
    color.value = '#3366ee';
    color.fire('input');
    app.server.reject = (url, init) => url === '/api/calibration-settings'
      ? response({ target: JSON.parse(init.body).target }) : undefined;
    app.byId('use-config').fire('click');
    await settle();
    assert.match(app.byId('calibration-caption').textContent, /60 px across/);
    const body = await launchBody(app);
    assert.equal(body.calibration_preset, undefined);
    assert.equal(body.rig_values.devices.eyetracker.calibration_target.dot_size_px, 60);
    assert.equal(body.rig_values.devices.eyetracker.calibration_target.dot_color, '#3366ee');
    assert.equal(app.byId('calibration-preset').value, 'reward-dot');
    assert.equal(app.run('sessionRig.current.devices.eyetracker.calibration_target'), undefined);
  });

  it('shows a picture preset with its configured motion', async () => {
    const app = await page();
    chooseMode(app, 'run');
    choosePreset(app, 'photos');
    const [target] = app.byId('calibration-stage').children;
    assert.match(target.src, /^\/calibration-picture\?project=p&name=food_1&token=/);
    assert.match(app.byId('calibration-caption').textContent,
      /2\.5° ≈ 92 px on this rig · pulses 1–1\.4× at 1 Hz/);
    assert.equal((await launchBody(app)).calibration_preset, 'photos');
  });

  it('excludes the selection in non-calibrating modes and restores it on return', async () => {
    const app = await page();
    chooseMode(app, 'test');
    choosePreset(app, 'reward-dot');
    chooseMode(app, 'simulate');
    const menu = app.byId('calibration-preset');
    assert.equal(menu.disabled, true);
    assert.equal(app.run('launchDraft().calibration_preset'), undefined);
    chooseMode(app, 'test');
    assert.equal(menu.value, 'reward-dot');
    assert.equal((await launchBody(app)).calibration_preset, 'reward-dot');
  });

  it('excludes the selection when Mouse as gaze replaces the tracker', async () => {
    const app = await page();
    chooseMode(app, 'test');
    choosePreset(app, 'reward-dot');
    app.byId('mouse').checked = true;
    app.byId('mouse').fire('change');
    assert.equal(app.byId('calibration-preset').disabled, true);
    assert.match(app.byId('calibration-help').textContent, /Mouse as gaze replaces/);
    assert.equal('calibration_preset' in await launchBody(app), false);
  });

  it('hides the section for a rig whose tracker draws no target', async () => {
    for (const eyetracker of [null, { backend: 'scripted' }]) {
      const app = await page({ eyetracker });
      chooseMode(app, 'test');
      assert.equal(app.byId('calibration').hidden, true);
    }
  });

  it('offers presets for a mouse_sim rig, whose calibration draws the target', async () => {
    const app = await page({ eyetracker: { backend: 'mouse_sim' } });
    chooseMode(app, 'test');
    assert.equal(app.byId('calibration-preset').disabled, false);
  });

  it('explains how to enable presets for a project on an older Alhazen', async () => {
    const app = await page({ catalog: null });
    chooseMode(app, 'test');
    assert.equal(app.byId('calibration-preset').disabled, true);
    assert.match(app.byId('calibration-help').textContent, /update the project’s Alhazen/);
  });

  it('displays a config error and allows the rig default', async () => {
    const app = await page({ catalog: { error: 'Invalid configs/calibration.yaml' } });
    chooseMode(app, 'test');
    assert.equal(app.byId('calibration-preset').disabled, true);
    assert.match(app.byId('calibration-help').textContent, /calibration\.yaml/);
    assert.equal('calibration_preset' in await launchBody(app), false);
  });
});
