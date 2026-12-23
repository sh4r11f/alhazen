/* The page's regions keep their bounds: what a region says is drawn inside
 * room it already has. These check the parts of that the page's script
 * decides (the same elements in the same cells whatever the session says,
 * the image fitted inside a frame that does not follow it, the picture sized
 * from its own box) and the rules the stylesheet must keep for the rest. The
 * measured rectangles in a real browser are in the pull request that added
 * this file.
 *
 * Run: node --test "tests/js/*.test.mjs"
 */

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, it } from 'node:test';

import { SAVED_STATE, loadLiveMonitor, settle } from './load_live_monitor.mjs';

const ASSETS = new URL('../../src/alhazen/live_monitor/assets/', import.meta.url);
const CSS = readFileSync(new URL('live_monitor.css', ASSETS), 'utf8');
const JS = readFileSync(new URL('live_monitor.js', ASSETS), 'utf8');
const CONTROLS = JSON.parse(readFileSync(
  new URL('../fixtures/live_monitor_controls.json', import.meta.url), 'utf8'));

const ok = (json) => ({ ok: true, status: 200, json: async () => json, text: async () => '', headers: { get: () => null } });
const pending = () => new Promise(() => {});

async function page(state) {
  const live_monitor = loadLiveMonitor({
    staticState: null,
    search: '?token=abc',
    fetch: (url) => {
      if (url.startsWith('/api/state')) return ok({ ...SAVED_STATE, revision: 1, commands: [], ...state });
      if (url.startsWith('/api/streams')) return ok({ gaze_traces: true, camera: true });
      return pending();
    },
  });
  await settle();
  return live_monitor;
}

/* The stylesheet's last section, which states the rules in force here. */
const STABLE = CSS.slice(CSS.indexOf('/* Stable layout'));

/** The declarations of the section's first rule whose selector list is
 *  exactly `selector`: the one for every window, before its narrower ones. */
function rule(selector) {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const found = new RegExp('(?:^|[}\\n])\\s*' + escaped + '\\s*\\{([^}]*)\\}').exec(STABLE);
  assert.ok(found, 'no rule for ' + selector);
  return found[1];
}

const action = (name, slot, reason) => ({
  name: name, slot: slot, label: name, kind: 'action', effect: 'tracking', scope: 'device', unit: '',
  phases: ['setup'], value: null, evidence: 'unknown', disabled_reason: reason || null,
});
const SLOTS = ['eye', 'tracking_mode', 'pupil_fit', 'illuminator', 'pupil_threshold', 'cr_threshold',
  'size', 'search_limits', 'overlay', 'advanced'];
const setupOf = (reason, extra) => ({
  generation: 1, phase: 'setup', stale_fit: null, outcomes: [], results: [],
  slots: SLOTS.map((slot) => ({ slot: slot, label: slot, entries: [action(slot + '_a', slot, reason), action(slot + '_b', slot, reason)] })),
  ...extra,
});
const cameraPanel = (setup) => ({ title: 'Camera', data: { form: 'image', stream: true, controls: [], setup: setup } });
const cameraPage = (setup, status = 'calibrating') => page({ status: status, panels: [cameraPanel(setup)] });
const card = (live_monitor) => live_monitor.byId('grid').children[0];

describe('collapsed panel notes', () => {
  const explanation = 'bins ⅛ of a frame period; a locked panel fills the bin at 16.67 ms';
  const cases = [
    [explanation, [{ label: 'dropped', value: '6 (3.0%)', status: 'critical' }],
      '6 dropped frames'],
    [explanation, [{ label: 'under ½ frame', value: '10', status: 'critical' }],
      '10 intervals under half a frame'],
    [explanation + ' · 42 dropped frames.', [], '42 dropped frames'],
    [explanation + ' · 0 dropped frames.', [{ label: 'dropped', value: '0 (0.0%)' }], ''],
    [explanation + ' · 0 dropped frames. The flip is not waiting for vsync.', [],
      'The flip is not waiting for vsync'],
    [explanation + ' · 2 frames longer than 2.5 periods, off the axis.', [],
      '2 frames longer than 2.5 periods'],
  ];
  for (const [note, stats, warning] of cases) {
    it('shows ' + (warning || 'no warning for zero dropped frames'), async () => {
      const live_monitor = await page({ panels: [
        { title: 'Frame intervals', data: { form: 'histogram', bins: [], note, stats } },
      ] });
      const details = card(live_monitor).querySelector('.panel-note');
      assert.equal(details.querySelector('summary').textContent, warning ? 'Warning: ' + warning : note);
      assert.equal(details.dataset.status, warning ? 'critical' : undefined);
      assert.equal(details.querySelector('.note-full').textContent, note);
    });
  }
});

/** The elements the controls' column is made of, in order, by class. */
const skeleton = (live_monitor) => card(live_monitor).querySelector('.camera-setup-panel')
  .querySelectorAll('*')
  .filter((node) => /camera-(setup-title|setup-stale|slots|slot|slot-reason|action)\b/.test(node.className))
  .map((node) => node.className);

describe('the camera image', () => {
  it('is fitted whole inside a frame of one shape, whatever the source size', async () => {
    const live_monitor = await cameraPage(setupOf());
    const fit = live_monitor.get('cameraFit');
    for (const [width, height] of [[192, 160], [320, 240], [640, 480], [400, 150], [150, 400], [1280, 1024]]) {
      const box = fit(width, height);
      assert.ok(box.width <= 100 + 1e-9 && box.height <= 100 + 1e-9, width + 'x' + height + ' is inside');
      assert.ok(Math.abs(Math.max(box.width, box.height) - 100) < 1e-9, 'and as large as fits');
      /* The frame is 4:3, so percent of its width and of its height are
       * not the same length: the box has the image's shape. */
      assert.ok(Math.abs((box.width * 4) / (box.height * 3) - width / height) < 1e-9, 'at its own shape');
      assert.ok(Math.abs(box.left - (100 - box.width) / 2) < 1e-9 && Math.abs(box.top - (100 - box.height) / 2) < 1e-9, 'centred');
    }
    assert.deepEqual({ ...fit(0, 0) }, { left: 0, top: 0, width: 100, height: 100 });
  });

  it('stands in a frame the image does not size', async () => {
    const live_monitor = await cameraPage(setupOf());
    const frame = card(live_monitor).querySelector('.camera-frame');
    assert.ok(frame.querySelector('canvas'), 'the canvas is inside the frame');
    assert.match(rule('.camera-frame'), /aspect-ratio:\s*4 \/ 3/);
    assert.match(rule('.camera-frame > .camera-box'), /position:\s*absolute/);
    assert.match(rule('.camera-setup'), /grid-template-columns:\s*var\(--camera-w\) minmax\(0, 1fr\)/);
    const width = /--camera-w:\s*clamp\((\d+)px, [^,]+, (\d+)px\)/.exec(CSS);
    assert.ok(Number(width[1]) >= 220 && Number(width[2]) <= 360, 'a compact image, 220 to 360 px on a desktop');
  });

  it('maps a click onto the frame through the fit and the zoom together', async () => {
    const live_monitor = await cameraPage(setupOf());
    const at = live_monitor.get('cameraPointAt');
    const fit = live_monitor.get('cameraFit');
    const transform = live_monitor.get('cameraViewTransform');
    const frame = { width: 400, height: 150 };
    /* A 480 x 360 frame at (40, 30) on the page. */
    const box = fit(frame.width, frame.height);
    const drawn = {
      left: 40 + 480 * box.left / 100, top: 30 + 360 * box.top / 100,
      width: 480 * box.width / 100, height: 360 * box.height / 100,
    };
    for (const zoom of [1, 2, 3]) {
      const view = transform(zoom, [0.5, 0.5]);
      /* What the canvas's bounding rectangle is once scaled and shifted. */
      const rect = {
        left: drawn.left + drawn.width * view.x / 100, top: drawn.top + drawn.height * view.y / 100,
        width: drawn.width * zoom, height: drawn.height * zoom,
      };
      for (const [x, y] of [[0, 0], [200, 75], [399, 149], [123, 45]]) {
        const clientX = rect.left + (x + 0.5) / frame.width * rect.width;
        const clientY = rect.top + (y + 0.5) / frame.height * rect.height;
        assert.deepEqual({ ...at(rect, frame, clientX, clientY) }, { x: x, y: y }, zoom + 'x at ' + x + ',' + y);
      }
    }
    /* The letterbox beside the image is not the image. */
    assert.equal(at(drawn, frame, drawn.left + 10, drawn.top - 5), null);
  });

  it('is expanded only by its own button, which sends nothing', async () => {
    const live_monitor = await cameraPage(setupOf());
    const layout = card(live_monitor).querySelector('.camera-setup');
    assert.equal(layout.dataset.expanded, 'false');
    const expand = card(live_monitor).querySelector('.camera-view-expand');
    expand.onclick();
    assert.equal(layout.dataset.expanded, 'true');
    assert.equal(expand.textContent, 'Compact');
    assert.equal(live_monitor.fetches.filter((call) => call.url.startsWith('/api/tracker')).length, 0);
    expand.onclick();
    assert.equal(layout.dataset.expanded, 'false');
  });
});

describe('the camera controls', () => {
  it('are the same elements in the same order whatever the phase says about them', async () => {
    const open = skeleton(await cameraPage(setupOf(null)));
    const closed = skeleton(await cameraPage(setupOf('Start Calibrate, then Show camera')));
    const stale = skeleton(await cameraPage(setupOf(null, {
      stale_fit: 'The camera was changed after the last calibration: calibrate again before trials. '.repeat(4),
      outcomes: [{ line: 'Pupil threshold + · sent, not verified', status: 'unverified' }],
    })));
    assert.deepEqual(closed, open);
    assert.deepEqual(stale, open);
    assert.equal(open.filter((name) => /camera-slot-reason/.test(name)).length, SLOTS.length);
    assert.equal(open.filter((name) => /camera-setup-stale/.test(name)).length, 1);
  });

  it('say a reason on a line that is kept while there is none', async () => {
    const live_monitor = await cameraPage(setupOf('Not verified on this rig'));
    const reasons = card(live_monitor).querySelectorAll('.camera-slot-reason');
    assert.ok(reasons.every((node) => node.textContent === 'Not verified on this rig'));
    assert.ok(reasons.every((node) => node.title === 'Not verified on this rig'), 'whole when pointed at');
    assert.match(rule('.camera-slot-reason'), /height:\s*20px/);
    assert.match(rule('.camera-slot-reason'), /white-space:\s*nowrap/);
    assert.match(rule('.camera-setup-stale'), /height:\s*32px/);
    assert.match(rule('.camera-setup-stale[data-shown="false"]'), /visibility:\s*hidden/);
  });

  it('keep room under a numeric setting for the notes that come and go', async () => {
    const number = (setting) => ({
      name: setting, slot: 'size', label: setting, kind: 'number', setting: setting, effect: 'tracking',
      scope: 'device', unit: '', phases: ['setup'], min: 0, max: 255, step: 1, value: 4, evidence: 'read back',
    });
    const rooms = async (extra) => {
      const setup = setupOf(null);
      setup.slots[0].entries = ['iris_size_px', 'led_intensity', 'pupil_threshold'].map(number);
      const panel = cameraPanel(setup);
      Object.assign(panel.data, extra);
      const live_monitor = await page({ status: 'paused', panels: [panel] });
      return card(live_monitor).querySelectorAll('.tracker-note-room');
    };
    const empty = await rooms({});
    const full = await rooms({
      illuminator_note: 'Leave the illuminator at 8.', shows_grey: true, threshold_note: 'Grey levels.',
      iris_suggestion: { text: 'Measured pupil suggests 96 px', px: 96, guidance: 'Guidance.', note: 'Note.' },
    });
    const settings = (list) => list.map((node) => node.dataset.setting);
    assert.deepEqual(settings(empty), ['iris_size_px', 'led_intensity', 'pupil_threshold']);
    assert.deepEqual(settings(full), settings(empty));
    assert.ok(empty.every((node) => node.children.length === 0));
    assert.ok(full.every((node) => node.children.length > 0));
    assert.match(rule('.tracker-note-room'), /height:\s*44px;\s*overflow:\s*auto/);
  });

  it('scroll inside their column, and the record inside its room', () => {
    assert.match(rule('.camera-slots'), /overflow:\s*auto/);
    assert.match(rule('.camera-record'), /height:\s*var\(--camera-record-h\)/);
    assert.match(rule('.camera-record'), /overflow:\s*auto/);
    assert.match(rule('.camera-setup-panel'), /height:\s*0;\s*min-height:\s*100%/);
  });

  it('are set in type of 15 px or more, their notes in 13.5 px or more', () => {
    const size = (selector) => Number(/font-size:\s*([\d.]+)px/.exec(rule(selector))[1]);
    assert.ok(size('.camera-setup') >= 15);
    assert.ok(size('.camera-slot') >= 15);
    assert.ok(size('.camera-setup-title') >= 15);
    assert.ok(size('button.control') >= 15);
    assert.ok(size('.sections button, .stream-switch') >= 15);
    assert.ok(size('.camera-reason') >= 13.5);
    assert.ok(size('.camera-evidence') >= 13.5);
    /* The numeric settings' steppers and boxes, and the suggestion's button. */
    assert.ok(size('.camera-entry .tracker-control') >= 15);
    assert.ok(size('.camera-entry .iris-suggestion-apply') >= 15);
    const steppers = STABLE.slice(STABLE.indexOf('.camera-entry .tracker-control button,'));
    assert.match(steppers.slice(0, steppers.indexOf('}')), /font-size:\s*15px/);
  });

  it('mark what is on without changing its width', () => {
    const on = STABLE.slice(STABLE.indexOf('.camera-view-button.active,'));
    const declarations = on.slice(0, on.indexOf('}'));
    assert.match(declarations, /\.camera-choice\.active,/);
    assert.match(declarations, /font-weight:\s*inherit/);
    assert.match(declarations, /box-shadow:\s*inset/);
  });

  it('have every view button in a cell of its own, none cut off', async () => {
    const live_monitor = await cameraPage(setupOf());
    const bar = card(live_monitor).querySelector('.camera-view-bar');
    assert.deepEqual(bar.querySelectorAll('button').map((node) => node.textContent),
      ['Full', 'Left', 'Right', '1×', '2×', '3×', 'Expand']);
    assert.match(rule('.camera-view-bar'), /display:\s*grid;\s*grid-template-columns:\s*repeat\(4, minmax\(0, 1fr\)\)/);
    assert.match(rule('.camera-view-bar'), /height:\s*68px/);
    assert.doesNotMatch(rule('.camera-view-bar'), /overflow:\s*hidden/);
  });
});

describe('the operator buttons', () => {
  const cells = (host) => host.querySelectorAll('.control-grid')
    .map((grid) => grid.children.map((cell) => cell.tagName.toLowerCase() + ':' + (cell.dataset.command || cell.dataset.place)));

  it('keep a cell for a button only one screen offers', async () => {
    const paused = await page({ status: 'paused', controls: CONTROLS.paused });
    const walking = await page({ status: 'calibrating', controls: CONTROLS.eyelink_calibration });
    const [pausedMain, pausedContext] = cells(paused.byId('controls'));
    const [walkingMain, walkingContext] = cells(walking.byId('controls'));
    assert.deepEqual(walkingMain, pausedMain, 'Back moves none of the others');
    assert.deepEqual(pausedContext, ['div:back', 'div:reuse_calibration', 'div:accept_calibration']);
    assert.deepEqual(walkingContext, pausedContext);
    assert.ok(walking.byId('controls').querySelector('.control-context').querySelector('button[data-command="back"]'));
    assert.equal(paused.byId('controls').querySelector('.control-context').querySelector('button'), null);
  });

  it('keep Quit’s cell while it asks, and the room for what the session answered', async () => {
    const live_monitor = await page({ status: 'paused', controls: CONTROLS.paused });
    const host = live_monitor.byId('controls');
    const before = cells(host)[0].length;
    assert.ok(host.querySelector('.control-record'), 'the record’s room is there with nothing in it');
    host.querySelector('button[data-command="quit"]').onclick();
    assert.equal(cells(host)[0].length, before);
    assert.ok(host.querySelector('.control-place').querySelector('.quit-confirm'));
    assert.match(rule('.control-place > .quit-confirm'), /position:\s*absolute/);
    /* In the sidebar, which clips what leaves it, within the column. */
    assert.match(rule('.sidebar .control-place > .quit-confirm'), /left:\s*0;\s*right:\s*0;\s*width:\s*auto/);
    assert.match(rule('.control-record'), /height:\s*var\(--record-h\)/);
    assert.match(rule('.control-record'), /overflow:\s*auto/);
  });
});

describe('the Trial view', () => {
  it('sizes the picture from its own box, not from what stands around it', async () => {
    const live_monitor = await page({ status: 'running', controls: CONTROLS.running });
    const height = live_monitor.get('trialStageMaxHeight');
    live_monitor.byId('trial-stage').clientHeight = 460;
    const before = height();
    assert.equal(before, 460);
    for (const id of ['procedure', 'trial-controls', 'trial-legend', 'trial-response', 'trial-banner']) {
      const element = live_monitor.byId(id);
      element.offsetHeight = 300;
      element.clientHeight = 300;
    }
    assert.equal(height(), before);
  });

  it('watches the picture’s box and the window, and nothing whose text changes', () => {
    const observed = [...JS.matchAll(/\.observe\(([^)]*(?:\([^)]*\))?[^)]*)\)/g)].map((match) => match[1]);
    assert.ok(observed.some((target) => /trial-stage/.test(target)));
    for (const id of ['procedure', 'trial-controls', 'trial-legend', 'trial-response', 'trial-frames',
      'trial-stream', 'trial-readout']) {
      assert.ok(!observed.some((target) => target.includes("'" + id + "'")), id + ' is not observed');
      assert.doesNotMatch(JS, new RegExp("\\['[^\\]]*'" + id + "'[^\\]]*\\]\\.forEach\\(\\(id\\) => \\{\\s*const el = byId\\(id\\);\\s*if \\(el\\) refit"));
    }
  });

  it('keeps one height for the box, the banner, the head and what is under the picture', () => {
    assert.match(rule('.trial-stage-box'), /height:\s*var\(--stage-h\)/);
    assert.match(/--stage-h:\s*([^;]+);/.exec(CSS)[1], /^clamp\(\d+px, calc\(100vh - \d+px\), \d+px\)$/);
    assert.match(rule('.trial-under'), /height:\s*var\(--under-h\)/);
    assert.match(rule('.trial-under'), /overflow:\s*auto/);
    assert.match(STABLE, /\n\.trial-view #trial-banner\[hidden\] \{ visibility: hidden; \}/);
    assert.match(rule('.trial-head'), /flex-wrap:\s*nowrap;\s*height:\s*34px/);
    assert.match(rule('html'), /scrollbar-gutter:\s*stable/);
  });
});

describe('the guide band', () => {
  const ROUTINE = { setting: 'calibration_routine', advance: 'manual', rig_default: 'manual', tracker_paced: true };

  it('is not kept for a session whose tracker has no procedures', async () => {
    const live_monitor = await page({ status: 'running', controls: CONTROLS.running });
    assert.equal(live_monitor.byId('guide-band').dataset.reserved, 'false');
  });

  it('is kept from the first state that has a routine, with or without a procedure', async () => {
    const live_monitor = await page({ status: 'paused', controls: CONTROLS.paused, calibration_routine: ROUTINE, message: 'Paused.' });
    const band = live_monitor.byId('guide-band');
    assert.equal(band.dataset.reserved, 'true');
    assert.equal(band.dataset.idle, 'true');
    assert.equal(live_monitor.byId('guide-idle').textContent, 'Paused.');
    const reserve = live_monitor.get('reserveGuideBand');
    reserve(true, true, { calibration_routine: ROUTINE });
    assert.equal(band.dataset.idle, 'false');
    /* A state with neither, later: the band stays. */
    reserve(false, false, {});
    assert.equal(band.dataset.reserved, 'true');
    assert.equal(band.dataset.idle, 'true');
  });

  it('has one height, and the guide scrolls inside it', () => {
    assert.match(rule('.guide-band[data-reserved="true"]'), /grid-template-rows:\s*var\(--guide-h\) var\(--routine-h\)/);
    const guide = CSS.slice(CSS.indexOf('.guide-band[data-reserved="true"] > .procedure,'));
    assert.match(guide.slice(0, guide.indexOf('}')), /height:\s*var\(--guide-h\);\s*overflow:\s*auto/);
    assert.match(rule('.guide-band[data-reserved="true"] > .routine[hidden]'), /visibility:\s*hidden/);
  });
});
