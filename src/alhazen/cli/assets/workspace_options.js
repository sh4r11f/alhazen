/* The option lists and field rules idea 1b offers, each copied from alhazen
 * itself (paths under src/alhazen/ at the commit this branch started from)
 * or read from a fixture. `src` names the line. Nothing here is invented;
 * the README lists the few lists marked ASSUMED.
 * Needs fixtures.js and kit.js before it. */
(function () {
  'use strict';
  const fx = window.FX, K = window.K, proj = K.proj;
  const O = (window.O5 = {});
  const M = 'config/models.py:';
  const has = (vals, path) => path.split('.').reduce((x, k) => (x == null ? undefined : x[k]), vals);

  /* ---- Lists ---- */
  O.sexes = {src: M + '1754, labels here', options: [['female', 'Female'], ['male', 'Male'], ['other', 'Other'], ['prefer_not_to_say', 'Prefer not to say']]};
  O.rules = {
    initials: {src: M + '1730', pattern: '^[A-Za-z]{1,5}$', rule: 'Initials must be 1 to 5 letters, such as HD.'},
    age: {src: M + '1759', min: 0, max: 120, step: 0.1, rule: 'Age must be a number of years from 0 to 120, with at most one decimal.'},
    subject: {src: M + '1834', pattern: '^[A-Za-z0-9]+$', rule: 'The subject ID must be letters and digits only (it becomes part of a file name).'},
    session: {src: M + '1837', min: 1, rule: 'Session must be 1 or more.'},
  };
  O.protocols = {src: 'platform_client/upload_servers.py:45, labels cli/assets/workspace_servers.js:23', options: [
    ['sftp', 'SFTP', 'Any computer; logs in with the saved password or key.'],
    ['rsync', 'rsync over SSH', 'Faster for large first uploads; rides an SSH connection you open in a terminal.'],
    ['local', 'A folder here', 'A mounted share or a backup disk on this machine.']]};
  O.movieScale = {src: 'cli/assets/workspace.html:641', options: [['0.25', '¼ resolution'], ['0.5', '½ resolution'], ['1', 'Full resolution']]};
  O.events = {src: 'fixture session_rig.json (events)', options: []};
  O.images = {src: 'the experiment (calibration_targets.images)', options: []};
  O.folders = {src: 'fixtures data_roots.json, experiments.json', options: []};
  /* The open experiment's own lists: the same arrays, filled again when another experiment is opened. */
  const ownLists = () => {
    const fill = (o, items) => { o.options.length = 0; o.options.push(...items); };
    fill(O.events, (fx.session_rig.events || []).map((e) => [e, e]));
    fill(O.images, ((proj.calibration_targets || {}).images || []).map((n) => [n, n.replace('_', ' ')]));
    fill(O.folders, [['data', 'data', 'Inside the experiment folder'], ...(fx.data_roots.roots || []).concat(fx.data_roots.missing || []).map((r) => [r.path, r.path, `${r.name} · ${r.kind}`])]);
  };
  ownLists(); K.onOpen.push(ownLists);

  /* ---- What the backend's schema says wins ----
   * A field's default, its range and the values of its list come from the model's JSON schema
   * (GET /api/machine-rig/schema, GET /api/schema); this file gives a value its label and its one
   * line. A value the schema has and this file does not is listed under its own name; one this
   * file has and the schema does not is not offered. A range the models check in a validator is
   * not in their JSON schema: those stay here, each with the line of the model it repeats. */
  const deref = (n, root) => { for (let i = 0; n && i < 8; i++) { if (n.$ref) { const d = (root.$defs || {})[n.$ref.split('/').pop()]; n = Object.assign({}, d, n, {$ref: undefined}); } else if (n.anyOf || n.oneOf) { const alt = (n.anyOf || n.oneOf).filter((x) => x.type !== 'null'); if (alt.length !== 1) break; n = Object.assign({}, n, {anyOf: undefined, oneOf: undefined}, alt[0], n.default !== undefined ? {default: n.default} : {}); } else if (n.allOf && n.allOf.length === 1) n = Object.assign({}, n, {allOf: undefined}, n.allOf[0]); else break; } return n; };
  O.node = (root, path) => { let n = deref(root, root); for (const k of path.split('.')) { n = n && n.properties ? deref(n.properties[k], root) : null; if (!n) return null; } return n; };
  O.bySchema = (sections, root) => { if (!root || !root.properties || !Object.keys(root.properties).length) return sections;
    for (const sec of sections) for (const fld of sec.fields) { const n = fld.path && O.node(root, fld.path); if (!n) continue;
      if (n.default !== undefined && n.default !== null && typeof n.default !== 'object' && fld.def !== undefined) fld.def = n.default;
      if (typeof n.minimum === 'number') fld.min = n.minimum; if (typeof n.maximum === 'number') fld.max = n.maximum;
      if (typeof n.exclusiveMinimum === 'number') fld.xmin = n.exclusiveMinimum; if (typeof n.exclusiveMaximum === 'number') fld.xmax = n.exclusiveMaximum;
      if (typeof n.maxLength === 'number') fld.maxlength = n.maxLength; if (n.pattern && fld.pattern) fld.pattern = n.pattern;
      const vals = n.enum || (n.const !== undefined ? [n.const] : null);
      if (vals && Array.isArray(fld.options)) { const known = new Map(fld.options.map((o) => [String(o[0]), o])), keepNone = fld.options.filter((o) => o[0] === '' || o[0] === null); fld.options = keepNone.concat(vals.filter((v) => v !== null).map((v) => known.get(String(v)) || [v, String(v).replace(/_/g, ' ')])); }
      fld.src = 'schema'; }
    return sections; };

  /* ---- Rig config: every key of RigConfig, in sections ---- */
  const et = 'devices.eyetracker.', rw = 'devices.reward.', sy = 'devices.sync.', rc = 'devices.recording.', sp = 'devices.spikes.';
  const trackerPath = 'devices.eyetracker', removedTrackerFields = new WeakMap();
  const calibrationTypes = (backend) => fx.rig_schema?.['x-eyetracker-calibration-types']?.[backend];
  const changeTracker = (values, form, previous) => {
    const tracker = has(values, trackerPath);
    if (!tracker?.backend || tracker.backend === previous) return;
    const ignored = fx.rig_schema?.['x-backend-ignores']?.[trackerPath]?.[tracker.backend] || [];
    const remove = new Set(ignored), types = calibrationTypes(tracker.backend);
    if (tracker.backend === 'eyelink') {
      if (tracker.monocular !== true) remove.add('eye');
      const host = O.node(fx.rig_schema, et + 'host_ip')?.default;
      if (!Object.hasOwn(tracker, 'host_ip') && host != null) tracker.host_ip = host;
    }
    if (types && !types.includes(tracker.calibration_type)) remove.add('calibration_type');
    const removed = [...remove].filter((name) => Object.hasOwn(tracker, name));
    for (const name of removed) delete tracker[name];
    removedTrackerFields.set(tracker, removed);
  };
  const trackerChangeNote = (values) => {
    const removed = removedTrackerFields.get(has(values, trackerPath));
    return removed?.length ? `Removed for this eye tracker: ${removed.join(', ')}.` : '';
  };
  const backend = (p) => (v) => has(v, p + 'backend');
  const etIs = (...b) => (v) => b.includes(has(v, et + 'backend'));
  const eyeLinkMonocular = (v) => etIs('eyelink')(v) && has(v, et + 'monocular') === true;
  const syncEyeLinkEye = (v) => {
    const tracker = has(v, trackerPath);
    if (tracker?.backend !== 'eyelink') return;
    if (eyeLinkMonocular(v)) tracker.eye ??= O.node(fx.rig_schema, et + 'eye')?.default ?? 'left';
    else delete tracker.eye;
  };
  const f = (path, label, type, src, more = {}) => Object.assign({path, label, type, key: path, src: M + src}, more);
  /* What a calibration target looks like: shared by the rig's eye tracker and the calibration presets. */
  /* A motion's own options (pulse, ring_shrink, ring_knock) are refused by the config beside another motion. When Motion is changed
   * in the fields, the options of the motions not chosen are taken out of what will be saved and kept with the draft: the field says so,
   * and choosing their motion again before saving puts them back. Text typed in the editor is not touched: it is checked as written.
   * This is the rig's editor (rig: true); a calibration preset's draft holds every motion's defaults and its save sends the chosen one's. */
  const MOTION_BLOCKS = ['pulse', 'ring_shrink', 'ring_knock'], MOTION_NAMES = {still: 'Still', pulse: 'Pulsating', ring_shrink: 'Shrinking ring', ring_knock: 'Ring with a knock'};
  const targetAt = (values, p) => (p ? has(values, p.slice(0, -1)) : values);
  /* Kept by the dialog's form, not by the target: text typed in the editor replaces the form's values, target and all. */
  const changeMotion = (p) => (values, form) => {
    const t = targetAt(values, p); if (!t || typeof t !== 'object' || !form) return;
    const kept = form.aside || {};
    for (const k of MOTION_BLOCKS) {
      if (k !== t.motion && Object.hasOwn(t, k)) { if (t[k] != null) kept[k] = t[k]; delete t[k]; }
      else if (k === t.motion && !Object.hasOwn(t, k) && kept[k]) { t[k] = kept[k]; delete kept[k]; }
    }
    form.aside = kept;
  };
  const motionNote = (p) => (values, form) => {
    const t = targetAt(values, p), all = (form && form.aside) || {};
    /* Not those the text has since written itself, or whose motion the text chose. */
    const kept = t && typeof t === 'object' ? Object.keys(all).filter((k) => k !== t.motion && !Object.hasOwn(t, k)) : [];
    if (!kept.length) return '';
    const what = kept.map((k) => `${MOTION_NAMES[k]} (${k}: ${Object.keys(all[k]).join(', ')})`).join(' and ');
    return `Not saved with Motion set to ${MOTION_NAMES[t.motion] || 'Still'}: the custom options of ${what}. Choose that motion again before saving to keep them.`;
  };
  O.targetFields = (p, whenBase, rig) => { const w = (fn) => (v) => (!whenBase || whenBase(v)) && (!fn || fn(v)); const g = (k) => (v) => has(v, p + k);
    return [
      f(p + 'appearance', 'Target', 'enum', 547, {def: 'standard', when: w(), options: [['standard', 'Dot', 'A disc with a hole, of the size and colour below.'], ['images', 'Pictures, in order', 'The chosen pictures, one per target shown, in the order listed.'], ['random_images', 'Random pictures', 'A random picture per target, from the chosen ones or from all of alhazen’s.']]}),
      f(p + 'motion', 'Motion', 'enum', 552, {def: 'still', seg: true, when: w(), ...(rig ? {onChange: changeMotion(p), status: motionNote(p)} : {}), options: [['still', 'Still'], ['pulse', 'Pulsating'], ['ring_shrink', 'Shrinking ring'], ['ring_knock', 'Ring with a knock']]}),
      f(p + 'dot_size_px', 'Dot size', 'number', 548, {def: 24, xmin: 0, unit: 'px', when: w((v) => g('appearance')(v) === 'standard'), chips: [[24, 'Standard 24 px'], [36, 'Large 36 px']], chipSrc: 'config/calibration.yaml'}),
      f(p + 'dot_color', 'Dot colour', 'color', 549, {def: '#000000', pattern: '^#[0-9a-fA-F]{6}$', rule: 'The colour is a hex colour of six digits, such as #ffb000.', when: w((v) => g('appearance')(v) === 'standard'), chips: [['#000000', 'Black'], ['#ffb000', 'Amber']], chipSrc: 'config/calibration.yaml'}),
      f(p + 'images', 'Pictures', 'multi', 550, {def: [], options: O.images.options, optSrc: O.images.src, none: 'All of alhazen’s pictures', when: w((v) => g('appearance')(v) !== 'standard'), check: (x, v) => (g('appearance')(v) === 'images' && !(x || []).length ? 'Choose at least one picture to show in order.' : '')}),
      f(p + 'image_size_dva', 'Picture size', 'number', 551, {def: 2.5, min: 0.1, max: 10, unit: '°', src: M + '551, range 476', when: w((v) => g('appearance')(v) !== 'standard')}),
      f(p + 'pulse.rate_hz', 'Pulse rate', 'number', 492, {def: 1, min: 0.1, max: 2, unit: 'Hz', src: M + '492, range 471', when: w((v) => g('motion')(v) === 'pulse')}),
      f(p + 'pulse.min_scale', 'Smallest size', 'number', 493, {def: 1, min: 0.5, max: 2, unit: '×', src: M + '493, range 472', when: w((v) => g('motion')(v) === 'pulse')}),
      f(p + 'pulse.max_scale', 'Largest size', 'number', 494, {def: 1.4, min: 0.5, max: 2, unit: '×', src: M + '494, range 472', when: w((v) => g('motion')(v) === 'pulse'), check: (x, v) => (g('motion')(v) === 'pulse' && x != null && x - (g('pulse.min_scale')(v) ?? 1) < 0.05 ? 'The largest size must exceed the smallest by at least 0.05.' : '')}),
      f(p + 'ring_shrink.start_scale', 'Ring starts at', 'number', 889, {def: 2.5, min: 1, max: 6, unit: '×', src: M + '889, range 846', when: w((v) => g('motion')(v) === 'ring_shrink')}),
      f(p + 'ring_shrink.end_scale', 'Ring ends at', 'number', 890, {def: 1, min: 1, max: 6, unit: '×', src: M + '890, range 846', when: w((v) => g('motion')(v) === 'ring_shrink'), check: (x, v) => (g('motion')(v) === 'ring_shrink' && x != null && (g('ring_shrink.start_scale')(v) ?? 2.5) - x < 0.1 ? 'The ring must start at least 0.1× larger than it ends.' : '')}),
      f(p + 'ring_shrink.rate_hz', 'Ring rate', 'number', 891, {def: 3, min: 0.1, max: 5, unit: 'Hz', src: M + '891, range 845', when: w((v) => g('motion')(v) === 'ring_shrink')}),
      f(p + 'ring_shrink.line_width_dva', 'Ring line', 'number', 892, {def: 0.1, min: 0.02, max: 1, unit: '°', src: M + '892, range 848', when: w((v) => g('motion')(v) === 'ring_shrink')}),
      f(p + 'ring_knock.max_scale', 'Ring goes out to', 'number', 920, {def: 2, min: 1.1, max: 6, unit: '×', src: M + '920, range 846', when: w((v) => g('motion')(v) === 'ring_knock')}),
      f(p + 'ring_knock.rate_hz', 'Ring rate', 'number', 921, {def: 1, min: 0.1, max: 5, unit: 'Hz', src: M + '921, range 845', when: w((v) => g('motion')(v) === 'ring_knock')}),
      f(p + 'ring_knock.line_width_dva', 'Ring line', 'number', 922, {def: 0.1, min: 0.02, max: 1, unit: '°', src: M + '922, range 848', when: w((v) => g('motion')(v) === 'ring_knock')}),
      f(p + 'ring_knock.knock', 'Knock sound', 'bool', 923, {def: true, when: w((v) => g('motion')(v) === 'ring_knock')}),
      f(p + 'ring_knock.knock_volume', 'Knock volume', 'number', 924, {def: 0.5, min: 0, max: 1, when: w((v) => g('motion')(v) === 'ring_knock' && g('ring_knock.knock')(v) !== false)}),
    ]; };
  const POLICY = [['log', 'Log', 'The per-trial drop line goes to the debug log only.'], ['warn', 'Warn', 'One warning line per trial that dropped frames.'], ['mark_trial', 'Mark the trial', 'Also counts the drops on the trial record, so an analysis can exclude or weight.'], ['recycle_trial', 'Recycle the trial', 'Also ends the trial as DROPPED_FRAMES when too large a fraction dropped; the condition is served again.'], ['abort_run', 'Abort the run', 'Also stops the run once too many frames drop in one trial.']];
  const CAL = [['H3', 'H3', 'EyeLink only'], ['HV3', 'HV3', 'EyeLink only'], ['HV5', 'HV5', '5 targets'], ['HV9', 'HV9', '9 targets'], ['HV13', 'HV13', '13 targets']];
  const policy = (...p) => (v) => p.includes(has(v, 'display.frame_qa.policy') ?? 'warn');
  O.rig = () => O.bySchema(rigSections(), fx.rig_schema);
  const rigSections = () => [
    {title: 'Display', fields: [
      f('monitor.width_px', 'Width', 'int', 123, {xmin: 0, unit: 'px', required: true}),
      f('monitor.height_px', 'Height', 'int', 124, {xmin: 0, unit: 'px', required: true}),
      f('monitor.width_cm', 'Width of the picture', 'number', 125, {xmin: 0, unit: 'cm', required: true}),
      f('monitor.distance_cm', 'Viewing distance', 'number', 126, {xmin: 0, unit: 'cm', required: true}),
      f('monitor.refresh_rate_hz', 'Refresh rate', 'number', 127, {xmin: 0, unit: 'Hz', required: true}),
      f('monitor.screen_index', 'Screen', 'int', 128, {def: 0, min: 0, hint: 'Which screen of the computer, counted from 0.'}),
      f('monitor.fullscreen', 'Full screen', 'bool', 129, {def: true}),
      f('monitor.name', 'PsychoPy monitor profile', 'text', 138, {def: 'alhazen', mono: true, pattern: '^[^\\s/\\\\][^/\\\\]*$', rule: 'The monitor name is a plain name, not a path, with no space at either end.'}),
      f('display.backend', 'Drawn by', 'enum', 267, {def: 'psychopy', seg: true, options: [['psychopy', 'PsychoPy'], ['simulated', 'Simulated']]}),
      f('display.warmup_flips', 'Warm-up flips', 'int', 277, {def: 30, unit: 'flips'}),
      f('display.refresh_tolerance_hz', 'Refresh tolerance', 'number', 278, {def: 5, unit: 'Hz'}),
      f('display.feedback_beeps', 'Feedback beeps', 'bool', 282, {def: true}),
      f('display.frame_qa.policy', 'Dropped frames', 'enum', 202, {def: 'warn', options: POLICY, wide: true, hint: 'Every policy records every frame interval; they differ in how the session reacts.'}),
      f('display.frame_qa.tolerance', 'Late by more than', 'number', 203, {def: 0.5, xmin: 0, xmax: 1, unit: 'frames', rule: 'The tolerance is a fraction of one frame period, more than 0 and less than 1.', src: M + '203, rule 216'}),
      f('display.frame_qa.max_dropped_fraction', 'Recycle above', 'number', 210, {def: 0.1, xmin: 0, xmax: 1, unit: 'of frames', when: policy('recycle_trial'), rule: 'A fraction of the trial’s frames, more than 0 and less than 1.', src: M + '210, rule 221'}),
      f('display.frame_qa.max_consecutive_recycles', 'Abort after recycling', 'int', 211, {def: 5, min: 1, unit: 'in a row', when: policy('recycle_trial'), src: M + '211, rule 224'}),
      f('display.frame_qa.max_dropped_per_trial', 'Abort above', 'int', 206, {def: 3, min: 0, unit: 'frames', when: policy('abort_run'), src: M + '206, rule 218'}),
      f('display.photodiode', 'Photodiode patch', 'present', 272, {def: null, choices: ['No patch', 'Draw a patch'], make: {corner: 'br', size_px: 60, events: []}}),
      f('display.photodiode.corner', 'Patch corner', 'enum', 255, {def: 'br', when: (v) => !!has(v, 'display.photodiode'), options: [['tl', 'Top left'], ['tr', 'Top right'], ['bl', 'Bottom left'], ['br', 'Bottom right']]}),
      f('display.photodiode.size_px', 'Patch size', 'int', 256, {def: 60, xmin: 0, unit: 'px', when: (v) => !!has(v, 'display.photodiode'), src: M + '256, rule 262'}),
      f('display.photodiode.events', 'Events that flash it', 'multi', 257, {def: [], options: O.events.options, optSrc: O.events.src, none: 'No event', when: (v) => !!has(v, 'display.photodiode')}),
    ]},
    {title: 'Eye tracker', fields: [
      f(et + 'backend', 'Eye tracker', 'enum', 670, {def: null, nullable: true, none: 'None', noneDesc: 'No eye tracker in this rig config.', wide: true, device: trackerPath, onChange: changeTracker, status: trackerChangeNote, options: [['eyelink', 'EyeLink', 'An SR Research EyeLink over the tracker subnet, with its Host PC.'], ['viewpixx', 'TRACKPixx3 (viewpixx)', 'A VPixx TRACKPixx3 inside the display chassis.'], ['mouse_sim', 'Mouse as gaze', 'Fakes gaze with the mouse cursor on a machine with no tracker.'], ['scripted', 'Scripted', 'A replay double for tests; a session refuses it.']]}),
      f(et + 'species', 'TRACKPixx3 species', 'enum', 754, {def: null, nullable: true, none: 'Not set', noneDesc: 'Keeps the setting on the device.', when: etIs('viewpixx'), options: [['human', 'Human', 'Human optimization.'], ['nhp', 'Non-human primate', 'nhp optimization.']]}),
      f(et + 'host_ip', 'Host PC address', 'text', 671, {def: '100.1.1.1', mono: true, when: etIs('eyelink')}),
      f(et + 'edf_host_filename', 'EDF file on the Host PC', 'text', 728, {def: 'alhazen.EDF', mono: true, when: etIs('eyelink'), pattern: '^[A-Za-z0-9_]{1,8}\\.[A-Za-z0-9]{1,3}$', rule: 'The EDF name must be in 8.3 form for the Host PC, such as alhazen.EDF.', src: M + '728, rule 956'}),
      f(et + 'eye', 'Eye', 'enum', 734, {def: 'left', seg: true, when: (v) => etIs('viewpixx')(v) || eyeLinkMonocular(v), onChange: syncEyeLinkEye, hint: 'TRACKPixx3: the subject’s eye once “Left of the camera image” is set; while it is not tested, the side of the camera image.', src: M + '1135, TRACKPixx3 meaning 1145', options: [['left', 'Left'], ['right', 'Right'], ['average', 'Average']]}),
      f(et + 'camera_left_is', 'Left of the camera image', 'enum', 1145, {def: null, nullable: true, none: 'Not tested', noneDesc: 'Left and Right then name the sides of the camera image, and each session says so.', when: etIs('viewpixx'), hint: 'The cover test: <span class="mono">uv run python scripts/trackpixx_eye_order.py --guided</span> prints the value to choose.', options: [['subject_right', 'The subject’s right eye', 'The camera faces the subject: typical for tabletop and MEG setups.'], ['subject_left', 'The subject’s left eye', 'The camera sees a mirror image.']]}),
      f(et + 'monocular', 'Track one eye only', 'bool', 752, {def: false, when: etIs('eyelink', 'viewpixx'), onChange: syncEyeLinkEye, check: (x, v) => (x && has(v, et + 'eye') === 'average' ? 'One eye only needs Eye set to Left or Right, not Average.' : ''), src: M + '752, rule 935'}),
      f(et + 'calibration_type', 'Calibration grid', 'enum', 672, {def: 'HV5', when: backend(et), options: CAL, src: M + '672, lists 379 and 383', check: (x, v) => { const types = calibrationTypes(has(v, et + 'backend')); return types && !types.includes(x) ? `This eye tracker offers ${types.join(', ')}.` : ''; }}),
      f(et + 'calibration_area', 'Grid covers', 'number', 673, {def: 0.6, xmin: 0, max: 1, unit: 'of screen', when: backend(et), rule: 'The calibration area is a fraction of the screen, more than 0 and at most 1.', src: M + '673, rule 816'}),
      f(et + 'calibration_advance', 'Targets advance', 'enum', 683, {def: 'manual', seg: true, when: backend(et), options: [['manual', 'By hand'], ['auto', 'Automatically']]}),
      f(et + 'validate_after_calibration', 'Validate after calibration', 'bool', 713, {def: true, when: backend(et)}),
      f(et + 'calibration_auto_fixation_ms', 'Fixation needed to advance', 'number', 694, {def: 500, min: 100, max: 5000, unit: 'ms', when: (v) => has(v, et + 'backend') && has(v, et + 'calibration_advance') === 'auto'}),
      f(et + 'calibration_auto_settle_ms', 'Settle time before advancing', 'number', 695, {def: 500, min: 0, max: 2000, unit: 'ms', when: (v) => has(v, et + 'backend') && has(v, et + 'calibration_advance') === 'auto'}),
      f(et + 'calibration_fixation_check', 'Check fixation on each target', 'bool', 706, {def: true, when: etIs('viewpixx')}),
      f(et + 'calibration_fixation_tolerance_deg', 'Fixation tolerance', 'number', 707, {def: 1, xmin: 0, max: 10, unit: '°', when: etIs('viewpixx')}),
      f(et + 'accuracy_max_deg', 'Accuracy limit, mean', 'number', 721, {def: 1, xmin: 0, unit: '°', when: backend(et), src: M + '721, rule 818'}),
      f(et + 'accuracy_worst_max_deg', 'Accuracy limit, worst target', 'number', 722, {def: null, nullable: true, none: 'No limit', xmin: 0, unit: '°', when: backend(et)}),
      f(et + 'drift_max_deg', 'Drift limit', 'number', 727, {def: 3, xmin: 0, unit: '°', when: backend(et), src: M + '727, rule 820'}),
      f(et + 'led_intensity', 'Illuminator', 'int', 758, {def: null, nullable: true, none: 'Device setting', min: 1, max: 8, unit: 'of 8', when: etIs('viewpixx'), rule: 'The illuminator is a whole number from 1 to 8 (the TRACKPixx3 range).', src: M + '758, range 367'}),
      f(et + 'camera_image', 'Send the camera image', 'bool', 762, {def: true, when: etIs('viewpixx')}),
      f(et + 'iris_size_px', 'Iris size', 'int', 769, {def: null, nullable: true, none: 'Device setting', min: 1, max: 512, unit: 'px', when: etIs('viewpixx'), hint: 'The diameter of the iris the tracker looks for, in camera px. Fit the circle to the outer edge of the iris, not the pupil. The live monitor’s Camera panel suggests a value from the lens and distance the device reports.', src: M + '769, range 363'}),
      f(et + 'calibration_max_fit_error_deg', 'Fit error limit, worst target', 'number', 1209, {def: null, nullable: true, none: 'No limit', xmin: 0, unit: '°', when: etIs('viewpixx'), hint: 'A calibration fails when an eye the session reads has a target fitted worse than this. VPixx’s guideline for the fitted error: under 1° good, under 0.5° great, under 0.2° excellent.'}),
      f(et + 'calibration_requires_reflection', 'Refuse a target without a corneal reflection', 'bool', 1214, {def: false, when: etIs('viewpixx'), hint: 'Off by default: what the tracker reports for a lost reflection is not yet verified on hardware (scripts/trackpixx_reflection_check.py).'}),
      f(et + 'clear_search_limits', 'Clear the search limits at each calibration', 'bool', 1219, {def: false, when: etIs('viewpixx'), hint: 'Off: search limits set on the camera are kept, logged and recorded.'}),
      f(et + 'pupil_threshold', 'Pupil threshold', 'int', 775, {def: null, nullable: true, none: 'Device setting', min: 0, max: 255, unit: 'grey', when: etIs('viewpixx'), src: M + '775, range 374'}),
      f(et + 'max_sample_gap_ms', 'Longest gap between samples', 'number', 784, {def: null, nullable: true, none: 'Backend default', unit: 'ms', max: 1000, when: etIs('eyelink', 'viewpixx'), hint: 'Left empty: 50 ms for EyeLink, 100 ms for TRACKPixx3.', src: M + '784, defaults 432, limits 442 and 447', check: (x, v) => { const floor = {eyelink: 20, viewpixx: 50}[has(v, et + 'backend')]; return x != null && floor && x < floor ? `Must be ${floor} ms or more for this eye tracker.` : ''; }}),
      f(et + 'max_consecutive_dropouts', 'Trials lost in a row before stopping', 'int', 789, {def: 3, min: 1, unit: 'trials', when: etIs('eyelink', 'viewpixx'), src: M + '789, default 452, rule 897'}),
      ...O.targetFields(et + 'calibration_target.', etIs('eyelink', 'viewpixx', 'mouse_sim'), true),
    ]},
    {title: 'Reward', fields: [
      f(rw + 'backend', 'Reward device', 'enum', 1113, {def: null, nullable: true, none: 'None', noneDesc: 'No dispenser; deliveries are logged, not pumped.', wide: true, device: 'devices.reward', options: [['nidaq', 'NI-DAQ', 'An analog-output channel of an NI-DAQ device.'], ['datapixx', 'DATAPixx3', 'A digital or analog output of the DATAPixx3.'], ['simulated', 'Simulated', 'No hardware; deliveries are recorded.']],
        onChange: (v) => { const r = has(v, 'devices.reward'); if (!r || !r.backend) return; if (r.backend === 'datapixx') { r.device = 'DATAPIXX3'; if (!/^(dout\d{1,2}|dac[0-3])$/.test(r.channel || '')) r.channel = 'dout0'; } else { if (r.device === 'DATAPIXX3' || !r.device) r.device = 'Dev1'; if (/^(dout|dac)/.test(r.channel || '') || !r.channel) r.channel = 'ao0'; } }}),
      f(rw + 'device', 'Device', 'text', 1114, {def: 'Dev1', mono: true, when: backend(rw), check: (x, v) => (has(v, rw + 'backend') === 'datapixx' && x !== 'DATAPIXX3' ? 'With the DATAPixx3 the device must be DATAPIXX3.' : has(v, rw + 'backend') === 'nidaq' && String(x || '').toUpperCase() === 'DATAPIXX3' ? 'NI-DAQ cannot open DATAPIXX3; name the NI-DAQ device, such as Dev1.' : ''), src: M + '1114, rules 1137 and 1165'}),
      f(rw + 'channel', 'Channel', 'text', 1115, {def: 'ao0', mono: true, when: backend(rw), hint: 'NI-DAQ: an analog output such as ao0. DATAPixx3: dout0 to dout23, or dac0 to dac3.', check: (x, v) => (has(v, rw + 'backend') === 'datapixx' && !/^(dout([0-9]|1[0-9]|2[0-3])|dac[0-3])$/.test(x || '') ? 'A DATAPixx3 channel is dout0 to dout23, or dac0 to dac3.' : ''), src: M + '1115, patterns 1013 to 1020'}),
      f(rw + 'voltage', 'Voltage', 'number', 1116, {def: 5, unit: 'V', when: backend(rw)}),
      f(rw + 'polarity', 'Gate polarity', 'enum', 1117, {def: null, nullable: true, none: 'Not set', when: (v) => has(v, rw + 'backend') === 'datapixx', options: [['active_high', 'Active high'], ['active_low', 'Active low']]}),
      f(rw + 'pump', 'Syringe pump', 'present', 1118, {def: null, choices: ['No pump', 'Pump fitted'], make: {model: '', syringe_diameter_mm: null, rate_ul_per_min: null}, when: (v) => has(v, rw + 'backend') === 'datapixx'}),
      f(rw + 'pump.model', 'Pump model', 'text', 1067, {required: true, when: (v) => has(v, rw + 'backend') === 'datapixx' && !!has(v, rw + 'pump'), free: true}),
      f(rw + 'pump.syringe_diameter_mm', 'Syringe diameter', 'number', 1068, {xmin: 0, unit: 'mm', required: true, when: (v) => has(v, rw + 'backend') === 'datapixx' && !!has(v, rw + 'pump'), src: M + '1068, rule 1078'}),
      f(rw + 'pump.rate_ul_per_min', 'Pump rate', 'number', 1069, {xmin: 0, unit: 'µL/min', required: true, when: (v) => has(v, rw + 'backend') === 'datapixx' && !!has(v, rw + 'pump'), src: M + '1069, rule 1078'}),
      f(rw + 'dout_buffer_address', 'Digital buffer address', 'int', 1119, {def: 8000000, min: 0, step: 2, when: (v) => has(v, rw + 'backend') === 'datapixx', rule: 'An even byte address, 0 or more.', check: (x) => (x != null && x % 2 ? 'An even byte address, 0 or more.' : ''), src: M + '1119, rule 1236'}),
      f(rw + 'dac_buffer_address', 'Analog buffer address', 'int', 1120, {def: 10000000, min: 0, step: 2, when: (v) => has(v, rw + 'backend') === 'datapixx', rule: 'An even byte address, 0 or more.', check: (x) => (x != null && x % 2 ? 'An even byte address, 0 or more.' : ''), src: M + '1120, rule 1236'}),
    ]},
    {title: 'Sync', fields: [
      f(sy + 'backend', 'Sync lines', 'enum', 1288, {def: null, nullable: true, none: 'Not set up', noneDesc: 'No event goes out on a line.', wide: true, device: 'devices.sync', options: [['nidaq', 'NI-DAQ', 'Pulses real digital lines for an external recording system.'], ['datapixx', 'DATAPixx3', 'Pulses the DATAPixx3’s digital outputs.'], ['simulated', 'Simulated', 'Records the pulses; no line moves.'], ['none', 'Disabled', 'Sync is switched off.']]}),
      f(sy + 'pulse_ms', 'Pulse length', 'number', 1289, {def: 2, xmin: 0, unit: 'ms', when: backend(sy), src: M + '1289, rule 1295'}),
      f(sy + 'event_lines', 'Event lines', 'json', 1290, {def: {}, wide: true, when: backend(sy), hint: 'Which of the experiment’s events pulse which line, as {"STIM_ON": "Dev1/port0/line0"}. An event with no entry pulses nothing.'}),
    ]},
    {title: 'Storage', fields: [
      f('data_root', 'Data folder', 'path', 1602, {required: true, wide: true, options: O.folders.options, optSrc: O.folders.src}),
      f('real_data', 'Collects real data', 'bool', 1611, {def: true, hint: 'Off: the rig keeps rehearsal data only, and Run experiment refuses it.'}),
      f('database.enabled', 'Database of runs', 'bool', 334, {def: true}),
      f('database.artifact_max_bytes', 'Largest file copied into the database', 'int', 335, {def: 10000000, min: 0, unit: 'bytes', hint: '0 stores no file contents.', src: M + '335, rule 340'}),
    ]},
    {title: 'Live monitor', fields: [
      f('live_monitor.enabled', 'Live monitor', 'bool', 292, {def: false}),
      f('live_monitor.auto_open', 'Open it in the browser', 'bool', 293, {def: true}),
      f('live_monitor.port', 'Port', 'int', 294, {def: 0, hint: '0 asks the computer for a free port.', check: (x) => (x != null && x !== 0 && !(x >= 1024 && x <= 65535) ? 'The port is 0, or a number from 1024 to 65535.' : ''), src: M + '294, rule 316'}),
      f('live_monitor.max_rows', 'Rows kept per update', 'int', 301, {def: 1000, min: 1, unit: 'rows', src: M + '301, rule 318'}),
      f('live_monitor.gaze_traces', 'Gaze traces', 'bool', 310, {def: true}),
      f('live_monitor.camera', 'Eye camera', 'bool', 311, {def: true}),
    ]},
    {title: 'Neural recording', fields: [
      f(rc + 'backend', 'Recorder', 'enum', 1343, {def: null, nullable: true, none: 'None', noneDesc: 'No recorder runs beside the session.', device: 'devices.recording', options: [['spikeglx', 'SpikeGLX', 'alhazen records where its files land.'], ['simulated', 'Simulated', 'No acquisition software.']]}),
      f(rc + 'data_dir', 'Recorder’s folder', 'text', 1344, {def: '.', mono: true, when: backend(rc)}),
      f(rc + 'run_glob', 'Run folder pattern', 'text', 1345, {def: '*_g0', mono: true, when: backend(rc)}),
      f(sp + 'backend', 'Live spikes', 'enum', 1433, {def: null, nullable: true, none: 'None', noneDesc: 'No spike stream is read during the session.', wide: true, device: 'devices.spikes', options: [['spikeglx', 'SpikeGLX', 'Connects to SpikeGLX’s command server and detects threshold crossings.'], ['sorted_stream', 'Sorted stream', 'Subscribes to a real-time sorter publishing units over ZeroMQ.'], ['simulated', 'Simulated', 'Invents spikes from configured receptive fields.']]}),
      ...[['host', 'SpikeGLX host', 'text', 1436, {def: '127.0.0.1', mono: true}], ['port', 'SpikeGLX port', 'int', 1437, {def: 4142, min: 1024, max: 65535, src: M + '1437, rule 1484'}], ['stream', 'Stream', 'text', 1440, {def: 'imec0', mono: true, pattern: '^(imec\\d+|obx\\d+|nidq)$', rule: 'The stream is imec<N>, obx<N> or nidq.', src: M + '1440, rule 1498'}], ['channels', 'Channels', 'text', 1443, {def: 'all', mono: true, pattern: '^(all|\\d+(:\\d+)?(,\\d+(:\\d+)?)*)$', rule: 'Channels are “all” or a comma-separated list such as 0:31,40.', src: M + '1443, pattern 1404'}], ['threshold_sigmas', 'Threshold', 'number', 1448, {def: 4.5, xmin: 0, unit: 'σ'}], ['hp_window_ms', 'High-pass window', 'number', 1449, {def: 5, xmin: 0, unit: 'ms'}], ['refractory_ms', 'Refractory time', 'number', 1450, {def: 1, min: 0, unit: 'ms'}], ['car', 'Common average reference', 'bool', 1451, {def: true}]].map(([k, l, t, s, m]) => f(sp + k, l, t, s, Object.assign({when: (v) => has(v, sp + 'backend') === 'spikeglx'}, m))),
      f(sp + 'fetch_interval_ms', 'Fetch every', 'number', 1444, {def: 200, xmin: 0, unit: 'ms', when: (v) => ['spikeglx', 'sorted_stream'].includes(has(v, sp + 'backend'))}),
      ...[['address', 'Sorter address', 'text', 1473, {def: 'tcp://127.0.0.1:5556', mono: true, pattern: '^(tcp|ipc|inproc|pgm|epgm)://.+$', rule: 'A ZeroMQ address, such as tcp://127.0.0.1:5556.', src: M + '1473, pattern 1399'}], ['heartbeat_timeout_ms', 'Heartbeat timeout', 'number', 1478, {def: 2000, xmin: 0, unit: 'ms'}]].map(([k, l, t, s, m]) => f(sp + k, l, t, s, Object.assign({when: (v) => has(v, sp + 'backend') === 'sorted_stream'}, m))),
      ...[['sim_channels', 'Simulated channels', 'int', 1454, {def: 8, min: 1}], ['sim_rf_centers_dva', 'Receptive field centres', 'json', 1458, {def: null, hint: 'A list of [x, y] in degrees; empty lets alhazen place them.'}], ['sim_rf_sigma_dva', 'Receptive field size', 'number', 1459, {def: 1.5, xmin: 0, unit: '°'}], ['sim_baseline_hz', 'Baseline rate', 'number', 1460, {def: 3, min: 0, unit: 'Hz'}], ['sim_peak_hz', 'Peak rate', 'number', 1461, {def: 60, min: 0, unit: 'Hz'}], ['sim_latency_ms', 'Latency', 'number', 1462, {def: 40, min: 0, unit: 'ms'}], ['sim_duration_ms', 'Response length', 'number', 1463, {def: 80, xmin: 0, unit: 'ms'}], ['sim_respond_to', 'Responds to the event', 'text', 1468, {def: 'PROBE_ON', mono: true}], ['sim_seed', 'Seed', 'int', 1469, {def: 0}]].map(([k, l, t, s, m]) => f(sp + k, l, t, s, Object.assign({when: (v) => has(v, sp + 'backend') === 'simulated'}, m))),
    ]},
  ];

  /* ---- Task parameters: fields made from the task's own JSON schema (fixture task_schema.json) ---- */
  const UNITS = [['_dva_s', '°/s'], ['_dva', '°'], ['_deg', '°'], ['_ms', 'ms'], ['_s', 's'], ['_hz', 'Hz'], ['_px', 'px'], ['_ul', 'µL']];
  const SMALL = new Set(['dva', 'rt', 'ms', 'iti', 'sd', 'ul', 'hz', 'px', 's']);
  const human = (k) => { let w = k; const u = UNITS.find(([s]) => k.endsWith(s) && k.length > s.length); if (u) w = k.slice(0, -u[0].length); w = w.replace(/^p_/, 'P ').split('_').map((x) => (x === 'iti' ? 'ITI' : x === 'rt' ? 'RT' : x === 'mib' ? 'MIB' : x === 'sd' ? 'SD' : x)).join(' '); return [w[0].toUpperCase() + w.slice(1), u ? u[1] : '']; };
  /* Plain names for the task's keys. The schema gives keys and types only, so the words are this
   * prototype's; the key stays under each name. A key not listed here gets its own name in sentence case. */
  const PULSES = {n_pulses: ['Pulses'], pulse_ms: ['Pulse width'], inter_pulse_ms: ['Gap between pulses'], volume_ul: ['Volume instead of a pulse count', {none: 'Use the pulse count', hint: 'Needs this pulse width measured on the rig’s reward line.'}]};
  const sub = (pre, o) => Object.fromEntries(Object.entries(o).map(([k, v]) => [pre + k, v]));
  const quiet = ['sequence', 'constant', 'adjustment'], kind = (v) => has(v, 'paradigm.kind');
  const T = Object.assign({
    subject_kind: ['Subject', {none: 'Not set'}],
    reward: ['Reward policy', {choices: ['The task’s own', 'Set here']}],
    'reward.by_outcome': ['Pulses for each outcome', {hint: 'A map from an outcome’s name to its pulses, as JSON.'}],
    'reward.on_fault': ['Reward when a device fault ends a trial', {choices: ['No reward', 'Give pulses']}],
    'reward.on_calibration_target': ['Reward for each calibration target', {choices: ['No reward', 'Give pulses']}],
    'reward.on_validation_target': ['Reward for each validation target', {choices: ['Same as a calibration target', 'Give pulses']}],
    'reward.validation_pays': ['A validation target is paid for', {options: [['fixation', 'A stable fixation', 'Whatever the measured error.'], ['within_limit', 'An error within the limit', 'Only a target within the worst-target limit.']]}],
    'reward.accept_pays': ['Calibration accept pays', {def: 'press', nullUsesDefault: true, nullable: false, seg: true, options: [['press', 'At the press', 'An accepted target is paid the moment SPACE (or the live monitor’s accept) is pressed.'], ['measured', 'When measured', 'An accepted target is paid once the tracker has sampled or measured it.']], hint: 'At the press is the default when targets are paid. When measured: once the tracker has sampled or measured it. At the press: the moment SPACE or the live monitor’s accept is pressed.'}],
    'reward.scale': ['Reward scale', {unit: '×', hint: 'Multiplies every pulse count.'}],
    'reward.pay_recycled_once': ['Pay a trial repeated for dropped frames once', {hint: 'Off pays the repeated trial and its repeat.'}],
    'paradigm.kind': ['Method', {seg: false, options: [
      ['sequence', 'Fixed sequence', 'Each condition a set number of times.'],
      ['constant', 'Constant stimuli', 'Every level the same number of times.'],
      ['staircase', 'Up-down staircase', 'Steps one parameter up after misses and down after correct answers.'],
      ['questplus', 'QUEST+', 'Adaptive: picks each level from what the answers so far say.'],
      ['adjustment', 'Method of adjustment', 'The subject sets the stimulus; each condition a set number of times.']],
      onChange: (v) => { const p = v.paradigm, k = p.kind;
        p.staircase = k === 'staircase' ? p.staircase || {parameter: null, start: null, step: null, n_up: 1, n_down: 2, step_up: null, step_down: null, discard_reversals: 4, n_reversals: null, n_trials: null, min_value: null, max_value: null, interleave_by: null, starts: null} : null;
        p.quest = k === 'questplus' ? p.quest || {parameter: null, intensities: [], thresholds: [], slopes: [3.5], lower_asymptotes: null, n_alternatives: null, lapse_rates: [0.02], lapse_grid: null, n_trials: 60, scale: 'linear', interleave_by: null, interleave_order: 'random'} : null;
        if (k !== 'adjustment') p.adjustment = null;
        if (quiet.includes(k)) p.balance_other_factors = false; else { p.retry = 'end'; p.balance_over_time = false; } }}],
    'paradigm.n_per_condition': ['Trials per condition', {min: 1, rule: 'Trials per condition must be 1 or more.', when: (v) => quiet.includes(kind(v))}],
    'paradigm.shuffle': ['Shuffle the trial order', {when: (v) => quiet.includes(kind(v))}],
    'paradigm.balance_over_time': ['Every condition once before any comes again', {when: (v) => quiet.includes(kind(v)), hint: 'Each repeat of the conditions is shuffled on its own.'}],
    'paradigm.retry': ['A trial that did not complete comes back', {options: [['end', 'At the end', 'After every trial still planned.'], ['random_later', 'At a random later trial', 'So a repeat cannot be told by where it falls.']], when: (v) => quiet.includes(kind(v))}],
    'paradigm.retry_min_distance': ['Trials before it comes back, at least', {min: 0, rule: 'The number of trials must be 0 or more.', hint: 'Fewer only when fewer trials are left.', when: (v) => quiet.includes(kind(v)) && has(v, 'paradigm.retry') === 'random_later'}],
    'paradigm.balance_other_factors': ['Balance the task’s other conditions', {when: (v) => !quiet.includes(kind(v)), hint: 'Each combination of the other condition keys once per shuffled pass. Off leaves them out of the trial.'}],
    'paradigm.adjustment': ['Starting value of each trial', {choices: ['The task’s own', 'Random and recorded'], when: (v) => kind(v) === 'adjustment'}],
    'paradigm.adjustment.start_parameter': ['Condition parameter that holds the start', {required: true, mono: true, hint: 'The task starts the stimulus at this parameter’s value.'}],
    'paradigm.adjustment.start_min': ['Lowest start', {required: true}],
    'paradigm.adjustment.start_max': ['Highest start', {required: true, check: (x, v) => (x != null && has(v, 'paradigm.adjustment.start_min') != null && !(x > has(v, 'paradigm.adjustment.start_min')) ? 'The highest start must be above the lowest.' : '')}],
    'paradigm.staircase': null, 'paradigm.quest': null,
    'paradigm.staircase.parameter': ['Parameter it changes', {required: true, mono: true, hint: 'A condition parameter of the task.'}],
    'paradigm.staircase.start': ['Starting value', {required: true}],
    'paradigm.staircase.step': ['Step size', {required: true, xmin: 0, rule: 'The step must be more than 0.'}],
    'paradigm.staircase.n_up': ['Misses before a step up'],
    'paradigm.staircase.n_down': ['Correct answers before a step down', {hint: '2 down, 1 up with equal steps converges on 70.7% correct.'}],
    'paradigm.staircase.step_up': ['Step up', {none: 'The step size', xmin: 0, rule: 'The step up must be more than 0.', hint: 'Unequal steps move the point the staircase converges on.'}],
    'paradigm.staircase.step_down': ['Step down', {none: 'The step size', xmin: 0, rule: 'The step down must be more than 0.'}],
    'paradigm.staircase.discard_reversals': ['First reversals left out of the threshold', {min: 0, rule: 'The number of reversals left out must be 0 or more.', hint: 'Reversals at the lowest or highest value are left out too.'}],
    'paradigm.staircase.n_reversals': ['Stop after reversals', {none: 'No limit', soft: true, check: (x, v) => (x == null && has(v, 'paradigm.staircase.n_trials') == null ? 'Give a number of reversals, a number of trials, or both: a staircase must stop.' : '')}],
    'paradigm.staircase.n_trials': ['Stop after trials', {none: 'No limit'}],
    'paradigm.staircase.min_value': ['Lowest value', {none: 'No limit'}],
    'paradigm.staircase.max_value': ['Highest value', {none: 'No limit'}],
    'paradigm.staircase.interleave_by': ['One staircase for each level of', {mono: true, none: 'One staircase', hint: 'A condition key; empty runs one staircase.'}],
    'paradigm.staircase.starts': ['Starting value of each staircase', {hint: 'A map from a level to its start, as JSON; a level not named starts at the starting value.', when: (v) => !!has(v, 'paradigm.staircase.interleave_by'),
      check: (x) => (x != null && (typeof x !== 'object' || Array.isArray(x) || Object.values(x).some((s) => typeof s !== 'number')) ? 'Give a map from a level to a number, such as {"easy": 0.9, "hard": 0.1}.' : '')}],
    'paradigm.quest.parameter': ['Parameter it changes', {required: true, mono: true, hint: 'A condition parameter of the task.'}],
    'paradigm.quest.intensities': ['Levels it may show', {required: true, rule: 'Give at least one level.'}],
    'paradigm.quest.thresholds': ['Thresholds it considers', {required: true, rule: 'Give at least one threshold.'}],
    'paradigm.quest.slopes': ['Slopes it considers'],
    'paradigm.quest.n_alternatives': ['Alternatives in a forced choice', {min: 2, soft: true, none: 'Not a forced choice', rule: 'A forced choice has 2 or more alternatives.', hint: 'The guess rate is 1 over this: 0.5 for two alternatives.',
      onChange: (v) => { const q = v.paradigm && v.paradigm.quest; if (q && q.n_alternatives != null) q.lower_asymptotes = null; },
      check: (x, v) => { const g = has(v, 'paradigm.quest.lower_asymptotes'); return x == null && !(Array.isArray(g) && g.length) ? 'Give the number of alternatives or the guess rates: QUEST+ assumes neither.' : ''; }}],
    'paradigm.quest.lower_asymptotes': ['Guess rates it considers', {none: '1 over the number of alternatives', hint: 'For a task with no forced choice, such as 0 for yes/no detection.',
      check: (x, v) => { const n = has(v, 'paradigm.quest.n_alternatives'); return n >= 2 && Array.isArray(x) && x.some((r) => Math.abs(r - 1 / n) > 1e-9) ? `With ${n} alternatives the guess rate is ${+(1 / n).toFixed(4)}. Clear one of the two.` : ''; }}],
    'paradigm.quest.lapse_rates': ['Lapse rates it considers', {when: (v) => has(v, 'paradigm.quest.lapse_grid') == null}],
    'paradigm.quest.lapse_grid': ['Lapse rate grid', {type: 'enum', nullable: true, none: 'The lapse rates given', options: [['monkey', 'Monkey', '0, 2, 5, 10 and 20%.']]}],
    'paradigm.quest.n_trials': ['Number of trials', {min: 1, rule: 'The number of trials must be 1 or more.'}],
    'paradigm.quest.scale': ['Scale of the levels', {options: [['linear', 'Linear'], ['log10', 'Log10'], ['dB', 'dB']]}],
    'paradigm.quest.interleave_by': ['One staircase for each level of', {mono: true, none: 'One staircase', hint: 'A condition key; empty runs one staircase.'}],
    'paradigm.quest.interleave_order': ['Order of the staircases', {options: [['random', 'Random', 'The next staircase is drawn at random.'], ['round_robin', 'Fixed cycle', 'The staircases take turns in the same order.']], when: (v) => !!has(v, 'paradigm.quest.interleave_by')}],
    'paradigm.blocks': ['Blocks', {choices: ['One run, no blocks', 'Split into blocks']}],
    'paradigm.blocks.n_blocks': ['Number of blocks', {min: 1, rule: 'The number of blocks must be 1 or more.'}],
    'paradigm.blocks.trials_per_block': ['Trials in a block', {min: 1, soft: true, none: 'The block’s own plan', rule: 'Trials in a block must be 1 or more.', hint: 'Completed trials. A staircase or QUEST+ needs it to know where a block ends.',
      check: (x, v) => (x == null && ['staircase', 'questplus'].includes(kind(v)) ? 'A staircase or QUEST+ needs the number of trials in a block.' : '')}],
    'paradigm.blocks.breaks': ['Rest between blocks'],
    'paradigm.blocks.validate_after_break': ['Check the eye tracker’s calibration after each rest', {check: (x, v) => (x && !has(v, 'paradigm.blocks.breaks') ? 'This needs Rest between blocks: the check runs at the end of each rest.' : '')}],
    eccentricity_dva: ['Distance of the dot field from fixation'], side: ['Side of the dot field'],
    n_dots: ['Number of dots'], dot_size_dva: ['Dot size'], field_diam_dva: ['Dot field diameter'], gauss_sigma_dva: ['Soft edge of the field', {hint: 'Sigma of the Gaussian that fades the dots towards the edge.'}],
    speed_dva_s: ['Dot speed'], dot_life: ['Dot lifetime'], pre_stimulus: ['Before the motion', {options: [['noise', 'Noise dots'], ['none', 'Nothing']]}],
    coherences: ['Coherence levels', {hint: 'Each from 0 to 1, with 0 as the control.', check: (x) => (!Array.isArray(x) || x.length < 2 ? 'Give at least two coherence levels.' : x.some((c) => !(c >= 0 && c <= 1)) ? 'Every coherence must be from 0 to 1.' : new Set(x).size !== x.length ? 'A coherence level is repeated.' : !x.includes(0) ? 'Include coherence 0: it is the control.' : '')}],
    fix_size_dva: ['Fixation point size'], fix_color: ['Fixation point colour', {hint: 'Red, green, blue, each from −1 to 1.'}], fix_window_dva: ['Fixation window'],
    target_tolerance_dva: ['Margin around the field that counts as landed'], fixation_at_go: ['Fixation point during the motion', {options: [['off', 'Goes off'], ['on', 'Stays on']]}],
    max_consecutive_failures: ['Failed trials in a row before pausing', {none: 'Never pause'}],
    acquire_timeout: ['Time allowed to reach fixation'], acquire_hold: ['Hold that counts as fixating'], fixation_hold: ['Fixation before the motion'], fixation_jitter: ['Random extra fixation', {check: (x, v) => (x && x.ms != null && has(v, 'fixation_hold.ms') != null && x.ms > has(v, 'fixation_hold.ms') ? 'The random extra fixation must not exceed Fixation before the motion.' : '')}],
    blink_period: ['Blink allowance'], response_timeout: ['Time allowed to respond'], landing_dwell: ['Wait after the saccade starts', {hint: 'Where gaze is this long after the saccade starts is the landing point.'}], iti: ['Gap between trials'],
    lapse_rt_min_ms: ['Shortest reaction time kept', {check: (x, v) => (x != null && has(v, 'lapse_rt_max_ms') != null && x >= has(v, 'lapse_rt_max_ms') ? 'The shortest reaction time kept must be below the longest.' : '')}],
    lapse_rt_max_ms: ['Longest reaction time kept'], lapse_endpoint_dva: ['Farthest landing from the field kept'],
    'simulation.mib_slope_dva': ['Bias for each unit of coherence'], 'simulation.landing_sd_dva': ['Landing scatter'], 'simulation.amplitude_sd_dva': ['Amplitude scatter'], 'simulation.session_offset_sd_dva': ['Offset between sessions'],
    'simulation.median_latency_s': ['Median saccade latency'], 'simulation.p_fixation_break': ['Chance of a fixation break'], 'simulation.p_no_saccade': ['Chance of no saccade'], 'simulation.p_misdirected': ['Chance of a misdirected saccade'], 'simulation.gaze_noise': ['Add noise to the gaze'],
  }, sub('reward.on_fault.', PULSES), sub('reward.on_calibration_target.', PULSES), sub('reward.on_validation_target.', PULSES));
  const SECTION = {session: 'Subject and reward', stimulus: 'Stimulus', timing: 'Timing', other: 'Analysis'};
  const NOTES = {'Trial order': 'Which trials are served and in what order. Source: <span class="mono">paradigms/config.py:131</span>.', 'Simulated observer': 'What Simulate runs against.', Analysis: 'The lapse rule the offline report applies.'};
  O.task = (schema = fx.task_schema) => {
    const defs = schema.$defs || {}, secs = {}, order = ['Trial order', 'Subject and reward', 'Stimulus', 'Fixation and response', 'Timing', 'Simulated observer', 'Analysis'];
    const deref = (s) => (s.$ref ? Object.assign({}, defs[s.$ref.split('/').pop()], s, {$ref: undefined, _name: s.$ref.split('/').pop()}) : s);
    const add = (sec, d) => { const t = T[d.path]; if (t) { d.label = t[0]; Object.assign(d, t[1] || {}); if (d.options && d.seg !== false) d.seg = d.options.length <= 3 && !d.nullable; if (t[1] && t[1].when && d.up) { const a = d.up, b = t[1].when; d.when = (v) => a(v) && b(v); } } delete d.up; (secs[sec] = secs[sec] || []).push(d); };
    const walk = (props, prefix, sec0, when, depth, pdef) => {
      for (const [k, raw] of Object.entries(props)) {
        let s = raw, nullable = false;
        if (s.anyOf) { const non = s.anyOf.filter((x) => x.type !== 'null'); nullable = non.length < s.anyOf.length; s = Object.assign({}, raw, non[0], {anyOf: undefined}); }
        s = deref(s);
        const path = prefix + k, [name, unit] = human(k);
        const sec = sec0 || (k === 'paradigm' ? 'Trial order' : k === 'simulation' ? 'Simulated observer' : SECTION[s['x-alhazen-section']] || (/^(fix|target|fixation|max_consecutive)/.test(k) ? 'Fixation and response' : 'Analysis'));
        /* The default the task itself gives a nested key wins over the nested model's own. */
        const def = pdef && pdef[k] !== undefined ? pdef[k] : raw.default;
        const base = {path, key: path, label: name, def: def === undefined ? undefined : def, when, up: when, src: `fixture task_schema.json (${path})`};
        if (s._name === 'Duration') add(sec, Object.assign(base, {type: 'duration', nullable}));
        else if (s.enum) add(sec, Object.assign(base, {type: 'enum', nullable, none: 'Not set', seg: s.enum.length <= 3 && !nullable, options: s.enum.map((v) => [v, String(v)[0].toUpperCase() + String(v).slice(1).replace(/_/g, ' ')])}));
        else if (s.type === 'boolean') add(sec, Object.assign(base, {type: 'bool'}));
        else if (s.type === 'number' || s.type === 'integer') add(sec, Object.assign(base, {type: s.type === 'integer' ? 'int' : 'number', nullable, none: 'Not set', unit, min: s.minimum, max: s.maximum, xmin: s.exclusiveMinimum, xmax: s.exclusiveMaximum}));
        else if (s.type === 'string') add(sec, Object.assign(base, {type: 'text', nullable: true}));
        else if (s.type === 'array') add(sec, Object.assign(base, {type: s.items && s.items.type === 'number' || s.prefixItems ? 'list' : 'json', numbers: true, nullable}));
        else if (s.type === 'object' && s.properties && depth < 3) {
          /* An optional block is a choice between two named states, never a switch; the blocks a
           * Method needs (T has null for them) follow the Method and have no control of their own. */
          const own = T[path] !== null;
          if (nullable && own) add(sec, Object.assign(base, {type: 'present', def: null, make: Object.fromEntries(Object.entries(s.properties).map(([pk, pv]) => [pk, pv.default === undefined ? null : pv.default]))}));
          const w2 = nullable ? (v) => (!when || when(v)) && !!has(v, path) : when;
          walk(s.properties, path + '.', sec, w2, depth + 1, nullable ? null : def);
        } else add(sec, Object.assign(base, {type: 'json'}));
      }
    };
    walk(schema.properties, '', '', null, 0, null);
    return order.filter((t) => secs[t]).map((t) => ({title: t, note: NOTES[t], fields: secs[t]}));
  };
  /* The values a task starts from: every default the schema gives. */
  O.taskDefaults = (schema = fx.task_schema) => Object.fromEntries(Object.entries(schema.properties).map(([k, v]) => [k, v.default === undefined ? null : JSON.parse(JSON.stringify(v.default))]));
})();
