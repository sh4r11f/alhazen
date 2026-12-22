/* Idea 1b's dialogs, menus, popovers and settings pages, built on ui5.js
 * with the option lists of options5.js. It replaces the kit's dialogs and
 * the shell's list pages for the page that loads it; nothing else changes.
 * Needs fixtures.js, kit.js, live.js, blocks.js, shell4.js, ui5.js, options5.js. */
(function () {
  'use strict';
  const fx = window.FX, K = window.K, B = window.B, S4 = window.S4, U = window.U5, O = window.O5, esc = K.esc, proj = K.proj;
  const S = () => K.setup, D = U.dialogs, clone = (v) => JSON.parse(JSON.stringify(v));
  const doAttr = (name, arg) => (name ? ` data-do="${name}"${arg != null && arg !== '' ? ` data-arg="${esc(arg)}"` : ''}` : '');
  const say = (label, msg, cls = '', name = '', arg = '') => `<button type="button" class="${cls}" data-act="${name ? 'do' : 'toast'}" data-msg="${esc(msg)}"${doAttr(name, arg)}>${label}</button>`;
  /* A footer key that finishes the dialog: refused while a field breaks its rule. */
  const done = (label, msg, cls = '', name = '', arg = '') => `<button type="button" class="${cls}" data-act="d5-done" data-msg="${esc(msg)}"${doAttr(name, arg)}>${label}</button>`;
  const cancel = (label = 'Cancel') => `<button type="button" data-act="close">${label}</button>`;
  K.acts['d5-done'] = (el) => {
    /* The form is the one of the dialog this key is in (U.formOf), never the one that was bound last. */
    const l = U.formOf(el), d = el.closest('dialog, .popover5');
    /* Nothing is saved or used while a field or the text is wrong, from the footer or from Save as. */
    if (l && U.tryForm(el)) { const te = l.root.querySelector('[data-terr]');
      if (te && !te.hidden) { K.toast('Fix the text first: it cannot be read yet'); l.root.querySelector('#u5-text').focus(); return; }
      const bad = l.root.querySelector('.fld5.bad:not([hidden]) :is(input, textarea, .lb5-btn)'); /* Said by the dialog's own header line ("2 fields need fixing"), not by a toast over the footer's keys. */
      /* What an earlier attempt was told is not about this one, and a field the Text view hides is shown before it is focused. */
      const told = l.root.querySelector('.d5-body > .derr'); if (told) told.remove();
      U.closePop(); if (bad && !bad.offsetWidth) U.reveal(l, bad.closest('[data-fld]').dataset.fld); else if (bad) bad.focus(); return; }
    const shut = () => { if (d && d.tagName === 'DIALOG') { U.settle(); K.close(); } else U.closePop(); };
    /* A key that names an action does it with the form's values; the dialog stays open if it is refused. */
    if (el.dataset.do && window.A) { window.A.run(el.dataset.do, el, window.A.ctx(el, {msg: el.dataset.msg, shut})); return; }
    shut();
    K.toast(el.dataset.msg);
  };
  const when = (iso) => `${K.date(iso)}, ${K.time(iso)}`;
  const sexLabel = (v) => (O.sexes.options.find((o) => o[0] === v) || [v, v || 'not recorded'])[1];
  const protoLabel = (p) => (O.protocols.options.find((o) => o[0] === p) || [p, p])[1];
  /* The config's own screen and tracker, as it is saved: the preset it came from says nothing of an edit or a new name. */
  const rigSummary = (r) => {
    const v = r.values || {}, m = v.monitor, t = v.devices && v.devices.eyetracker;
    const own = m && m.width_px && m.height_px && m.refresh_rate_hz
      ? `${m.width_px} × ${m.height_px} px · ${m.refresh_rate_hz} Hz · ${(t && t.backend) || 'no eye tracker'} · ` : '';
    return `${own}${v.real_data ? 'real data' : 'rehearsal data only'}`;
  };
  const presets = K.presets;
  const targetOf = (key) => Object.assign({}, clone(proj.calibration_targets.defaults), clone(presets[key].target), {pulse: Object.assign({}, proj.calibration_targets.defaults.pulse, presets[key].target.pulse || {})});
  const targetLine = (t) => (t.appearance === 'standard' ? `Dot · ${t.dot_size_px} px · ${t.dot_color}` : t.appearance === 'images' ? 'Pictures, in order' : 'Random pictures') + (t.motion === 'pulse' ? ' · pulsating' : t.motion === 'ring_shrink' ? ' · shrinking ring' : t.motion === 'ring_knock' ? ' · ring with a knock' : '');
  /* A dialog with nothing to edit says why, in its own place. */
  const nothing = (title, why) => ({title, what: '', small: true, body: `<p class="flush">${esc(why)}</p>`, right: [cancel('Close')]});
  const form = (id, sections, values, more = {}) => Object.assign({id, sections, values, saved: clone(values)}, more);
  const simple = (f, spec) => Object.assign({body: U.fields(f), ready: (d) => U.bind(d, f), reset: f.sections.some((s) => s.fields.some((x) => x.def !== undefined))}, spec);

  /* ---- The second line of an option, by the select's name ---- */
  Object.assign(U.describe, {
    mode: (v) => K.mode(v).desc,
    'f-mode': (v) => (v ? K.mode(v).desc : ''),
    subject: (v) => { const s = K.subjects.find((x) => x.code === v); return s ? (s.age ? `${s.age} years · ${sexLabel(s.sex)}` : 'No age or sex recorded') : ''; },
    experimenter: (v) => { const e = K.experimenters.find((x) => x.name === v); return e && e.initials ? `Initials ${e.initials}` : ''; },
    rig: (v) => rigSummary(K.rig(v)),
    preset: (v) => (presets[v] ? targetLine(targetOf(v)) : ''),
    paramSet: (v) => { const p = proj.parameter_sets.find((x) => x.label === v); return p ? `${p.task ? `Task ${p.task} · ` : ""}${p.params}` : ''; },
    species: (v) => ({'': 'Keeps the setting on the device.', human: 'Human optimization.', nhp: 'Non-human primate optimization.'}[v]),
    'up-server': (v) => { const s = fx.servers.servers.find((x) => x.id === v); return s ? `${protoLabel(s.protocol)} · ${s.localPath || s.host}` : ''; },
    'results-session': (v) => { const s = K.session(v.split('/').pop()); return s ? `${s.trials} trials · ${s.upload ? 'uploaded' : 'not uploaded'}` : ''; },
  });

  /* ---- Session setup: what differs from the last run, and the rules of its fields ---- */
  const LAST = new Proxy({}, {get: (_, k) => K.setupDefaults()[k]});
  const NAMES = {mode: 'Mode', subject: 'Subject', sessionNo: 'Session', experimenter: 'Experimenter', usubject: 'Subject ID', uinitials: 'Initials', uage: 'Age', usex: 'Sex', seed: 'Random seed', trials: 'Trials per condition', headless: 'Headless simulation', mouseGaze: 'Mouse as gaze', windowed: 'Windowed display', gazeTraces: 'Gaze traces', camera: 'Eye camera', extra: 'Extra arguments', rig: 'Rig config', species: 'TRACKPixx3 species', preset: 'Calibration preset', paramSet: 'Task parameters'};
  const num = (v) => (String(v).trim() === '' ? null : Number(v));
  const RULES = {
    sessionNo: (v) => (num(v) >= 1 && Number.isInteger(num(v)) ? '' : O.rules.session.rule),
    usubject: (v) => (!v || new RegExp(O.rules.subject.pattern, 'u').test(v) ? '' : O.rules.subject.rule),
    uinitials: (v) => (!v || new RegExp(O.rules.initials.pattern, 'u').test(v) ? '' : O.rules.initials.rule),
    uage: (v) => (!v || (/^\d+(\.\d)?$/.test(v) && Number(v) <= O.rules.age.max) ? '' : O.rules.age.rule),
    trials: (v) => (num(v) >= 1 && Number.isInteger(num(v)) ? '' : 'Trials per condition must be a whole number, 1 or more.'),
    seed: (v) => (v === '' || (Number.isInteger(num(v)) && num(v) >= 0) ? '' : 'The seed is a whole number, 0 or more; leave it empty for a new one each run.'),
    columns: (v) => (v === '' || (Number.isInteger(num(v)) && num(v) >= 1) ? '' : 'Sheet columns must be a whole number, 1 or more; leave it empty for automatic.'),
  };
  function setupMarks() {
    const formEl = document.getElementById('launch-form'); if (!formEl) return;
    const changed = [], off = /[?&]state=refused/.test(location.hash);
    for (const [k, name] of Object.entries(NAMES)) {
      const c = formEl.querySelector(`[data-bind="${k}"]`); if (!c) continue;
      const box = c.closest('.sw, .f, .cstage'); if (!box) continue;
      const diff = !off && String(S()[k]) !== String(LAST[k]); if (diff && !c.closest('[hidden]')) changed.push(name);
      let m = box.querySelector(':scope > .chg5, :scope > .pick > .chg5');
      if (!m) { m = document.createElement('span'); m.className = 'chg5'; m.innerHTML = `<span class="fchg">Changed</span><button type="button" class="link5" data-act="s5-reset" data-arg="${k}" aria-label="Reset ${esc(name)} to the last run’s">Reset</button>`; if (box.classList.contains('cstage')) box.querySelector('.stage-title').after(m); else if (box.classList.contains('f') && box.firstElementChild) box.firstElementChild.after(m); else box.append(m); box.classList.add('has-chg5');
        /* A label names its first control, which is now Reset: it is told which one it is the label of. */
        if (box.tagName === 'LABEL' && !box.htmlFor) { const c = box.querySelector('input:not([type=hidden]), select, textarea'); if (c) { if (!c.id) c.id = `f-${k}`; box.htmlFor = c.id; } } }
      m.hidden = !diff;
    }
    for (const [k, rule] of Object.entries(RULES)) {
      const c = formEl.querySelector(`[name="${k}"]`); if (!c) continue;
      const box = c.closest('.f'); let e = box.querySelector('.ferr');
      if (!e) { e = document.createElement('span'); e.className = 'ferr'; e.setAttribute('role', 'alert'); box.append(e); }
      const msg = c.closest('[hidden]') ? '' : rule(c.value); e.hidden = !msg; e.textContent = msg; box.classList.toggle('bad', !!msg);
      if (msg) c.setAttribute('aria-invalid', 'true'); else c.removeAttribute('aria-invalid');
    }
    const line = document.querySelector('.cfg .lastline');
    if (line) { if (!line.dataset.same) line.dataset.same = line.textContent;
      line.innerHTML = changed.length ? `Changed from the last run: ${esc(changed.join(', '))}. <button type="button" class="link5" data-act="s5-resetall">Reset all</button>` : esc(line.dataset.same); }
  }
  (K.onRefresh = K.onRefresh || []).push(setupMarks);
  document.addEventListener('input', (e) => { if (e.target.closest && e.target.closest('#launch-form')) setupMarks(); });
  const putBack = (keys) => { keys.forEach((k) => { K.setup[k] = LAST[k]; }); K.store.set('setup.' + proj.id, K.setup);
    const raw = location.hash.slice(1), i = raw.indexOf('?'), q = new URLSearchParams(i < 0 ? '' : raw.slice(i + 1));
    if (keys.includes('mode') && q.has('mode')) { q.delete('mode'); const t = q.toString(); location.replace('#' + (i < 0 ? raw : raw.slice(0, i)) + (t ? '?' + t : '')); }
    else window.dispatchEvent(new HashChangeEvent('hashchange')); };
  K.acts['s5-reset'] = (el) => { const k = el.dataset.arg; putBack([k]); const c = document.querySelector(`#launch-form [data-bind="${k}"]`); if (c) (c._lb || c).focus(); };
  K.acts['s5-resetall'] = () => { putBack(Object.keys(NAMES)); K.toast('The form is back to the last run’s choices'); };

  /* ---- Config editors: rig, calibration preset, task parameters ---- */
  /* The dashboard writes rig configs; a preset or a parameter file is the experiment's own and is changed for one run. */
  const NOWRITE = 'The dashboard does not write this file: change it for this run here, or edit the file in the experiment’s folder.';
  const editorSpec = (f, view, spec) => { const e = U.editor(f, view === 'text' ? 'text' : 'fields', 'yaml', spec.search || '');
    return Object.assign(e, {wide: true, reset: true, left: [`<button type="button" data-pop="saveas" data-align="start">Save as new…</button><div id="pop-saveas" hidden><h3>Save as a new ${spec.kind}</h3><label class="f"><span>Name</span><input name="saveas-name" autocomplete="off" spellcheck="false" value="${esc(spec.copyName)}"></label><p class="fhint">${spec.nameRule}</p><div class="row end">${spec.writes ? done('Save', `Saved as the new ${spec.kind}`, '', 'cfg-saveas', spec.arg) : ''}</div>${spec.writes ? '' : `<p class="fhint">${NOWRITE}</p>`}</div>`, spec.writes ? done('Update config', spec.updated, '', 'cfg-update', spec.arg) : `<button type="button" disabled title="${NOWRITE}">Update config</button>`, ...(spec.check ? [done('Check', '', '', 'cfg-check', spec.arg)] : [])],
      primary: done('Use for this run', 'Kept for this run only; the saved config is unchanged', 'primary', 'cfg-use', spec.arg)}, spec); };
  D['rig-settings'] = D['r4-rig'] = (name, view) => { const r = K.rig(name || S().rig);
    if (!r.id) return nothing('Rig config', 'This machine has no rig config yet. Add one in Settings, Rigs.');
    /* Which events pulse a line or flash the photodiode are each session's, never the saved config's (machine_rig.strip_events).
       For the session's own rig the editor starts from the choice this run will use: one kept for it here, else the
       session's carried one, so the picker shows what the next run does rather than the config's empty lists. */
    const f = form('rig', O.rig(), K.rigStart(r));
    /* What Use for this run kept is this session's rig: the editor opens on it, each such setting marked against the config's own.
       Settings, Rigs edits the config itself, so it never opens on a session's draft. */
    const kept = !/^#\/settings/.test(location.hash) && r.name === S().rig && K.tempRig && K.tempRig.name === r.name ? K.tempRig.values : null;
    if (kept) { f.values = clone(kept); f.kept = clone(kept); }
    const spec = editorSpec(f, view, {title: `Rig config “${r.name}”`, what: `Changes how alhazen drives this rig. Saved on this machine (${esc(K.machine)}) as <span class="mono">${esc(r.file.split(/[\\/]/).pop())}</span>.`, search: 'Search rig settings…', check: true, kind: 'rig config', copyName: r.name + '-copy', nameRule: 'Letters, digits, “-” and “_”. The copy is listed under Settings, Rigs.', updated: `Rig config “${r.name}” updated`, writes: true, arg: 'rig:' + r.name});
    /* The screen's own drawing size, where the system tells it: the sentence a fullscreen run would refuse with, and the numbers one press away. */
    const dp = r.display && r.display.problem ? r.display : null;
    if (dp) spec.body = `<div class="banner warn" data-size-fix><span class="lamp warn" aria-hidden="true"></span><div>${esc(dp.problem)} On a Retina or HiDPI screen, Width and Height are the panel’s native pixels. <button type="button" class="key small" data-act="rig-use-size" data-w="${dp.surface[0]}" data-h="${dp.surface[1]}">Use ${dp.surface[0]} x ${dp.surface[1]}</button></div></div>${spec.body}`;
    /* Where this session's event lines come from, and what was left out of them (v3.10.0's Event lines block said both). */
    const sr = fx.session_rig || {}, src = sr.events_source, cap = (t) => t.charAt(0).toUpperCase() + t.slice(1);
    if (r.name === S().rig && ((src && src.label) || (sr.dropped || []).length)) spec.body = `<div class="note small" data-events-source><span class="lamp off" aria-hidden="true"></span><div><b>Event lines.</b> ${src && src.label ? esc(src.kind === 'none' || src.edited ? cap(src.label) : `Started ${src.label}`) + '.' : ''}${(sr.dropped || []).map((n) => ` Left out: ${esc(n)}.`).join('')}</div></div>${spec.body}`;
    /* Where the screen's size is not checked before the launch though it usually is (Windows with several monitors), the editor says why. */
    if (fx.rig_configs.display_unchecked && ((r.values || {}).monitor || {}).fullscreen !== false) spec.body += `<p class="fhint" data-size-unchecked>${esc(fx.rig_configs.display_unchecked)}</p>`;
    if (/(^|\s)#/m.test(r.text || '')) spec.body += `<p class="fhint" data-comments>Updating the config from this form writes the file anew, so the comments in it are dropped. To keep them, use “Edit the file, keeping comments…” in the config’s menu.</p>`;
    return spec; };
  K.acts['rig-use-size'] = (el) => { const l = U.formOf(el); if (!l) return;
    const te = l.root.querySelector('[data-terr]'); if (te && !te.hidden) { K.toast('Fix the text first: it cannot be read yet'); l.root.querySelector('#u5-text').focus(); return; }
    U.setPath(l.form.values, 'monitor.width_px', Number(el.dataset.w)); U.setPath(l.form.values, 'monitor.height_px', Number(el.dataset.h));
    U.rewrite(l.form, l.root); const t = l.root.querySelector('#u5-text'); if (t && l.form.text) t.value = l.form.text();
    const b = el.closest('[data-size-fix]'); if (b) { b.className = 'banner ok'; b.setAttribute('role', 'status'); b.innerHTML = `<span class="lamp live" aria-hidden="true"></span><div>Width and Height now read ${Number(el.dataset.w)} x ${Number(el.dataset.h)}, the screen’s drawing size. Press Update config to save them.</div>`; } };
  D.calibration = D['r4-cal'] = (key, view) => { key = presets[key] ? key : presets[S().preset] ? S().preset : Object.keys(presets)[0]; const p = presets[key];
    if (!p) return nothing('Calibration preset', `${S4.noPresets() || 'This experiment has no calibration presets (configs/calibration.yaml).'} A run calibrates the eye tracker with the target its rig config names.`);
    const f = form('cal', O.bySchema([{title: 'Preset', fields: [{path: 'label', label: 'Name shown in the list', type: 'text', required: true, maxlength: 100, free: true, src: 'config/calibration_presets.py:20'}, {path: 'key', label: 'Key in the file', type: 'static', mono: true}]}, {title: 'Target', note: 'What the subject looks at during calibration. Where the targets go and how gaze is fitted do not change.', fields: O.targetFields('target.')}, {title: 'Preview', cols: 1, fields: [{path: 'preview', label: 'Preview', type: 'static'}]}], Object.assign({$defs: fx.rig_schema.$defs}, fx.rig_schema['x-calibration-preset'])), {label: p.label, key, target: targetOf(key)},
      {onSync: (root, fm) => { const n = root.querySelector('[data-fld=preview]'); if (n) { const t = fm.values.target, img = t.appearance !== 'standard'; n.innerHTML = `<span class="flabel">At its still size, on the calibration grey</span><div class="calprev5" role="img" aria-label="Calibration target preview: ${esc(targetLine(t))}">${img ? ((pics) => (pics.length ? `<span class="pics">${pics.slice(0, 6).map((nm) => `<img src="/calibration-picture?project=${encodeURIComponent(proj.id)}&name=${encodeURIComponent(nm)}&token=${encodeURIComponent(window.Boot.token())}" alt="${esc(nm.replace('_', ' '))}" loading="lazy">`).join('')}</span>` : `<span class="pic">${t.appearance === 'images' ? 'no picture chosen' : 'a random picture'}</span>`))((t.images || []).length ? t.images : ((proj.calibration_targets || {}).images || [])) : `<span class="dot" data-css="width:${Math.min(96, Math.max(4, t.dot_size_px || 0))}px;height:${Math.min(96, Math.max(4, t.dot_size_px || 0))}px;background:${/^#[0-9a-f]{6}$/i.test(t.dot_color || '') ? t.dot_color : '#000'}"></span>`}</div><p class="fhint">${esc(targetLine(t))}</p>`; } }});
    /* What Use for this run kept is the next run's target: the editor opens on it, marked against the preset's own. */
    if (K.tempTarget && K.tempTargetOf === key) { f.values = Object.assign(clone(f.values), {target: clone(K.tempTarget)}); f.kept = clone(f.values); }
    const spec = editorSpec(f, view, {title: `Calibration preset “${p.label}”`, what: `Changes the calibration target of this preset, kept in <span class="mono">configs/calibration.yaml</span> of the experiment.`, kind: 'preset', copyName: key + '-copy', nameRule: 'Lower-case letters, digits, “-” and “_”, starting with a letter or digit.', updated: `Preset “${p.label}” updated`, writes: true, arg: 'cal:' + key});
    f.toText = (v) => ({presets: {[v.key]: {label: v.label, target: v.target}}});
    f.fromText = (o) => { const ps = (o && o.presets) || {}, k = Object.keys(ps)[0] || key, x = ps[k] || {}; return {key: k, label: x.label ?? '', target: Object.assign(targetOf(key), x.target || {})}; };
    return spec; };
  D.params = D['r4-params'] = (label, view) => { const ps = proj.parameter_sets.find((p) => p.label === (label || S().paramSet)) || proj.parameter_sets[0];
    if (!ps) return nothing('Task parameters', 'This experiment declares no task parameters.');
    /* The file's own values over the task's defaults; what was changed for this run comes first. A set with no file
     * is the task's own defaults (run.py's default_params= or the task's default file), read in the experiment's
     * interpreter: the schema's bare defaults leave out what that file sets, and then fail the task's own check. */
    const coded = ps.params ? null : K.need('/api/task-settings', {action: 'defaults', project: proj.id, selected: ps.label});
    /* Defaults that could not be read are said: the schema's bare ones are not the task's, and would be saved as if they were. */
    if (coded && coded.error) return nothing(`Task parameters “${ps.label}”`, `The defaults of the task could not be read: ${coded.error}`);
    const file = ps.params ? K.need(`/api/config?project=${encodeURIComponent(proj.id)}&path=${encodeURIComponent(ps.params)}`) : coded && {values: coded.values || {}};
    if (!file) return {waits: true, title: `Task parameters “${ps.label}”`, what: 'Reading the parameter file…', wide: true, body: '<p class="muted">Reading the parameter file…</p>', right: [cancel('Close')]};
    /* The fields are the chosen set's own task's: the page was loaded with the schema of the experiment's default
     * task only, so a set of another task asks for that task's schema and never draws or saves the default task's fields. */
    const own = (proj.tasks || []).some((t) => t.name === ps.task) && ps.task !== proj.default_task;
    const schema = own ? K.need(`/api/schema?project=${encodeURIComponent(proj.id)}&task=${encodeURIComponent(ps.task)}`) : fx.task_schema;
    if (!schema) return {waits: true, title: `Task parameters “${ps.label}”`, what: 'Reading the task’s parameter choices…', wide: true, body: '<p class="muted">Reading the task’s parameter choices…</p>', right: [cancel('Close')]};
    if (schema.error || !schema.properties) return nothing(`Task parameters “${ps.label}”`, `The parameter choices of the task ${ps.task} could not be read${schema.error ? ': ' + schema.error : '.'}`);
    const temp = K.tempParams && K.tempParamsOf === ps.label ? K.tempParams : null;
    const f = form('par', O.task(schema), Object.assign(O.taskDefaults(schema), clone(temp || file.values || {})));
    if (temp) { f.kept = clone(f.values); f.saved = Object.assign(O.taskDefaults(schema), clone(file.values || {})); }
    return editorSpec(f, view, {search: 'Search parameters…', writes: !file.error, title: `Task parameters “${ps.label}”`, what: `Changes what the task${ps.task ? ` <span class="mono">${esc(ps.task)}</span>` : ''} runs with, ${ps.params ? `kept in <span class="mono">${esc(ps.params)}</span>` : 'which has no parameter file: these are the defaults written in its code'}. ${K.illus('Values: the task’s defaults')}`, kind: 'parameter set', copyName: ps.label + ' copy', nameRule: 'The name shown in the Task parameters list.', updated: `“${ps.label}” updated`, arg: 'par:' + ps.label}); };

  /* ---- Measure rig ---- */
  D.measure = (name) => { const r = K.rig(name || S().rig), groups = [...new Set(proj.measurements.map((m) => m.group))];
    const input = (m, t) => { const mm = t.match(/^(\w+) \((.+)\)$/) || [0, t, '']; const [key, unit] = [mm[1], mm[2]]; const isNum = !/path|text/.test(unit);
      return `<label class="f"><span>${esc(key.replace(/_(cm|ms|s|ml)$/, '').replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase()))}</span>${isNum ? `<span class="unit5"><input class="num" type="number" min="0" step="any" name="mi-${esc(m.key)}-${esc(key)}" autocomplete="off" placeholder="Its own default…"><span class="u" aria-hidden="true">${esc(unit.replace(/,.*$/, ''))}</span></span>` : `<input name="mi-${esc(m.key)}-${esc(key)}" autocomplete="off" spellcheck="false"${/path/.test(unit) ? ' class="mono"' : ''} placeholder="${/path/.test(unit) ? 'A CSV file of readings…' : 'Optional…'}">`}</label>`; };
    /* The measurements themselves are the rig's own section (workspace_rig_measure.js): what to measure, the
     * run with its prompts answered here or at the rig, Stop, every earlier measurement with its report, Apply gamma. */
    return {title: `Measure rig “${r.name}”`, what: 'Runs a measurement on the rig; its result is written into this rig config.', wide: true,
      body: r.id && window.RigMeasure ? '<div class="rmx-host" data-measure></div>' : '<div class="empty"><h3>No rig config to measure</h3><p class="muted">Add a rig config in Settings, Rigs first.</p></div>',
      ready: (d) => { const host = d.querySelector('[data-measure]'); if (host) window.RigMeasure.render(host, {config: r, api: window.Boot.api, date: (t) => `${K.date(t)}, ${K.time(t)}`, document}); },
      stands: true, right: [cancel('Close')]}; };

  /* ---- People ---- */
  D.subject = (code) => { const s = K.subjects.find((x) => x.code === code) || {};
    const f = form('sub', [{title: '', fields: [
      {path: 'code', label: 'Subject ID', type: 'text', mono: true, required: true, free: true, pattern: O.rules.subject.pattern, rule: O.rules.subject.rule, placeholder: 'e.g. 009…'},
      {path: 'initials', label: 'Initials', type: 'text', free: true, maxlength: 5, pattern: O.rules.initials.pattern, rule: O.rules.initials.rule, placeholder: 'e.g. HD…'},
      {path: 'age', label: 'Age', type: 'number', def: null, nullable: true, none: 'Not recorded', unit: 'years', min: 0, max: O.rules.age.max, step: 0.1, rule: O.rules.age.rule},
      {path: 'sex', label: 'Sex', type: 'enum', def: null, nullable: true, none: 'Not recorded', options: O.sexes.options},
      {path: 'notes', label: 'Notes', type: 'area', free: true, wide: true, placeholder: 'Anything the next experimenter should know…'},
      {path: 'extra', label: 'Other columns', type: 'pairs', free: true, wide: true, add: 'Column', hint: 'Columns of the subjects file besides these, kept with the subject.'}]}],
    {code: s.code || '', initials: s.initials || '', age: s.age == null || s.age === '' ? null : Number(s.age), sex: s.sex || null, notes: s.notes || '', extra: clone(s.extra || [])});
    return simple(f, {title: code ? `Edit sub-${code}` : 'Add a subject', what: `${code ? 'Changes' : 'Adds'} a subject of ${esc(proj.title)}; the subjects file is written again.`, right: [cancel()], primary: done(code ? 'Save subject' : 'Add subject', code ? `sub-${code} saved` : 'Subject added', 'primary', 'subject-save', code)}); };
  D.experimenter = (name) => { const e = K.experimenters.find((x) => x.name === name) || {};
    const f = form('exp', [{title: '', fields: [{path: 'name', label: 'Name', type: 'text', required: true, free: true}, {path: 'initials', label: 'Initials', type: 'text', free: true, maxlength: 5, pattern: O.rules.initials.pattern, rule: O.rules.initials.rule}, {path: 'notes', label: 'Notes', type: 'area', free: true, wide: true}]}], {name: e.name || '', initials: e.initials || '', notes: e.notes || ''});
    return simple(f, {title: name ? `Edit ${name}` : 'Add an experimenter', what: `${name ? 'Changes' : 'Adds'} an experimenter on this machine; every experiment can choose them.`, small: true, right: [cancel()], primary: done(name ? 'Save experimenter' : 'Add experimenter', 'Experimenter saved', 'primary', 'experimenter-save', name)}); };
  /* The CSV copy of a list (General, Export writes it) read back after it was edited: what would change is shown before anything is written. */
  D['import-csv'] = (kind) => { kind = kind === 'experimenters' ? kind : 'subjects'; const title = `Import ${kind} from a file`, what = `Adds the ${kind} listed in a file; you see what would change before anything is written.`;
    const st = (K.csvImport = K.csvImport || {})[kind], again = say('Choose another file…', '', '', 'csv-again', kind);
    /* First the prototype's file chooser; the exported copy is the second way in. */
    if (!st) { const f = form('imp', [{title: '', cols: 1, fields: [{path: 'file', label: 'CSV or TSV file', type: 'file', accept: '.csv,.tsv', hint: kind === 'subjects' ? `Columns: participant_id, initials, age, sex. Sex is one of: ${O.sexes.options.map((o) => o[0]).join(', ')}. The exported copy of the list is read too.` : 'Columns: name, initials, notes. The exported copy of the list is read too.'}]}], {});
      return simple(f, {title, what, small: true, left: [say('Read the exported copy instead…', '', '', 'csv-copy', kind)], right: [cancel()], primary: say('Preview the import', 'Import preview ready', 'primary', 'csv-preview', kind)}); }
    const p = st.plan || K.need(`/api/manage/csv-plan?project=${encodeURIComponent(proj.id)}&kind=${kind}`);
    if (!p || p.error) return {waits: true, title, what, small: true, body: `<p class="muted wrapany">${p ? esc(p.error) : 'Reading the file…'}</p>${p ? `<p class="fhint">Export writes <span class="mono">${kind}.csv</span>; edit it, then import it here.</p>` : ''}`, left: [again], right: [cancel('Close')], primary: p ? say('Export the CSV copy', 'CSV copy written', 'primary', 'people-export') : ''};
    const who = (id) => { const r = (kind === 'subjects' ? K.subjects : K.experimenters).find((x) => x.id === id); return r ? (kind === 'subjects' ? `sub-${r.code}` : r.name) : id; };
    const rows = p.changes.filter((c) => c.action !== 'unchanged'), line = (c) => (c.action === 'update' ? `Update ${who(c.record_id)}: ${Object.keys(c.fields || {}).join(', ')}${c.status ? ` status → ${c.status}` : ''}` : c.action === 'add' ? `Add ${kind === 'subjects' ? `sub-${c.fields.code}` : c.fields.name}` : `${c.action}: ${c.reason || ''}`);
    return {title, what, body: `<p class="mono small wrapany flush">${esc(p.path)}${st.plan ? '' : ' · the exported copy'}</p>${rows.length ? `<div class="tablewrap"><table class="tbl"><caption class="sr">What would change</caption><thead><tr><th>Line</th><th>What would be done</th></tr></thead><tbody>${rows.map((c) => `<tr><td class="num">${c.line}</td><td>${esc(line(c))}</td></tr>`).join('')}</tbody></table></div>` : '<p class="muted">The file matches the records.</p>'}${p.absent.length ? `<p class="fhint">${p.absent.length} ${p.absent.length === 1 ? 'record is' : 'records are'} not in the file and stay as they are.</p>` : ''}`,
      left: [again], right: [cancel()], primary: rows.length ? done('Apply the import', 'Import applied', 'primary', 'csv-apply', kind) : ''}; };
  D.readback = () => { const p = K.need(`/api/manage/participants-plan?project=${encodeURIComponent(proj.id)}`);
    if (!p || p.error || !p.rows) return {title: 'Read back the edited subjects file', what: 'Takes the edits made to the subjects file outside the dashboard into its records.', body: `<p class="muted">${p ? esc(p.error || 'The subjects file holds nothing to read back.') : 'Reading the subjects file…'}</p>`, right: [cancel('Close')]};
    return {title: 'Read back the edited subjects file', what: 'Takes the edits made to the subjects file outside the dashboard into its records.', wide: true,
      body: `${(p.files || []).map((x) => `<p class="mono small wrapany flush">${esc(x.path)} · ${x.rows} rows</p>`).join('')}<div class="tablewrap"><table class="tbl"><caption class="sr">What the file holds and what would be done</caption><thead><tr><th>Line</th><th>Subject</th><th>Initials</th><th class="num">Age</th><th>Sex</th><th>What would be done</th></tr></thead><tbody>${p.rows.map((r) => `<tr><td class="num">${r.line}</td><td class="mono">sub-${esc(r.code)}</td><td>${esc(r.initials)}</td><td class="num">${esc(r.age)}</td><td>${esc(sexLabel(r.sex))}</td><td>${r.action === 'link' ? 'Already linked, no change' : esc(r.action)}</td></tr>`).join('')}</tbody></table></div>`,
      right: [cancel()], primary: done('Apply', 'Read-back applied', 'primary', 'readback')}; };

  /* ---- Experiments ---- */
  const pythonList = () => (proj.python ? [[proj.python, proj.python, `Python ${String(proj.python_version || '').split(' ')[0]} · alhazen ${proj.alhazen_version || 'not installed'}`]] : []);
  D['r4-register'] = D.register = () => { if (B.remote().add) return {title: 'Add an experiment', what: '', small: true, body: B.fromLibrary(), right: [cancel('Close')]};
    const f = form('reg', [{title: '', cols: 1, fields: [
      {path: 'folder', label: 'Experiment folder', type: 'path', required: true, placeholder: 'Choose or paste a folder…', hint: 'The folder that holds run.py.',
        check: () => ''},
      {path: 'python', label: 'Python interpreter (optional)', type: 'path', pick: 'file', def: '', placeholder: 'Find it in the folder', options: pythonList(), hint: 'Empty: the folder’s own environment, when it has one.'}]}], {folder: '', python: ''});
    return simple(f, {title: 'Register an experiment', what: `Adds an experiment folder to this dashboard; the folder itself is not changed.`, right: [cancel(), done('Check folder', '', '', 'check-folder')], primary: done('Register experiment', 'Experiment registered', 'primary', 'register')}); };
  D.project = () => { const f = form('prj', [{title: '', cols: 1, fields: [{path: 'folder', label: 'Folder', type: 'static', mono: true, hint: 'Fixed: an experiment is its folder. Register the new place to move it.'}, {path: 'python', label: 'Python interpreter', type: 'path', pick: 'file', placeholder: 'Choose or paste an interpreter…', options: pythonList(), hint: 'The interpreter that runs this experiment’s run.py.'}]}], {folder: proj.path, python: proj.python});
    return simple(f, {title: 'Project settings', what: `Changes which Python runs ${esc(proj.title)}.`, reset: true, refWord: 'what is saved', right: [cancel(), say('Re-check environment', 'Environment re-checked', '', 'recheck')], primary: done('Save', 'Project settings saved', 'primary', 'project-save')}); };
  const confirm = (title, what, body, yes, msg, keep, name, arg = '') => ({title, what, small: true, body: `<p class="flush">${body}</p>`, right: [cancel(keep)], primary: done(yes, msg, 'primary', name, arg)});
  /* Delete from the dashboard: from the experiment's own pages, the Experiments list or an Overview tile,
   * so it names the experiment it deletes (arg) rather than the open one. Files are never touched. */
  const named = (arg) => (arg && K.projects.find((x) => x.id === arg)) || proj;
  const sessionCount = (x) => { if (x.id === proj.id) return K.sessions.length; const o = K.need('/api/manage/overview'), r = o && !o.error ? (o.projects || []).find((p) => p.id === x.id) : null; return r && typeof r.sessions === 'number' ? r.sessions : null; };
  D.unregister = (arg) => { const x = named(arg), n = sessionCount(x);
    return confirm(`Delete ${x.title || x.name} from the dashboard?`, 'Removes the experiment from this dashboard.', `The dashboard forgets this experiment${n == null ? ' and its session records' : n === 0 ? '' : ` and its ${n} session record${n === 1 ? '' : 's'}`}. The folder <span class="mono">${esc(x.path)}</span> and its data are not touched: register the folder again to bring it back.`, 'Delete', 'Experiment deleted from the dashboard', 'Keep it', 'unregister', x.id); };
  /* Removing a rig config or a server is asked in the page's own dialog, as Archive and Unregister are. */
  D['rig-remove'] = (id) => { const r = K.rigs.find((x) => x.id === id); if (!r) return nothing('Remove a rig config', 'That rig config is no longer on this machine.');
    if (r.default) return nothing(`Remove the rig config ${r.name}`, 'The default config cannot be removed: make another one the default first.');
    return confirm(`Remove the rig config ${esc(r.name)}?`, 'Removes it from this machine.', `Runs can no longer use <b>${esc(r.name)}</b> on this machine. Sessions already recorded keep the copy of the rig config they ran with.`, 'Remove', `${r.name} removed from this machine`, 'Keep it', 'rig-delete', r.id); };
  D['server-remove'] = (id) => { const s = fx.servers.servers.find((x) => x.id === id); if (!s) return nothing('Remove a server', 'That server is no longer listed.');
    return confirm(`Remove the server ${esc(s.name)}?`, 'Removes it from the upload servers.', `Sessions can no longer be uploaded to <b>${esc(s.name)}</b> from this dashboard. Nothing on the server is deleted.`, 'Remove', `${s.name} removed`, 'Keep it', 'server-delete', s.id); };
  D.archive = (arg) => { const x = named(arg); return confirm(`Archive ${x.title || x.name}?`, 'Hides the experiment from the lists.', 'Everything is kept: the folder, the data and the session records. “Show archived” under Settings, Experiments brings it back.', 'Archive', 'Experiment archived', 'Keep it', 'archive', x.id); };
  D.shutdown = () => (fx.experiments.active ? nothing('Shut down the dashboard', 'A session is running. Stop it on Session setup first; shutting down never ends a session.') : confirm('Shut down the dashboard?', `Stops the dashboard on ${esc(K.machine)}.`, 'A running session is not stopped by this; stop it first. Start the dashboard again with <span class="mono">alhazen dashboard</span>.', 'Shut down', 'Dashboard shut down', 'Keep running', 'shutdown'));
  D['library-connect'] = () => { if (B.remote().library_change) return nothing('Library connection', B.remote().library_change);
    const f = form('lib', [{title: '', cols: 1, fields: [{path: 'url', label: 'Platform address', type: 'text', url: true, mono: true, required: true, free: true, pattern: '^https?://.+', rule: 'The address starts with http:// or https://.'}, {path: 'token', label: 'Machine token', type: 'text', secret: true, mono: true, free: true, placeholder: 'Paste the token from the platform…', hint: 'Make one on the platform’s Machines page. A local platform’s link with #token= needs none.'}, {path: 'label', label: 'Name on this page', type: 'text', free: true, placeholder: 'Library'}]}], {url: (fx.library.source && fx.library.source.origin) || '', token: '', label: ''});
    return simple(f, {title: 'Connect a library', what: 'Changes which Experiment Platform this machine shares experiments, rig configs and servers with.', small: true, left: [done('Disconnect', 'Library disconnected', 'danger', 'library-disconnect')], right: [cancel()], primary: done('Connect', 'Library connected', 'primary', 'library-connect')}); };

  /* Uploading this experiment to the library: where it is now, what an upload would send (GET /api/library/upload), and, when the folder
     has changes since its last commit, the choice between the last commit and the files as they are. */
  const PLACE = {local: 'Only on this machine', library: 'In your library', shared: 'Shared', published: 'Published'}, LEFT = {secret: 'credentials', data: 'session data'};
  B.libSize = (files, bytes) => `${files} file${files === 1 ? '' : 's'}, ${bytes >= 1e6 ? `${(bytes / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1e3))} kB`}`;
  B.libLeft = (withheld) => { const by = {}; for (const w of (withheld || []).filter((x) => x.reason !== 'environment')) (by[w.reason] = by[w.reason] || []).push(w.path);
    const parts = Object.entries(by).map(([r, paths]) => `${paths.length === 1 ? paths[0] : `${paths.length} files`} (${LEFT[r] || r})`); return parts.length ? `Left out: ${parts.join('; ')}.` : ''; };
  B.libPlace = (pid = proj.id) => { const l = fx.library, job = (l.uploads || {})[pid], at = (l.local || {})[pid], label = (l.source && l.source.label) || 'the platform';
    return {job, at, label, again: !!(at && at.state !== 'local' && at.via === 'upload'), can: !!(l.upload && l.upload.available && at && (at.state === 'local' || at.via === 'upload')), words: job && job.status === 'running' ? 'Uploading…' : at ? PLACE[at.state] || '' : ''}; };
  /* Your copies in the library, one a row (v3.10.0's Library list): what each is, what its folder here holds, its state, and the one thing to do with it. A folder that holds sessions asks before its files change. */
  const STAGES = {checking: 'Checking this machine', fetching: 'Downloading the files', writing: 'Writing the files', building: 'Building the environment', registering: 'Registering'};
  const libKept = new Set(), nSes = (n) => `${n} saved session${n === 1 ? '' : 's'}`;
  const copyState = (x) => { const j = x.job, d = x.disk || {state: 'absent'};
    if (j && j.status === 'running') return ['run', (STAGES[j.stage] || 'Working') + '…'];
    if (j && j.status === 'conflict' && !libKept.has(x.id)) return ['warn', 'Needs your answer'];
    if (j && j.status === 'failed') return ['bad', 'Download failed'];
    if (x.uploaded) return ['ok', 'Uploaded from this machine'];
    if (!x.downloadable) return ['', 'No revision yet'];
    if (d.state === 'absent') return ['', 'Not downloaded'];
    if (d.state === 'current') return ['ok', x.project ? 'On this machine' : 'On this machine, not set up'];
    return ['warn', d.state === 'outdated' ? 'Newer revision in the library' : 'Folder of unknown version']; };
  /* Through Mana a copy that is not set up here is added on the platform (B.fromLibrary); one that is can be updated. */
  const addedElsewhere = (x) => !!B.remote().add && !x.project;
  const copyAct = (x) => { const j = x.job, d = x.disk || {state: 'absent'}; if (addedElsewhere(x) || x.uploaded || !x.downloadable || (j && j.status === 'running')) return '';
    return d.state === 'absent' ? 'Download' : d.state === 'current' ? (x.project ? '' : 'Set up') : d.state === 'outdated' ? 'Update' : 'Check and set up'; };
  B.libCopies = () => { const l = fx.library, items = l.items || []; if (!l.configured) return ''; if (!items.length) return '<p class="muted flush" data-copies>Your library is empty. Add experiments to it on the platform.</p>';
    const get = (x, replace, text, cls = '') => `<button type="button" class="${cls}" data-act="do" data-do="library-download" data-arg="${esc(x.id)}"${replace ? ' data-replace="1"' : ''} data-msg="${esc(x.title || x.id)}: started">${text}</button>`;
    return `<div class="stack tight" data-copies><h3>Your copies</h3>${items.map((x) => { const d = x.disk || {state: 'absent', data: {}}, dd = d.data || {}, j = x.job, [tone, words] = copyState(x), act = copyAct(x), n = dd.sessions || 0;
      const conflict = j && j.status === 'conflict' && !libKept.has(x.id) && !addedElsewhere(x), asks = conflict || (!!act && d.state !== 'absent' && d.state !== 'current' && n > 0 && !libKept.has(x.id));
      const sub = [x.from && x.from !== x.title ? `From ${x.from}${x.by ? ' by ' + x.by : ''}` : x.by ? `By ${x.by}` : '', x.revision ? `revision ${x.revision}` : ''].filter(Boolean).join(' · ');
      const facts = [d.state !== 'absent' ? d.path : '', n ? nSes(n) + ((dd.folders || []).length ? ` in ${dd.folders.join(', ')}` : '') : '', d.state === 'outdated' && d.marker ? `folder holds revision ${d.marker.bundle}` : ''].filter(Boolean).join(' · ');
      return `<div class="well stack tight" data-copy="${esc(x.id)}"><div class="row"><b class="pushr">${esc(x.title || x.id)}</b><span class="tag ${tone}">${esc(words)}</span>${x.project && x.project !== proj.id ? `<button type="button" data-act="do" data-do="open-project" data-arg="${esc(x.project)}">Open</button>` : ''}${act && !asks ? get(x, false, act) : ''}</div>${sub ? `<p class="small muted flush">${esc(sub)}</p>` : ''}${facts ? `<p class="small mono flush wrapany">${esc(facts)}</p>` : ''}${j && j.status === 'done' && j.message && d.state === 'current' ? `<p class="small flush">${esc(j.message)}</p>` : ''}${j && j.status === 'failed' ? `<p class="note flush"><span class="lamp bad" aria-hidden="true"></span><span>${esc(j.message || 'The download failed.')}</span></p>` : ''}${asks ? `<div class="stack tight" role="group" aria-label="Update ${esc(x.title || x.id)}?"><p class="flush">${esc((conflict && j.message) || `${d.path} holds ${d.state === 'outdated' && d.marker ? 'revision ' + d.marker.bundle : 'files this library did not write'} and ${nSes(n)}.`)}</p><p class="small muted flush">Updating writes this revision’s files over the old ones and deletes nothing: the saved sessions, the environment and any file you added stay. Keeping it leaves the folder exactly as it is.</p><div class="row">${get(x, true, 'Update the files, keep the data', 'primary')}<button type="button" data-act="lib-keep" data-arg="${esc(x.id)}">Keep as it is</button></div></div>` : ''}</div>`; }).join('')}</div>`; };
  K.acts['lib-keep'] = (el) => { libKept.add(el.dataset.arg); if (K.rerender) K.rerender(); };
  B.libJob = (pid = proj.id) => { const {job, label} = B.libPlace(pid); if (!job) return '';
    if (job.status === 'running') return `<p class="flush" role="status">${K.lamp('run', job.stage === 'sending' ? `Sending to ${label}…` : 'Packing the files…')}</p>`;
    if (job.status === 'failed') return `<p class="note flush"><span class="lamp bad" aria-hidden="true"></span><span>Upload failed: ${esc(job.message || '')}</span></p>`;
    return job.message ? `<p class="flush">${K.lamp('live', job.message)}</p>${B.libLeft(job.withheld) ? `<p class="small muted flush">${esc(B.libLeft(job.withheld))}</p>` : ''}` : ''; };
  D['library-upload'] = () => { const title = 'Upload this experiment', what = 'Sends a copy of this experiment’s folder to your account in the library.', {at, label, again, can, job} = B.libPlace(), offer = fx.library.upload || {};
    const why = { local: `Not in your library on ${label}. Upload it to keep it in your account and publish it from there.`, library: `A private copy in your account on ${label}: only you can see it. Publish it to the marketplace from the platform.`,
      shared: `In your account on ${label}, shared with the people you chose. A new upload updates your copy; publish it on ${label} to update the listing.`, published: `On the marketplace of ${label}: everyone there can find it. A new upload updates your copy; publish it on ${label} to update the listing.`}[at && at.state] || '';
    const head = `${at ? `<p class="flush"><span class="tag">${esc(PLACE[at.state] || at.state)}</span>${at.version ? ` <span class="num">v${esc(at.version)}</span>` : ''}${at.link ? ` <a href="${esc(at.link)}" target="_blank" rel="noopener noreferrer">${at.state === 'published' ? 'Open the listing' : 'Open on the platform'}</a>` : ''}</p>` : ''}${why ? `<p class="muted flush">${esc(why)}</p>` : ''}${B.libJob()}`;
    if (job && job.status === 'running') return {title, what, small: true, body: `<div class="stack tight">${head}</div>`, right: [cancel('Close')]};
    if (!can) return {title, what, small: true, body: `<div class="stack tight">${head}<p class="flush">${esc(!offer.available ? offer.reason || 'Not available with this library.' : !at ? 'The library has not said where this experiment is yet. Refresh the library and try again.' : `This copy was downloaded from ${label}, not uploaded from here, so it cannot be uploaded from this dashboard.`)}</p></div>`, right: [cancel('Close')]};
    const q = (u) => K.need(`/api/library/upload?project=${encodeURIComponent(proj.id)}&uncommitted=${u}`), last = q(0);
    if (!last) return {waits: true, title, what, small: true, body: `<div class="stack tight">${head}${K.loading('Reading the folder…')}</div>`, right: [cancel('Close')]};
    if (last.error) return {title, what, small: true, body: `<div class="stack tight">${head}<div class="banner bad" role="alert"><span class="lamp bad" aria-hidden="true"></span><div>${K.err(last.error)}</div></div></div>`, right: [cancel('Close')]};
    const n = last.changes || 0, tree = n ? q(1) : null, sha = String(last.commit || '').slice(0, 7), big = (x) => (x && x.tooLarge ? ` Too large to upload: the platform takes at most ${Math.round(x.maxBytes / 1e6)} MB.` : '');
    if (n && !tree) return {waits: true, title, what, small: true, body: `<div class="stack tight">${head}${K.loading('Reading the folder…')}</div>`, right: [cancel('Close')]};
    const line = (x, name) => (x.error ? esc(x.error) : `${esc(name)}: ${B.libSize(x.files, x.bytes)}.${B.libLeft(x.withheld) ? ' ' + esc(B.libLeft(x.withheld)) : ''}${big(x)}`);
    const opt = (v, text, x, on) => `<label class="libopt"><input type="radio" name="lib-what" value="${v}"${on ? ' checked' : ''}${x.error || x.tooLarge ? ' disabled' : ''}><span><b>${esc(text)}</b><span class="small muted">${line(x, v === '1' ? `Commit ${sha} with uncommitted changes` : `Commit ${sha}`)}</span></span></label>`;
    const body = n ? `<p class="flush">${n} file${n === 1 ? '' : 's'} changed since the last commit${(last.changed || []).length ? `: <span class="mono small wrapany">${esc(last.changed.slice(0, 5).join(', '))}${n > 5 ? '…' : ''}</span>` : ''}.</p><div class="stack tight" role="radiogroup" aria-label="What to upload">${opt('0', `Last commit (${sha})`, last, !last.tooLarge)}${opt('1', 'Include uncommitted changes', tree, !!last.tooLarge && !tree.tooLarge && !tree.error)}</div>`
      : `<p class="flush">${line(last, last.kind === 'folder' ? 'The folder’s files' : `Commit ${sha}`)}</p>`;
    const blocked = n ? (last.tooLarge && (tree.tooLarge || tree.error)) : last.tooLarge;
    return {title, what, small: true, body: `<div class="stack tight">${head}${body}<p class="small muted flush">${again ? 'Adds a version to the same listing.' : 'A private listing only you can see.'}</p></div>`, right: [cancel()], primary: blocked ? '' : done(again ? 'Upload a new version' : 'Upload to my account', 'Upload to the library started', 'primary', 'library-upload')}; };

  /* ---- Rigs and servers ---- */
  D['rig-add'] = () => { const all = fx.rig_templates.templates || [], bad = all.filter((t) => t.error), ok = all.filter((t) => !t.error), T = ok.length ? ok : [{id: '', name: 'new-rig', label: 'Empty rig config', summary: 'Nothing set', real_data: false}];
    const f = form('add', [{title: '', cols: 1, fields: [
      {path: 'from', label: 'Preset', type: 'enum', def: T[0].id, options: T.map((t) => [t.id, t.label, `${t.summary || t.name} · ${t.real_data ? 'real data' : 'rehearsal data only'}${t.kind === 'experiment' ? ' · this experiment’s own' : ''}${t.extends ? ` · written out over alhazen/${t.extends}` : ''}${(t.events || []).length ? ` · its event lines (${t.events.join(', ')}) are left out and chosen per session` : ''}`]), onChange: (v) => { v.name = T.find((t) => t.id === v.from).name; }},
      {path: 'name', label: 'Name of the new rig config', type: 'text', mono: true, required: true, free: true, pattern: '^[a-z0-9][a-z0-9_-]*$', rule: 'Lower-case letters, digits, “-” and “_”, starting with a letter or digit.', check: (v) => (K.rigs.some((r) => r.name === v) ? `A rig config named “${v}” is already on this machine.` : '')},
      {path: 'default', label: 'Use it by default for new runs', type: 'bool', def: false}]}], {from: T[0].id, name: T[0].name, default: false});
    return simple(f, {title: 'Add a rig config from a preset', what: 'Copies a preset rig file onto this machine, where you can edit and measure it.', body: U.fields(f) + bad.map((t) => `<p class="fhint" data-notoffered>Not offered: ${esc(t.label || t.name || t.id)}, which cannot be read (${esc(t.error)}).</p>`).join(''), right: [cancel()], primary: done('Add rig config', 'Rig config added', 'primary', 'rig-add')}); };
  /* One table of a session, whole (as far as the backend reads it), and one of its text records. */
  D.table = (arg) => { const [id, kind] = String(arg).split('|'), s = K.session(id), t = s && B.table(s, kind), d = s && K.dataDetail(s), file = d && d.tables ? d.tables.find((x) => x.kind === kind) : null;
    return {waits: true, title: `${kind} · ${s ? s.name : ''}`, what: 'The saved table of this session, as it is on disk.', wide: true,
      body: !t ? '<p class="muted">Reading the table…</p>' : t.error ? `<div class="muted">${K.err(t.error)}</div>` : `<div class="tablewrap tall"><table class="tbl data"><caption class="sr">${esc(kind)} table</caption><thead><tr>${t.columns.map((c) => `<th>${esc(c)}</th>`).join('')}</tr></thead><tbody>${t.rows.map((r) => `<tr>${t.columns.map((c, i) => { const v = Array.isArray(r) ? r[i] : r[c]; return `<td class="num">${esc(v == null ? '' : typeof v === 'object' ? JSON.stringify(v) : String(v))}</td>`; }).join('')}</tr>`).join('')}</tbody></table></div><p class="small muted">${t.rows.length} of ${t.total} rows, ${t.columns.length} columns.${t.capped ? ` Only the first ${t.limit} rows were read; the file holds them all.` : ''}${(t.problems || []).map((x) => ' ' + esc(x.message || x)).join('')}</p>`,
      left: file ? [`<a class="key" href="${esc(K.fileUrl(s, file.name, true))}" download>Download the file</a>`] : [], right: [cancel('Close')]}; };
  /* A .json file reads better indented; one that is not valid JSON is shown as written, and said to be. */
  B.fileText = (name, t) => { let text = t.text || '', broken = '';
    if (/\.json$/.test(name) && !t.truncated) { try { text = JSON.stringify(JSON.parse(text), null, 2); } catch (e) { if (!e || e.name !== 'SyntaxError') throw e; broken = `<p class="small muted" data-broken>${esc(name)} is not valid JSON (${esc(e.message)}); shown as written.</p>`; } }
    return `<pre class="console tall" tabindex="0">${esc(text)}</pre>${broken}`; };
  D.text = (arg) => { const [id, name] = String(arg).split(/\|(.*)/), s = K.session(id), t = s && K.need(`/api/data/text?${K.runQuery(s)}&name=${encodeURIComponent(name)}`);
    return {waits: true, title: name, what: `A record of ${s ? s.name : 'the session'}, as it is on disk.`, wide: true,
      body: !t ? '<p class="muted">Reading the file…</p>' : t.error ? `<div class="muted">${K.err(t.error)}</div>` : `${B.fileText(name, t)}${t.truncated ? `<p class="small muted">Only the ${name === 'session.log' ? 'end' : 'start'} of the file is shown.</p>` : ''}`,
      left: s ? [`<a class="key" href="${esc(K.fileUrl(s, name, true))}" download>Download the file</a>`] : [], right: [cancel('Close')]}; };
  D['launch-text'] = (arg) => { const [id, name] = String(arg).split(/\|(.*)/), s = K.session(id), t = s && K.need(`/api/manage/launch-text?project=${encodeURIComponent(proj.id)}&run=${encodeURIComponent(s.launch)}&name=${encodeURIComponent(name)}`);
    return {waits: true, title: name, what: `What the dashboard kept of ${s ? s.name : 'the launch'}, as it is on disk.`, wide: true,
      body: !t ? '<p class="muted">Reading the file…</p>' : t.error ? `<div class="muted">${K.err(t.error)}</div>` : `${B.fileText(name, t)}${t.truncated ? `<p class="small muted">Only the ${t.tail ? 'end' : 'start'} of the file is shown (${K.size(t.size)} in all).</p>` : ''}`,
      right: [cancel('Close')]}; };
  /* The config's file as written, comments and all (v3.10.0's "Edit as YAML"): Save sends the text itself, so nothing in it is rewritten. */
  D['rig-file'] = (name) => { const r = K.rig(name);
    const f = form('rigfile', [{title: '', cols: 1, fields: [{path: 'text', label: String(r.file || 'The file').split(/[\\/]/).pop(), type: 'area', mono: true, rows: 22, required: true, free: true, wide: true}]}], {text: r.text || ''});
    return simple(f, {title: `The file of rig config “${r.name}”`, what: 'The YAML file as it is written, with its comments. Check reads it as Save would; Save writes this text as it stands.', right: [cancel(), done('Check', '', '', 'rig-file-check', r.id)], primary: done('Save the file', `Rig config “${r.name}” saved`, 'primary', 'rig-file-save', r.id)}); };
  D['rig-rename'] = (name) => { const r = K.rig(name);
    const f = form('ren', [{title: '', cols: 1, fields: [{path: 'name', label: 'New name', type: 'text', mono: true, required: true, free: true, pattern: '^[a-z0-9][a-z0-9_-]*$', rule: 'Lower-case letters, digits, “-” and “_”, starting with a letter or digit.', check: (v) => (v !== r.name && K.rigs.some((x) => x.name === v) ? `A rig config named “${v}” is already on this machine.` : '')}]}], {name: r.name});
    return simple(f, {title: `Rename the rig config “${r.name}”`, what: `rig-${r.name}.yaml and its gamma and reward files are renamed with it, and PsychoPy’s monitor of the same name follows. Sessions already run keep the old name in their records.`, small: true, right: [cancel()], primary: done('Rename', 'Rig config renamed', 'primary', 'rig-rename', r.id)}); };
  /* A rig config's saves and the earlier versions kept beside it (GET /api/machine-rigs/history); View reads one (…/version). */
  D['rig-history'] = (name) => { const r = K.rig(name), h = !r.id ? {error: 'This machine has no rig config yet. Add one in Settings, Rigs.'} : K.need(`/api/machine-rigs/history?id=${encodeURIComponent(r.id)}`);
    const title = `History of “${r.name}”`, what = 'Every save of this rig config on this machine and the earlier versions kept, newest first.';
    if (!h) return {waits: true, title, what, body: '<p class="muted">Reading the history…</p>', right: [cancel('Close')]};
    if (h.error) return {title, what, body: `<div class="banner bad" role="alert"><span class="lamp bad" aria-hidden="true"></span><div>${K.err(h.error)}</div></div>`, right: [cancel('Close')]};
    const newest = (a, b) => String(b.at || '').localeCompare(String(a.at || '')), saves = (h.saves || []).slice().sort(newest), vers = (h.versions || []).slice().sort(newest);
    return {title, what, wide: true, body: `<p class="small muted flush">Revision ${r.revision ?? '–'} · <span class="mono wrapany">${esc(r.file || '')}</span></p>
      <div class="tablewrap"><table class="tbl"><caption class="sr">Saves</caption><thead><tr><th>Saved</th><th>From</th><th>What changed</th></tr></thead><tbody>${saves.map((x) => `<tr><td>${K.date(x.at)}, ${K.time(x.at)}</td><td>${esc(x.by || '–')}</td><td class="wrapany">${esc((x.changes || []).join(', ') || (x.created ? 'Created' : '–'))}</td></tr>`).join('') || '<tr><td colspan="3" class="muted">No save recorded yet.</td></tr>'}</tbody></table></div>
      <h3>Earlier versions</h3>${vers.length ? `<div class="tablewrap"><table class="tbl"><caption class="sr">Earlier versions</caption><thead><tr><th>As it was on</th><th>Size</th><th><span class="sr">Actions</span></th></tr></thead><tbody>${vers.map((v) => `<tr><td>${K.date(v.at)}, ${K.time(v.at)}</td><td class="num">${esc(String(v.size))} B</td><td><button type="button" data-act="open" data-name="rig-version" data-arg="${esc(r.name + '|' + v.file)}">View</button></td></tr>`).join('')}</tbody></table></div>` : '<p class="muted">No earlier version is kept yet.</p>'}`, right: [cancel('Close')]}; };
  D['rig-version'] = (arg) => { const [name, file] = String(arg).split(/\|(.*)/), r = K.rig(name), v = !r.id || !file ? {error: 'No earlier version of a rig config was named.'} : K.need(`/api/machine-rigs/version?id=${encodeURIComponent(r.id)}&file=${encodeURIComponent(file)}`);
    const title = `“${r.name}” as it was`, what = 'An earlier version of this rig config, read only.', back = `<button type="button" data-act="open" data-name="rig-history" data-arg="${esc(r.name)}">Back to the history</button>`;
    if (!v) return {waits: true, title, what, body: '<p class="muted">Reading the version…</p>', right: [back, cancel('Close')]};
    return {title, what, wide: true, body: v.error ? `<div class="banner bad" role="alert"><span class="lamp bad" aria-hidden="true"></span><div>${K.err(v.error)}</div></div>` : `<pre class="console tall" tabindex="0">${esc(v.text)}</pre>`, right: [back, cancel('Close')]}; };
  D['machine-name'] = () => { const m = fx.rig_configs.machine || {};
    const f = form('mac', [{title: '', cols: 1, fields: [{path: 'name', label: 'Name of this machine', type: 'text', required: true, free: true, maxlength: 60, hint: `The computer calls itself ${esc(m.computer || 'this computer')}.`}]}], {name: m.label || ''});
    return simple(f, {title: 'Name this machine', what: 'Changes the name rig configs and sessions carry for this machine.', small: true, right: [cancel()], primary: done('Save name', 'Machine named', 'primary', 'machine-name')}); };
  const folderList = () => [...new Set((fx.servers.servers || []).map((s) => s.localPath).filter(Boolean))].map((p) => [p, p, 'Used by a saved server']);
  D.server = (id) => { const serverFolders = folderList(), s = (fx.servers.servers || []).find((x) => x.id === id) || {}, isP = (...p) => (v) => p.includes(v.protocol), cred = fx.servers.credentials || {};
    const f = form('srv', [{title: '', fields: [
      {path: 'name', label: 'Name', type: 'text', required: true, free: true, wide: true, pattern: '^[A-Za-z0-9][A-Za-z0-9 ._-]{0,39}$', rule: 'Up to 40 letters, digits, spaces, “.”, “_” or “-”, starting with a letter or digit.', hint: '<span data-upname></span>', placeholder: 'e.g. Lab archive…'},
      {path: 'protocol', label: 'Protocol', type: 'enum', def: 'sftp', wide: true, options: O.protocols.options}]},
    {title: 'Where', when: isP('sftp', 'rsync'), fields: [
      {path: 'host', label: 'Host', type: 'text', mono: true, required: true, free: true, pattern: '^[A-Za-z0-9][A-Za-z0-9.-]{0,252}$', rule: 'The host must be a host name, such as archive.example.org.', placeholder: 'e.g. archive.example.org…'},
      {path: 'port', label: 'Port', type: 'int', def: 22, min: 1, max: 65535, rule: 'The port is a number from 1 to 65535.'},
      {path: 'username', label: 'Login user', type: 'text', mono: true, required: true, free: true, pattern: '^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$', rule: 'The login user may hold only letters, digits, “.”, “_” and “-”.', placeholder: 'e.g. alice…'},
      {path: 'basePath', label: 'Remote base path', type: 'text', mono: true, free: true, hint: 'Each experiment gets a folder of its own name here.', placeholder: '/path/to/remote/data…'}]},
    {title: 'Where', id: 'where-local', when: isP('local'), fields: [{path: 'localPath', label: 'Folder on this machine', type: 'path', required: true, wide: true, options: serverFolders}]},
    {title: 'Login', when: isP('sftp'), note: cred.available ? 'Saved encrypted on this machine.' : esc(cred.message),
      /* A saved credential is never sent back: said, with the way to remove it (v3.10.0's Clear). */
      html: [['hasPassword', 'password', 'password'], ['hasPassphrase', 'passphrase', 'key passphrase'], ['hasPrivateKey', 'privateKey', 'private key']].filter((x) => s[x[0]]).map(([, k, what]) => `<label class="check small" data-saved="${k}"><input type="checkbox" name="clear-${k}"><span>A ${what} is saved. Leave its field empty to keep it; tick to remove it when you save.</span></label>`).join(''), fields: [
      {path: 'password', label: 'Password', type: 'text', secret: true, free: true, hint: 'Optional.'},
      {path: 'passphrase', label: 'Key passphrase', type: 'text', secret: true, free: true, hint: 'Only if the key has one.'},
      {path: 'privateKey', label: 'Private key', type: 'area', mono: true, free: true, wide: true, rows: 3, hint: 'Optional: paste the key file’s text.', placeholder: '-----BEGIN OPENSSH PRIVATE KEY-----'}]},
    {title: 'Login', id: 'login-rsync', when: isP('rsync'), note: 'rsync rides an SSH connection you open in a terminal, with your own SSH keys; nothing is saved here.', html: B.openCommand(s), fields: []}],
    {name: s.name || '', protocol: s.protocol || 'sftp', host: s.host || '', port: s.port || 22, username: s.username || '', basePath: s.basePath || '', localPath: s.localPath || (serverFolders[0] || [''])[0], password: '', passphrase: '', privateKey: ''});
    /* The line naming the Data page's key appears once there is a name to put in it. */
    f.onSync = (root, fm) => { const n = root.querySelector('[data-upname]'); if (n) { const nm = (fm.values.name || '').trim(); n.textContent = nm ? `The Data page will offer “Upload to ${nm}”.` : ''; n.parentElement.hidden = !nm; } };
    return simple(f, {title: id ? `Edit the server “${s.name}”` : 'Add an upload server', what: 'Changes where the Data page can upload sessions to.', left: [id ? say('Test connection', '', '', 'server-test', id) : '<button type="button" disabled title="Save the server first, then test it.">Test connection</button>'], right: [cancel()], primary: done(id ? 'Save server' : 'Add server', 'Server saved', 'primary', 'server-save', id)}); };

  /* ---- Data ---- */
  const TABLES = [['trials', 'Trials', 'One row per trial.'], ['events', 'Events', 'One row per event.'], ['frames', 'Frames', 'One row per frame.']];
  /* A session that saved no trials table (stopped before its first trial) has nothing to pool. */
  D.pool = () => { const withData = K.sessions.filter((s) => s.hasData && !s.noTable);
    const f = form('pool', [{title: '', fields: [{path: 'kind', label: 'Table', type: 'enum', def: 'trials', seg: true, options: TABLES.map((t) => t.slice(0, 2))}, {path: 'sessions', label: 'Sessions', type: 'multi', def: withData.map((s) => s.id), none: 'No session', options: withData.map((s) => [s.id, `${s.name} · ${s.modeLabel} · ${s.trials} ${s.trials === 1 ? 'trial' : 'trials'}`]), check: (v) => ((v || []).length ? '' : 'Choose at least one session.')}]}], {kind: 'trials', sessions: withData.map((s) => s.id)},
      {onSync: (root, fm) => { const n = root.querySelector('[data-pool]'); if (n && n.dataset.kind !== fm.values.kind) { n.dataset.kind = fm.values.kind; n.innerHTML = B.tablePreview(fm.values.kind, 8, withData[0]); K.refresh(); } }});
    return {title: 'Load and pool tables', what: 'Joins one table of several sessions into one file; nothing is changed on disk.', wide: true, reset: true, body: `${U.fields(f)}<section class="d5-sec"><h3>Preview</h3><div data-pool></div></section>`, ready: (d) => U.bind(d, f), right: [cancel('Close')], primary: done('Download pooled CSV', 'Pooled table downloaded', 'primary', 'pool-download')}; };
  /* Ask AI: the conversation lives while the page does; each question goes to POST /api/ai/chat with what is on screen. */
  const chat = {messages: [], pending: false, error: ''};
  // Where a server uploads to, which credentials are saved (never their text) and when it last changed.
  B.serverFacts = (s) => { const port = Number(s.port) && Number(s.port) !== 22 ? `:${s.port}` : '';
    const to = s.protocol === 'local' ? (s.localPath || '—') : `${s.username || ''}${s.username ? '@' : ''}${s.host || ''}${port}:${s.basePath || ''}`;
    const saved = [s.hasPassword ? 'password' : '', s.hasPrivateKey ? (s.hasPassphrase ? 'private key with passphrase' : 'private key') : ''].filter(Boolean);
    const cred = s.protocol === 'local' ? 'None needed' : s.secretProblem ? s.secretProblem : s.protocol === 'rsync' ? 'Your SSH keys or the connection you open in a terminal' : saved.length ? `Saved: ${saved.join(', ')}` : 'None saved: the host asks when you connect';
    return {to, line: `Credentials: ${cred}${s.updated ? ` · Last changed ${when(s.updated)}${s.updatedBy ? ` from ${s.updatedBy}` : ''}` : ''}`}; };
  // An answer as blocks: fenced code, bullet and numbered lists, headings, paragraphs. The text is escaped first.
  B.aiReply = (text) => { const inl = (t) => esc(t).replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>').replace(/`([^`]+)`/g, '<span class="mono">$1</span>');
    const L = String(text || '').split('\n'), out = [], ul = /^\s*[-*] /, ol = /^\s*\d+[.)] /, hd = /^#{1,3} /, fence = /^```/; let i = 0;
    const list = (re, tag) => { const li = []; while (i < L.length && re.test(L[i])) li.push(`<li>${inl(L[i++].replace(re, ''))}</li>`); out.push(`<${tag} class="wrapany">${li.join('')}</${tag}>`); };
    while (i < L.length) { const l = L[i];
      if (fence.test(l)) { const code = []; i++; while (i < L.length && !fence.test(L[i])) code.push(L[i++]); i++; out.push(`<pre class="console" tabindex="0">${esc(code.join('\n'))}</pre>`); }
      else if (ul.test(l)) list(ul, 'ul'); else if (ol.test(l)) list(ol, 'ol'); else if (!l.trim()) i++;
      else if (hd.test(l)) { out.push(`<p class="flush wrapany"><b>${inl(l.replace(hd, ''))}</b></p>`); i++; }
      else { const para = []; while (i < L.length && L[i].trim() && !fence.test(L[i]) && !ul.test(L[i]) && !ol.test(L[i]) && !hd.test(L[i])) para.push(L[i++]); out.push(`<p class="flush wrapany">${inl(para.join(' '))}</p>`); } }
    return `<div data-aimd>${out.join('')}</div>`; };
  const aiBody = () => `${chat.messages.map((m) => `<div class="well"><span class="label">${m.role === 'user' ? 'You' : 'AI'}</span>${m.role === 'user' ? `<p class="flush wrapany">${esc(m.text).replace(/\n/g, '<br>')}</p>` : B.aiReply(m.text)}${m.note ? `<p class="fhint">${esc(m.note)}</p>` : ''}</div>`).join('')}${chat.pending ? '<p class="muted" role="status">Waiting for the answer…</p>' : ''}${chat.error ? `<p class="note bad" role="alert">${esc(chat.error)}</p>` : ''}`;
  D.ai = () => { const ok = !!fx.ai.available;
    return {title: 'Ask AI', what: 'Asks a question about this experiment or a session; nothing is changed.', body: `${ok ? '' : `<div class="banner"><span class="lamp off" aria-hidden="true"></span><div><b>Ask AI is not available.</b> ${esc(fx.ai.reason || '')}</div></div>`}<div class="stack tight" data-ai-log aria-live="polite">${aiBody()}</div><label class="f"><span>Question</span><textarea name="ai-q" rows="4"${ok ? '' : ' disabled'} placeholder="Ask about this experiment or a session…"></textarea></label>`,
      /* It draws its own conversation: a redraw nobody asked for leaves it, and the question being typed, as they are. */
      stands: true, left: ok ? [`<button type="button" data-act="ai-new"${chat.messages.length ? '' : ' hidden'}>New conversation</button>`] : [], right: [cancel('Close')], primary: `<button type="button" class="primary" data-act="ai-ask"${ok ? '' : ' disabled'}>Ask</button>`}; };
  K.acts['ai-new'] = () => { chat.messages = []; chat.error = ''; K.open('ai'); };
  K.acts['ai-ask'] = async (el) => { const d = el.closest('dialog'), q = d.querySelector('[name=ai-q]'), text = q.value.trim(), log = () => { const n = document.querySelector('dialog[open] [data-ai-log]'); if (n) { const fresh = n.closest('dialog').querySelector('[data-act="ai-new"]'); if (fresh) fresh.hidden = !chat.messages.length; n.innerHTML = aiBody(); n.lastElementChild && n.lastElementChild.scrollIntoView({block: 'nearest'}); } };
    if (!text || chat.pending) { q.focus(); return; }
    q.value = ''; chat.messages.push({role: 'user', text}); chat.pending = true; chat.error = ''; log(); el.disabled = true;
    try { const ctx = {page: location.hash.slice(2).split('?')[0] || 'setup', surface: 'dashboard', experiment: proj.title}; if (window.S4 && window.S4.run.state === 'running') ctx.sessionRunning = true;
      const r = await window.Boot.api('/api/ai/chat', {messages: chat.messages.map((m) => ({role: m.role, text: m.text})), context: ctx});
      chat.messages.push({role: 'assistant', text: r.text || '', note: r.truncated ? 'The answer was cut short by the model’s output limit.' : r.refused ? 'The provider declined to answer this.' : ''}); }
    catch (e) { chat.error = e.message || String(e); }
    chat.pending = false; log(); if (el.isConnected) el.disabled = false; };

  /* ---- Popovers: the estimate and the environment, anchored to their keys ---- */
  const POPS = {'r4-estimate': ['estimate', 'Estimated duration', () => B.estimate()], 'r4-env': ['env', 'Environment and PsychoPy', () => B.checks()]};
  document.addEventListener('click', (e) => {
    const b = e.target.closest('[data-act=open]'); const p = b && POPS[b.dataset.name]; if (!p) return;
    e.preventDefault(); e.stopPropagation();
    const el = document.createElement('div'); el.dataset.temp = '1'; el.innerHTML = `<h3>${p[1]}</h3>${p[2]()}`;
    b.setAttribute('aria-haspopup', 'dialog'); U.popover(b, el, p[0]);
  }, true);
  const oldRestore = U.restore;
  U.restore = (got) => { oldRestore(got); const p = Object.values(POPS).find((x) => x[0] === got.menu); if (p) { const b = document.querySelector(`[data-name="${Object.keys(POPS).find((k) => POPS[k] === p)}"]`); if (b) b.click(); } };

  /* ---- Lists: one toolbar (find, selects, Sort by, Filters) and a menu per row ---- */
  const SORTS = [['started:desc', 'Newest first'], ['started:asc', 'Oldest first'], ['trials:desc', 'Most trials'], ['subject:asc', 'Subject']];
  const toolbar = (id, o) => `<div class="tools5" data-filters="${id}" role="group" aria-label="${esc(o.label)}">
    ${o.find ? `<label class="f find"><span>Find</span><input type="search" data-f="q" name="q-${id}" autocomplete="off" placeholder="${esc(o.find)}"></label>` : ''}
    ${o.mode ? `<label class="f"><span>Mode</span><select data-f="mode" name="f-mode">${K.opts([['', 'All modes']].concat(K.modes.map((m) => [m.id, m.label])), '')}</select></label>` : ''}
    ${o.subject ? `<label class="f"><span>Subject</span><select data-f="subject" name="f-subject">${K.opts([['', 'All subjects']].concat(K.subjects.map((s) => [s.code, `sub-${s.code} · ${s.initials}`])), '')}</select></label>` : ''}
    ${o.sort ? `<select data-f="sort" name="f-sort-${id}" data-native hidden aria-hidden="true">${K.opts(SORTS, 'started:desc')}</select>${U.menuKey('sort', 'Sort by', SORTS.map(([v, t]) => `<button type="button" data-ctl="f-sort-${id}" data-val="${v}">${t}</button>`).join(''), {state: true})}` : ''}
    ${o.checks ? `${o.checks.map(([k, t]) => `<input type="checkbox" data-f="${k}" name="f-${k}-${id}" hidden aria-hidden="true">`).join('')}${U.menuKey('filters', 'Show only', o.checks.map(([k, t]) => `<button type="button" data-ctl="f-${k}-${id}">${t}</button>`).join(''), {state: true, none: o.none || 'Everything'})}` : ''}
    <span class="muted num count" data-count aria-live="polite"></span></div>`;
  const sessRow = (s) => `<tr ${B.rowData(s)}><td><a class="rowlink" href="${S4.rec(s)}">${esc(s.name)}</a></td><td class="num">${K.date(s.started)} ${K.time(s.started)}</td><td>${esc(s.modeLabel)}</td><td class="num">${s.trials}</td><td>${S4.runTag(s)}</td><td>${K.uploadTag(s)}</td>
    <td class="act5">${U.rowMenu('row-' + s.id, s.name, [['Open the session record', `href="${S4.rec(s)}"`]].concat(s.hasData ? [['Open its results', `href="#/results/${s.id}"`], ['Download trials (CSV)', `data-act="do" data-do="download-table" data-arg="${esc(s.id)}" data-kind="trials"`], s.upload ? ['Show the upload receipt', `href="${S4.rec(s)}"`] : (fx.servers.servers || []).length ? ['Upload this session', `data-act="do" data-do="upload" data-arg="${esc(s.id)}" data-msg="Upload started"`] : ['Add an upload server…', 'href="#/settings/servers"']] : [['Show the console', `href="${S4.rec(s)}"`]]))}</td></tr>`;
  const sessTable = (id, list, empty) => `<div class="tablewrap"><table class="tbl" id="${id}"><caption class="sr">Sessions</caption><thead><tr><th>Session</th><th>Started</th><th>Mode</th><th class="num">Trials</th><th>Status</th><th>Upload</th><th><span class="sr">More actions</span></th></tr></thead><tbody>${list.map(sessRow).join('')}</tbody></table></div><p class="muted" id="${id}-empty" hidden>${empty}</p>`;
  const P = S4.pages, panel = S4.panel, key = B.key;
  P.history = () => panel('Sessions', toolbar('hist', {label: 'Filter and sort sessions', mode: true, subject: true, sort: true, checks: [['failed', 'Failed or refused'], ['notup', 'Not uploaded']], none: 'All sessions'}) + sessTable('hist', K.sessions, 'No session matches these filters.')) + ((proj.ladders || []).length ? '<div data-mount="training"></div>' : '');
  /* ---- Data: the folders, the sessions in them, and their tables pooled in the page ---- */
  /* How many pooled rows are drawn at once; sorting and the row filter reach the rest. */
  const POOL_ROWS = 500;
  const pool = {checked: new Set(), kind: 'trials', table: null, sort: {column: -1, direction: 1}, filter: '', numeric: {}, busy: '', error: ''};
  /* Another experiment's sessions are not this one's: nothing checked or pooled is kept. */
  K.onOpen.push(() => { pool.checked.clear(); Object.assign(pool, {kind: 'trials', table: null, sort: {column: -1, direction: 1}, filter: '', numeric: {}, busy: '', error: ''}); });
  /* A cell as a number: empty is none, True and False are 1 and 0, anything that is not a plain decimal is not a number. */
  const parseCell = (text) => { const v = String(text ?? '').trim(); if (v === '') return null; if (v === 'True' || v === 'true') return 1; if (v === 'False' || v === 'false') return 0; return /^[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?$/.test(v) ? Number(v) : NaN; };
  /* A column sorts as numbers when every cell that holds something is one, and at least one does. */
  const numericColumn = (cells) => { let seen = false; for (const c of cells) { const v = parseCell(c); if (v === null) continue; if (Number.isNaN(v)) return false; seen = true; } return seen; };
  const poolRows = () => { const t = pool.table, needle = pool.filter.trim().toLowerCase(); let rows = needle ? t.rows.filter((r) => r.some((c) => c.toLowerCase().includes(needle))) : t.rows.slice();
    const {column, direction} = pool.sort; if (column >= 0) { const numeric = pool.numeric[t.columns[column]];
      rows = rows.sort((a, b) => { if (numeric) { const x = parseCell(a[column]), y = parseCell(b[column]); if (x === null || y === null) return (x === null) - (y === null); return (x - y) * direction; } return a[column].localeCompare(b[column], undefined, {numeric: true}) * direction; }); }
    return rows; };
  const nfmt = (n) => Number(n).toLocaleString('en');
  const poolBody = () => { const t = pool.table, rows = poolRows(), sorted = (i) => (pool.sort.column === i ? (pool.sort.direction > 0 ? 'ascending' : 'descending') : 'none');
    return {count: `${nfmt(rows.length)} of ${nfmt(t.rows.length)} rows`, note: rows.length > POOL_ROWS ? `The first ${POOL_ROWS} of these ${nfmt(rows.length)} rows are shown; sort or filter to bring others up.` : rows.length ? '' : 'No row matches the filter.',
      table: `<caption class="sr">The pooled ${esc(pool.kind)} table</caption><thead><tr>${t.columns.map((name, i) => `<th aria-sort="${sorted(i)}"${pool.numeric[name] ? ' class="num"' : ''}><button type="button" class="sort5" data-act="pool-sort" data-arg="${i}" title="Sort by ${esc(name)}${pool.numeric[name] ? ' (as numbers)' : ' (as text)'}">${esc(name)}${t.added.includes(name) ? ' <span class="tag">added</span>' : ''}<span aria-hidden="true">${pool.sort.column === i ? (pool.sort.direction > 0 ? ' ▲' : ' ▼') : ''}</span></button></th>`).join('')}</tr></thead><tbody>${rows.slice(0, POOL_ROWS).map((r) => `<tr>${r.map((c, i) => `<td${pool.numeric[t.columns[i]] ? ' class="num"' : ''}>${esc(c)}</td>`).join('')}</tr>`).join('')}</tbody>`}; };
  const poolPanel = () => { const t = pool.table;
    if (pool.busy) return `<p class="muted" role="status">${esc(pool.busy)}</p>`;
    if (pool.error) return `<p class="note bad" role="alert"><span class="lamp bad" aria-hidden="true"></span><span>${esc(pool.error)}</span></p>`;
    if (!t) return '<p class="muted">Check sessions above, choose a table and press Load and pool: the rows are shown here.</p>';
    const b = poolBody(), loaded = (f) => (f.loaded < f.rows ? `, ${f.loaded ? nfmt(f.loaded) : 'none'} loaded` : '');
    return `${t.problems.map((m) => `<p class="note bad"><span class="lamp bad" aria-hidden="true"></span><span>${esc(m)}</span></p>`).join('')}${t.capped ? `<p class="note bad"><span class="lamp bad" aria-hidden="true"></span><span>Only the first ${nfmt(t.rows.length)} of ${nfmt(t.total)} rows were loaded (the limit is ${nfmt(t.limit)}). Filters and sorting see those rows only.</span></p>` : ''}
      <div class="tools5"><label class="f find"><span>Filter rows</span><input type="search" name="pool-filter" data-pool-filter autocomplete="off" placeholder="Any cell contains…" value="${esc(pool.filter)}"></label><span class="muted num count" data-pool-count aria-live="polite">${b.count}</span>${say('Download pooled CSV', 'Pooled table downloaded', '', 'pool-csv')}</div>
      <details class="fold"><summary>${t.files.length} ${t.files.length === 1 ? 'file' : 'files'} pooled</summary><ul class="plain small mono">${t.files.map((f) => `<li>${esc(f.run)}: ${esc(f.name)} (${nfmt(f.rows)} ${f.rows === 1 ? 'row' : 'rows'}${loaded(f)})</li>`).join('')}</ul></details>
      <div class="tablewrap pool5-wrap" tabindex="0" role="region" aria-label="Pooled table"><table class="tbl pool5-table" data-pool-table>${b.table}</table></div><p class="muted small" data-pool-note>${esc(b.note)}</p>`; };
  const poolKey = () => { const n = pool.checked.size; return `<button type="button" class="primary" data-act="pool-load"${n ? '' : ' disabled'}>${n > 1 ? `Load and pool ${n} checked sessions` : n === 1 ? 'Load the checked session' : 'Check sessions to pool their tables'}</button>`; };
  const poolDraw = (rowsOnly) => { const host = document.querySelector('[data-pool5]'); if (!host) return;
    if (rowsOnly && pool.table && host.querySelector('[data-pool-table]')) { const b = poolBody(); host.querySelector('[data-pool-table]').innerHTML = b.table; host.querySelector('[data-pool-count]').textContent = b.count; host.querySelector('[data-pool-note]').textContent = b.note; }
    else host.innerHTML = poolPanel();
    const bar = document.querySelector('[data-pool-bar]'); if (bar) bar.innerHTML = poolKey();
    const none = document.querySelector('[data-act="pool-none"]'); if (none) none.disabled = !pool.checked.size; };
  const withTables = () => K.sessions.filter((s) => s.hasData);
  const poolLoad = async () => { const list = withTables().filter((s) => pool.checked.has(s.id)); if (!list.length) return;
    const by = {}; for (const s of list) (by[s.root] = by[s.root] || []).push(s.dataId);
    pool.busy = `Loading the ${pool.kind} table of ${list.length} ${list.length === 1 ? 'session' : 'sessions'}…`; pool.error = ''; poolDraw();
    try { const out = {columns: [], rows: [], files: [], added: [], problems: [], capped: false, total: 0, limit: 0}, parts = [];
      for (const [root, runs] of Object.entries(by)) parts.push(await window.Boot.api(`/api/data/table?project=${encodeURIComponent(proj.id)}&root=${encodeURIComponent(root)}&runs=${encodeURIComponent(runs.join(','))}&kind=${encodeURIComponent(pool.kind)}`));
      for (const t of parts) { for (const c of t.columns) if (!out.columns.includes(c)) out.columns.push(c); for (const c of t.added || []) if (!out.added.includes(c)) out.added.push(c); }
      for (const t of parts) { const at = out.columns.map((c) => t.columns.indexOf(c)); for (const r of t.rows) out.rows.push(at.map((i) => (i < 0 ? '' : String(r[i] ?? ''))));
        out.files.push(...(t.files || [])); out.problems.push(...(t.problems || [])); out.capped = out.capped || !!t.capped; out.total += t.total ?? t.rows.length; out.limit = Math.max(out.limit, t.limit || 0); }
      pool.table = out; pool.sort = {column: -1, direction: 1}; pool.filter = ''; pool.numeric = {}; out.columns.forEach((name, i) => { pool.numeric[name] = numericColumn(out.rows.map((r) => r[i])); });
    } catch (e) { pool.table = null; pool.error = `The ${pool.kind} table could not be loaded: ${e.message}`; }
    pool.busy = ''; poolDraw(); };
  K.acts['pool-load'] = () => { poolLoad(); };
  K.acts['pool-sort'] = (el) => { const i = Number(el.dataset.arg); pool.sort = pool.sort.column === i ? {column: i, direction: -pool.sort.direction} : {column: i, direction: 1}; poolDraw(true); const again = document.querySelector(`[data-act="pool-sort"][data-arg="${i}"]`); if (again) again.focus(); };
  K.acts['pool-all'] = () => { document.querySelectorAll('#dataruns [data-row]:not([hidden]) [data-pool-run]').forEach((c) => { c.checked = true; pool.checked.add(c.dataset.poolRun); }); poolDraw(true); };
  K.acts['pool-none'] = () => { pool.checked.clear(); document.querySelectorAll('[data-pool-run]').forEach((c) => { c.checked = false; }); poolDraw(true); };
  K.pool5 = pool;
  const rootLine = (id) => { const roots = fx.data_roots.roots || [], r = roots.find((x) => x.id === id); return r ? `${r.path} · written by ${(r.rigs || []).join(', ')}` : roots.map((x) => x.path).join(' · '); };
  document.addEventListener('change', (e) => { const t = e.target; if (!t || !t.dataset) return;
    if (t.dataset.poolRun != null) { if (t.checked) pool.checked.add(t.dataset.poolRun); else pool.checked.delete(t.dataset.poolRun); poolDraw(true); }
    else if (t.dataset.poolKind != null) pool.kind = t.value;
    else if (t.dataset.f === 'root') { const line = document.querySelector('[data-rootline]'); if (line) line.textContent = rootLine(t.value); } });
  document.addEventListener('input', (e) => { const t = e.target; if (t && t.dataset && t.dataset.poolFilter != null) { pool.filter = t.value; poolDraw(true); } });
  P.data = () => { const roots = fx.data_roots, have = withTables(), up = have.find((s) => !s.upload), lastUp = have.find((s) => s.upload), n = have.filter((s) => !s.upload).length, missing = roots.missing || [], list = roots.roots || [];
    for (const id of [...pool.checked]) if (!have.some((s) => s.id === id)) pool.checked.delete(id);
    const values = (of) => [...new Set(have.map(of).filter((v) => v !== ''))].sort(), pick = (f, label, every, opts) => `<label class="f"><span>${label}</span><select data-f="${f}" name="f-${f}-data">${K.opts([['', every]].concat(opts), '')}</select></label>`;
    const row = (s) => sessRow(s).replace('<td>', `<td class="chk5"><input type="checkbox" data-pool-run="${esc(s.id)}" name="pool-${esc(s.id)}" aria-label="Pool ${esc(s.name)}, ${esc(s.modeLabel)}, ${K.date(s.started)}"${pool.checked.has(s.id) ? ' checked' : ''}${s.noTable ? ' title="This session saved no trials table"' : ''}></td><td>`);
    return `${panel('Data folders and sessions', `<div class="stack">${(roots.problems || []).map((m) => `<p class="note bad"><span class="lamp bad" aria-hidden="true"></span><span>${esc(m)}</span></p>`).join('')}
      ${list.length ? `<div class="tools5" data-filters="dataruns" role="group" aria-label="Choose the data folder and filter its sessions">${pick('root', 'Data folder', `Every data folder (${list.length})`, list.map((r) => [r.id, `${r.name} · ${r.kind} · ${have.filter((x) => x.root === r.id).length} sessions`]))}
        ${pick('version', 'Version', 'Every version', values((s) => (s.data ? s.data.version ?? 'pre-2.0' : '')).map((v) => [v, v]))}${pick('subject', 'Subject', 'Every subject', values((s) => s.subject || '').map((v) => [v, `sub-${v}`]))}${pick('task', 'Task', 'Every task', values((s) => (s.data ? s.data.task ?? '—' : '')).map((v) => [v, v]))}
        <label class="f find"><span>Find</span><input type="search" data-f="q" name="q-dataruns" autocomplete="off" placeholder="Subject, mode, date…"></label>
        <select data-f="sort" name="f-sort-dataruns" data-native hidden aria-hidden="true">${K.opts(SORTS, 'started:desc')}</select>${U.menuKey('sort', 'Sort by', SORTS.map(([v, t]) => `<button type="button" data-ctl="f-sort-dataruns" data-val="${v}">${t}</button>`).join(''), {state: true})}
        <input type="checkbox" data-f="notup" name="f-notup-dataruns" hidden aria-hidden="true">${U.menuKey('filters', 'Show only', '<button type="button" data-ctl="f-notup-dataruns">Not uploaded</button>', {state: true, none: 'All sessions'})}
        <span class="muted num count" data-count aria-live="polite"></span></div><p class="mono small wrapany flush" data-rootline>${esc(rootLine(''))}</p>` : '<p class="muted">None of this experiment’s data folders exists yet: no session has been saved with its rigs. Run one, then come back.</p>'}
      ${missing.length ? `<details class="fold"><summary>${missing.length} more data ${missing.length === 1 ? 'folder' : 'folders'} not created yet</summary><ul class="plain small">${missing.map((r) => `<li><span class="mono wrapany">${esc(r.path)}</span> (${esc(r.kind)}; rigs ${esc((r.rigs || []).join(', '))})</li>`).join('')}</ul></details>` : ''}
      ${list.length ? `<div class="tablewrap"><table class="tbl" id="dataruns"><caption class="sr">Sessions with data</caption><thead><tr><th><span class="sr">Pool</span></th><th>Session</th><th>Started</th><th>Mode</th><th class="num">Trials</th><th>Status</th><th>Upload</th><th><span class="sr">More actions</span></th></tr></thead><tbody>${have.map(row).join('')}</tbody></table></div><p class="muted" id="dataruns-empty" hidden>No session matches.</p>
      <div class="row"><button type="button" data-act="pool-all">Select all shown</button><button type="button" data-act="pool-none"${pool.checked.size ? '' : ' disabled'}>Select none</button><label class="f"><span class="sr">Table to load</span><select data-pool-kind name="pool-kind">${K.opts(TABLES.map((t) => [t[0], `${t[1]} table`]), pool.kind)}</select></label><span data-pool-bar>${poolKey()}</span>${key('Download pooled CSV…', 'pool')}${n ? say('Upload all not uploaded', '', '', 'upload-all') : ''}</div>${n ? B.uploadJob() : ''}` : ''}</div>`)}
      ${list.length ? panel('Pooled table', `<div class="stack" data-pool5>${poolPanel()}</div>`) : ''}
      ${up || lastUp ? `<div class="g12">${up ? `<div class="c6">${panel(`Upload to a server · ${esc(up.name)}`, B.sessionUpload(up))}</div>` : ''}${lastUp ? `<div class="c6">${panel(`Receipts · ${esc(lastUp.name)}`, B.sessionUpload(lastUp))}</div>` : ''}</div>` : ''}`; };
  const assigned = K.assigned, shelved = (edit, rid) => ((edit === 'subject' ? K.subjects : K.experimenters).find((x) => x.id === rid) || {}).status === 'archived';
  const peopleRow = (id, label, cells, edit, arg, rid) => `<tr>${cells}<td class="act5">${U.rowMenu(id, label, [['Edit…', `data-act="open" data-name="${edit}" data-arg="${esc(arg)}"`]].concat(edit === 'experimenter' ? [assigned(rid) ? ['Remove from this experiment', `data-act="do" data-do="unassign" data-arg="${esc(rid)}" data-msg="${esc(label)} removed from this experiment"`] : ['Assign to this experiment', `data-act="do" data-do="assign" data-arg="${esc(rid)}" data-msg="${esc(label)} assigned to this experiment"`]] : [], [[shelved(edit, rid) ? 'Restore' : 'Archive', `data-act="do" data-do="archive-${edit}" data-arg="${esc(rid)}" data-msg="${esc(label)} ${shelved(edit, rid) ? 'restored' : 'archived'}"`]]))}</td></tr>`;
  P.general = () => `<div class="g12 general-grid"><div class="c7 stack">${panel('About this experiment', B.descNotes())}
      ${panel('Subjects', `<div class="stack">${B.exportBehind()}<div class="row">${key('Add a subject…', 'subject', '')}${U.menuKey('subjects-file', 'Subjects file', `<button type="button" data-act="open" data-name="import-csv">Import from a file…</button><button type="button" data-act="open" data-name="readback">Read back the edited file…</button><button type="button" data-act="do" data-do="people-export" data-msg="CSV copies written">Export the CSV copies</button>`)}</div>
        <div class="tablewrap"><table class="tbl"><caption class="sr">Subjects</caption><thead><tr><th>Subject</th><th>Initials</th><th class="num">Age</th><th>Sex</th>${K.subjects.some((s) => (s.extra || []).length) ? '<th>Other columns</th>' : ''}<th class="num">Sessions</th><th><span class="sr">More actions</span></th></tr></thead><tbody>${K.subjects.map((s) => peopleRow('sub-' + s.code, 'sub-' + s.code, `<td class="mono"><b>sub-${esc(s.code)}</b>${s.status === 'archived' ? ' <span class="tag">Archived</span>' : ''}</td><td>${esc(s.initials)}</td><td class="num">${s.age ?? '–'}</td><td>${esc(s.sex ? sexLabel(s.sex) : 'Not recorded')}</td>${K.subjects.some((x) => (x.extra || []).length) ? `<td class="small wrapany">${esc((s.extra || []).map(([k, v]) => `${k}: ${v === null ? '∅' : v}`).join(' · ') || '–')}</td>` : ''}<td class="num">${K.sessions.filter((x) => x.subject === s.code).length}</td>`, 'subject', s.code, s.id)).join('')}</tbody></table></div></div>`)}
      ${panel('Experimenters', `<div class="stack"><div class="row">${key('Add an experimenter…', 'experimenter', '')}${U.menuKey('experimenters-file', 'Experimenters file', `<button type="button" data-act="open" data-name="import-csv" data-arg="experimenters">Import from a file…</button><button type="button" data-act="do" data-do="csv-copy" data-arg="experimenters">Read back the edited file…</button><button type="button" data-act="do" data-do="people-export" data-msg="CSV copies written">Export the CSV copies</button>`)}</div><div class="tablewrap"><table class="tbl"><caption class="sr">Experimenters</caption><thead><tr><th>Name</th><th>Initials</th><th class="num">Sessions</th><th><span class="sr">More actions</span></th></tr></thead><tbody>${K.experimenters.map((e, i) => peopleRow('exp-' + i, e.name, `<td><b>${esc(e.name)}</b>${e.status === 'archived' ? ' <span class="tag">Archived</span>' : assigned(e.id) ? '' : ' <span class="tag">Not on this experiment</span>'}</td><td>${esc(e.initials)}</td><td class="num">${K.sessions.filter((x) => x.experimenter === e.name).length}</td>`, 'experimenter', e.name, e.id)).join('')}</tbody></table></div></div>`)}</div>
    <div class="c5 stack">${panel('Project settings', B.projectSettings().replace(/<div class="row">.*?<\/div><\/div>$/s, `<div class="row">${key('Project settings…', 'project')}${say('Re-check environment', 'Environment re-checked', '', 'recheck')}</div></div>`))}
      ${panel('Archive', `<div class="stack tight"><p class="muted">Archiving hides the experiment from lists and keeps everything. Deleting removes it from this dashboard; the folder and its data stay on disk.</p><div class="row">${key('Archive…', 'archive')}${key('Delete from dashboard…', 'unregister', '', 'danger')}</div></div>`)}</div></div>`;
  P.settings.experiments[1] = () => `<div class="g12"><div class="c7 stack">${panel('Registered here', `<div class="stack"><div class="tools5" data-filters="exps" role="group" aria-label="Find experiments"><label class="f find"><span>Find</span><input type="search" data-f="q" name="q-exp" autocomplete="off" placeholder="Name or folder…"></label><label class="sw"><input type="checkbox" role="switch" data-f="archived" name="f-arch">Show archived</label>${B.remote().add ? '' : B.addExperiment()}</div>${B.remote().add && K.projects.length ? B.fromLibrary() : ''}
      <div class="stack tight" id="exps">${K.projects.map((x) => { const open = x.id === proj.id, arg = `data-arg="${esc(x.id)}"`; return `<div class="well row" data-row data-archived="${x.archived ? 'yes' : 'no'}"${x.archived ? ' hidden' : ''}><div class="grow240"><a class="rowlink exptitle" href="#/setup" title="${esc(K.expTip(x))}"${open ? '' : ` data-act="do" data-do="open-project" ${arg}`}>${esc(x.title)}${K.expTwin(x) ? ` <span class="crumbsub mono">${esc(K.expFolder(x))}</span>` : ''}</a><div class="mono small wrapany">${esc(x.path)}${x.version ? ` · v${esc(x.version)}` : ''}</div></div>${x.archived ? K.lamp('off', 'Archived') : x.available ? K.lamp('live', 'Environment ready') : K.lamp('bad', 'Environment not ready')}${U.rowMenu('exp-row-' + x.id, x.title, (open ? [['Open', 'href="#/setup"'], ['Project settings…', 'data-act="open" data-name="project"'], ['Re-check environment', 'data-act="do" data-do="recheck" data-msg="Environment re-checked"']] : [['Open', `data-act="do" data-do="open-project" ${arg}`], ['Reload from disk', `data-act="do" data-do="reload" ${arg} data-msg="Experiment read again"`]]).concat(['-', x.archived ? ['Restore', `data-act="do" data-do="restore" ${arg} data-msg="Experiment restored"`] : ['Archive…', `data-act="open" data-name="archive" ${arg}`], ['Delete from dashboard…', `class="danger" data-act="open" data-name="unregister" ${arg}`]]))}</div>`; }).join('')}${!K.projects.length ? B.remote().add ? `<div class="empty">${B.noExperiment()}</div>` : '<div class="empty"><h3>No experiment yet</h3><p class="muted">Register the folder that holds an experiment’s run.py.</p></div>' : ''}</div>
      <p class="muted" id="exps-empty" hidden>No experiment matches.</p></div>`)}</div>
    <div class="c5 stack">${panel('Library', (() => { const l = fx.library, a = fx.account, src = l.source || {}, items = l.items || [], mine = items.find((x) => x.project === proj.id || (x.disk && x.disk.path === proj.path)), who = a.summary && a.summary.account;
      if (!l.configured) return `<div class="stack"><p class="flush">${K.lamp('off', 'Not connected')} to a library.</p><p class="muted flush">The library keeps copies of experiments in your platform account, so another machine can download them.</p><div class="row">${key('Connect…', 'library-connect')}</div></div>`;
      return `<div class="stack"><p class="flush">${K.lamp(l.error ? 'warn' : 'live', l.error ? 'Not reached' : 'Connected')} to <b>${esc(src.label || 'the library')}</b> <span class="mono">${esc(src.origin || '')}</span></p>${l.error ? `<p class="note flush"><span class="lamp warn" aria-hidden="true"></span><span>${esc(l.error)}</span></p>` : ''}<dl class="kv"><dt>Copies folder</dt><dd class="mono">${esc(src.copies || '')}</dd><dt>Library copies</dt><dd>${items.length ? items.length : l.fetched == null && l.refreshing ? 'Reading the library…' : 'None yet: nothing has been shared with this account.'}</dd><dt>This experiment</dt><dd>${l.fetched == null && l.refreshing ? 'Reading the library…' : B.libPlace().words ? esc(B.libPlace().words) + (mine && mine.revision ? `, revision ${esc(mine.revision)}` : '') : mine ? `In the library${mine.revision ? `, revision ${esc(mine.revision)}` : ''}` : 'Local only, not uploaded to the library'}</dd>${who ? `<dt>Account</dt><dd>${esc(who.name || '')}${who.role ? ', ' + esc(who.role) : ''}</dd>` : ''}</dl>
      ${B.libCopies()}${B.remote().add ? B.fromLibrary() : ''}${proj.id ? B.libJob() : ''}<div class="row">${say('Refresh', 'Library refreshed', '', 'library-refresh')}${proj.id ? '<button type="button" data-act="do" data-do="library-upload-open">Upload this experiment…</button>' : ''}${U.menuKey('library', 'More', `<button type="button" data-act="open" data-name="library-connect">Connect or disconnect…</button>`, {align: 'end'})}</div></div>`; })())}</div></div>`;
  /* A sync conflict keeps both versions until one is chosen (POST …/resolve, keep: machine | platform | account), as v3.10.0 showed them. */
  const lines = (t) => String(t || '').replace(/\n$/, '').split('\n');
  const marked = (text, other) => { const theirs = new Set(lines(other)); let n = 0; const html = lines(text).map((l) => (theirs.has(l) ? esc(l) : (n++, `<mark>${esc(l)}</mark>`))).join('\n'); return {html, n}; };
  const version = (title, sub, text, other) => { const m = marked(text, other); return `<div class="grow240 stack tight"><h4>${esc(title)}</h4>${sub ? `<p class="small muted flush">${esc(sub)}</p>` : ''}<pre class="pre small conf5">${m.html}</pre><p class="small muted flush">${m.n ? `${m.n} line${m.n === 1 ? '' : 's'} not in the other version, marked.` : 'Nothing here that the other version lacks.'}</p></div>`; };
  const keepKey = (act, id, keep, text, msg) => `<button type="button" data-act="do" data-do="${act}" data-arg="${esc(id)}" data-keep="${keep}" data-msg="${esc(msg)}">${esc(text)}</button>`;
  B.rigRejected = (r) => { const x = r.sync && r.sync.rejected; if (!x) return '';
    return `<div class="banner bad flush" role="group" aria-label="Platform edit refused"><span class="lamp bad" aria-hidden="true"></span><div>An edit made on the platform${x.revision ? ` (revision ${esc(x.revision)})` : ''} was refused here: ${esc(x.reason || 'no reason given')}. This machine still runs its own version; edit the config again on either side to settle it.${x.text ? `<details class="fold"><summary>The refused version</summary><pre class="pre small conf5">${esc(x.text)}</pre></details>` : ''}</div></div>`; };
  B.rigConflict = (r) => { const c = r.sync && r.sync.conflict; if (!c) return ''; const theirs = c.platform_text ?? c.text ?? '', rev = c.platform_revision ?? c.revision ?? '?';
    return `<div class="well stack tight" role="group" aria-label="Sync conflict for ${esc(r.name)}"><p class="note flush"><span class="lamp warn" aria-hidden="true"></span><span>This config was changed here and on the platform since they last agreed. Nothing was overwritten: keep one of the two versions.</span></p><div class="row top">${version('This machine’s version', 'What this machine runs now.', r.text, theirs)}${version('The platform’s version', `Revision ${rev}${c.by ? ` by the ${c.by}` : ''}${c.at ? `, ${K.date(c.at)} ${K.time(c.at)}` : ''}.`, theirs, r.text)}</div><div class="row">${keepKey('rig-resolve', r.id, 'machine', 'Keep this machine’s', `Kept this machine’s ${r.name}`)}${keepKey('rig-resolve', r.id, 'platform', 'Keep the platform’s', `Kept the platform’s ${r.name}`)}</div></div>`; };
  B.serverConflict = (s) => { const c = s.sync && s.sync.conflict; if (!c) return ''; const to = (x) => x.localPath || [x.host, x.basePath].filter(Boolean).join(':') || '—';
    const col = (title, x) => `<div class="grow220"><h4>${esc(title)}</h4><dl class="kv">${x.deleted ? '<dt>State</dt><dd>Deleted</dd>' : `<dt>Name</dt><dd>${esc(x.name || '—')}</dd><dt>Protocol</dt><dd>${esc(protoLabel(x.protocol))}</dd><dt>Uploads to</dt><dd class="mono wrapany">${esc(to(x))}</dd>`}</dl></div>`;
    return `<div class="well stack tight opencmd" role="group" aria-label="Sync conflict for ${esc(s.name)}"><p class="note flush"><span class="lamp warn" aria-hidden="true"></span><span>${c.deleted ? 'This server was changed here and deleted on your account since they last agreed. Keep one.' : 'This server was changed here and on your account since they last agreed. Nothing was overwritten: keep one of the two versions.'}</span></p><div class="row top">${col('This machine’s version', s)}${col(`Your account’s version${c.updatedBy ? `, from ${c.updatedBy}` : ''}`, c)}</div><div class="row">${keepKey('server-resolve', s.id, 'machine', 'Keep this machine’s', `This machine’s ${s.name} is sent to your account`)}${keepKey('server-resolve', s.id, 'account', c.deleted ? 'Delete it here too' : 'Keep the account’s', `Took your account’s version of ${s.name}`)}</div></div>`; };
  /* A config in a few lines (v3.10.0's facts): what a session on it starts from, when it was measured and last saved, and its file. */
  B.rigFacts = (r) => { const v = r.values || {}, m = v.monitor || {}, dv = v.devices || {}, q = (x) => (x == null ? '?' : x), at = (t) => `${K.date(t)} ${K.time(t)}`, root = v.data_root, ms = r.measured, last = (r.saves || []).slice(-1)[0];
    const rows = [['Screen', `${q(m.width_px)} × ${q(m.height_px)} px · ${q(m.refresh_rate_hz)} Hz · ${q(m.width_cm)} cm wide, ${q(m.distance_cm)} cm away`],
      ['Devices', `display ${(v.display && v.display.backend) || 'psychopy'} · eye tracker ${(dv.eyetracker && dv.eyetracker.backend) || 'none'} · reward ${dv.reward ? dv.reward.backend : 'none'} · sync ${dv.sync ? dv.sync.backend : 'none'}`],
      ['Real data', v.real_data === false ? 'refused: a development rig (real_data: false)' : 'collected'],
      ['Data folder', root ? `${root}${/^([A-Za-z]:|\/|~)/.test(root) ? '' : ', inside each experiment’s own folder'}` : 'none']];
    if (ms) rows.push(['Measured', ms.measuring ? 'measuring now' : `last ${[at(ms.at), ms.results ? `${ms.results} with a result` : '', ms.failed ? `${ms.failed} failed` : ''].filter(Boolean).join(' · ')}`]);
    if (last) rows.push(['Last saved', `${at(last.at)} from the ${last.by}${(last.changes || []).length ? ` (${last.changes.join(', ')})` : ''}`]);
    else if (r.created) rows.push(['Added', `${at(r.created)}${r.origin && r.origin.label ? ` from ${r.origin.label}` : ''}`]);
    rows.push(['File', r.file || '—']);
    return `<details class="fold" data-rigfacts><summary>Facts</summary><dl class="kv">${rows.map(([k, x]) => `<dt>${k}</dt><dd class="wrapany${k === 'File' ? ' mono' : ''}">${esc(x)}</dd>`).join('')}</dl></details>`; };
  /* "Your rig from 3.5.0 is now the config <name>", until dismissed (once per machine, in this browser). */
  const migKey = () => `alhazen-mrc-migrated:${(fx.rig_configs.machine && fx.rig_configs.machine.id) || ''}`;
  B.migrated = () => { const m = fx.rig_configs.migrated; let gone = false; try { gone = !!localStorage.getItem(migKey()); } catch { /* ignore */ } if (!m || gone) return '';
    const c = K.rigs.find((r) => r.id === m.config);
    return `<p class="note flush" data-migrated><span class="lamp off" aria-hidden="true"></span><span>Your rig from ${esc(m.from || '3.5.0')} is now the config ${esc(c ? c.name : m.config)}${c && c.default ? ', the default' : ''}. Nothing in its file was moved or rewritten. <button type="button" class="key small" data-act="mig-dismiss">Dismiss</button></span></p>`; };
  K.acts['mig-dismiss'] = (el) => { try { localStorage.setItem(migKey(), '1'); } catch { /* ignore */ } const n = el.closest('[data-migrated]'); if (n) n.remove(); };
  /* The sync with the platform in a sentence, and each config's state in a word, as v3.10.0 said them. */
  B.rigSyncLine = () => { const y = fx.rig_configs.sync || {}, w = y.platform ? ` (${y.platform})` : '';
    const t = y.state === 'synced' ? `Synced with the platform${w}${y.at ? ` at ${when(y.at)}` : ''}.` : y.state === 'offline' ? `The platform${w} could not be reached${y.error ? `: ${y.error}` : ''}. Changes are kept here and sent at the next sync.` : y.state === 'unsupported' ? `The platform${w} does not keep rig configs yet, so they stay on this machine.` : y.state === 'error' ? `The last sync failed${y.error ? `: ${y.error}` : ''}.` : y.connected ? `Connected to the platform${w}; syncing…` : 'Not connected to a platform: these configs stay on this machine. Connect a library to edit them on the platform too.';
    return `<p class="small muted" data-syncline>${esc(t)}</p>`; };
  B.rigSyncWord = (r) => { const y = r.sync || {}, st = y.state; if (!(fx.rig_configs.sync || {}).connected && !st) return '';
    const t = st === 'synced' ? 'Synced' : st === 'local' ? 'Changed here, not sent yet' : st === 'pending' ? 'Waiting for this machine (a platform edit)' : st === 'rejected' ? 'Platform edit refused' : st === 'conflict' ? 'Conflict' : 'Only on this machine';
    return ` <span class="tag${st === 'conflict' || st === 'rejected' ? ' bad' : ''}" data-syncword>${esc(t)}</span>`; };
  B.serverSyncLine = () => { const y = fx.servers.sync || {}, pf = y.platform || 'your library';
    const t = y.state === 'synced' ? `In step with your account on ${pf}${y.at ? `, ${when(y.at)}` : ''}.` : y.state === 'not-synced' ? `Connected to ${pf}; syncing…` : y.state === 'offline' ? `${pf} cannot be reached; changes here are sent when it can (${y.error}).` : y.state === 'unsupported' ? `${y.error || `${pf} keeps no upload servers`}.`.replace(/\.\.$/, '.') : y.state === 'error' ? (y.error || 'The servers could not be synced.') : 'No library is connected: these servers are kept on this machine only. Connect one on the Experiments page to keep them with your account.';
    return `<p class="small muted" data-syncline>${esc(t)} Saved passwords and keys are never shown again.</p>`; };
  /* The people records are saved in the registry; their CSV copies are written after, and a failed write is said until it is done again. */
  B.exportBehind = () => { const x = fx.subjects.export; return !x || !x.pending ? '' : `<div class="banner bad flush" data-export-behind><span class="lamp bad" aria-hidden="true"></span><div>The records are saved, but the CSV copies are behind (revision ${esc(x.exported_revision)} of ${esc(x.revision)})${x.error ? `: ${esc(x.error)}` : '.'}<div class="row">${say('Write CSV copies again', 'CSV copies written', '', 'people-export')}</div></div></div>`; };
  /* What v3.10.0 said under a config: a platform version it has not taken yet, and the config a 3.5.0 dashboard still runs. */
  B.rigNotes = (r) => `${r.sync && r.sync.state === 'pending' ? '<p class="small muted" data-rignote>The platform has a newer version of this config; this machine takes it at the next sync, if it loads.</p>' : ''}${r.legacy && K.rigs.length > 1 ? '<p class="small muted" data-rignote>A 3.5.0 dashboard on this state folder still runs this config, the one it knows as this machine’s rig.</p>' : ''}`;
  P.settings.rigs[1] = () => panel('Rig configs', `<div class="stack">${B.migrated()}${B.rigSyncLine()}<div class="row">${key('Add from a preset…', 'rig-add')}${key('Name this machine…', 'machine-name')}${fx.rig_configs.sync && fx.rig_configs.sync.connected ? say('Sync with the account', 'Rig configs synced', '', 'rig-sync') : ''}</div>${!K.rigs.length ? '<div class="empty"><h3>No rig config yet</h3><p class="muted">A rig config describes this machine’s screen and devices. Add one from a preset.</p></div>' : ''}${K.rigs.map((r) => `<div class="well stack tight"><div class="row"><h3 class="pushr">${esc(r.name)}${r.default ? ' <span class="tag">Default</span>' : ''}${B.rigSyncWord(r)}</h3>${key('Edit…', 'rig-settings', r.name)}${key('Measure…', 'measure', r.name)}${U.rowMenu('rig-' + r.name, r.name, [[r.default ? 'Is the default' : 'Use by default', r.default ? 'disabled' : `data-act="do" data-do="rig-default" data-arg="${esc(r.id)}" data-msg="${esc(r.name)} is the default rig config"`], ['Edit as text…', `data-act="d5-open" data-name="rig-settings" data-arg="${esc(r.name)}" data-view="text"`], ['Edit the file, keeping comments…', `data-act="open" data-name="rig-file" data-arg="${esc(r.name)}"`], ['Rename…', `data-act="open" data-name="rig-rename" data-arg="${esc(r.name)}"`], ['History…', `data-act="open" data-name="rig-history" data-arg="${esc(r.name)}"`], ['Copy its folder path', `data-act="do" data-do="copy" data-arg="${esc(r.folder)}" data-msg="Path copied"`], '-', ['Remove…', `class="danger" data-act="open" data-name="rig-remove" data-arg="${esc(r.id)}"`]])}</div><p class="num small muted flush">${esc(rigSummary(r))}</p>${B.rigFacts(r)}${r.problem ? `<div class="note flush"><span class="lamp warn" aria-hidden="true"></span>${K.rigProblemHtml(r.name)}</div>` : ''}${B.rigNotes(r)}${B.rigRejected(r)}${B.rigConflict(r)}<div class="stack tight">${K.lampList(r.name)}</div></div>`).join('')}</div>`);
  P.settings.servers[1] = () => { const sv = fx.servers, list = sv.servers || [], sync = sv.sync || {};
    return panel('Upload servers', `<div class="stack">${B.serverSyncLine()}<div class="row">${key('Add a server…', 'server', '')}${sync.connected ? say('Sync with the account', 'Servers synced', '', 'server-sync') : ''}</div>${!list.length ? '<div class="empty"><h3>No upload server yet</h3><p class="muted">A server is where sessions are copied to: a folder on this machine, or a machine reached over SFTP.</p></div>' : ''}${list.map((s) => `<div class="well row"><div class="grow220"><h3>${esc(s.name)}${sv.default === s.id ? ' <span class="tag">Default</span>' : ''}</h3><div class="small"><span class="tag">${esc(protoLabel(s.protocol))}</span> <span class="mono">${esc(B.serverFacts(s).to)}</span></div><p class="small muted flush" data-serverfacts>${esc(B.serverFacts(s).line)}</p></div>${s.sync && s.sync.conflict ? K.lamp('warn', 'Differs from the account’s copy') : s.sync && s.sync.dirty ? K.lamp('off', 'Changed here, not sent yet') : sync.connected ? K.lamp('live', 'Synced with the library') : K.lamp('off', 'Kept on this machine')}${key('Edit…', 'server', s.id)}${U.rowMenu('srv-' + s.id, s.name, [['Test connection', `data-act="do" data-do="server-test" data-arg="${esc(s.id)}"`], [sv.default === s.id ? 'Is the default' : 'Use by default', sv.default === s.id ? 'disabled' : `data-act="do" data-do="server-default" data-arg="${esc(s.id)}" data-msg="Default server changed"`], '-', ['Remove…', `class="danger" data-act="open" data-name="server-remove" data-arg="${esc(s.id)}"`]])}${B.openCommand(s)}${B.serverConflict(s)}</div>`).join('')}<p class="small muted">${esc((sv.credentials || {}).message || '')}</p>${(sync.notices || []).map((n) => `<p class="small muted">${esc(n.message || n)}</p>`).join('')}</div>`); };
  K.acts['d5-open'] = (el) => U.open(el.dataset.name, el.dataset.arg || '', el.dataset.view || '');

  /* ---- The live monitor's panel tabs: the ones that do not fit go into a More menu ---- */
  function fitTabs() {
    document.querySelectorAll('.tabs[role=tablist]').forEach((bar) => {
      let more = bar.querySelector('.more-tabs5'), menu = document.getElementById('menu-more-panels');
      const tabs = [...bar.querySelectorAll('[role=tab]')]; tabs.forEach((t) => { t.hidden = false; });
      if (more) more.hidden = true;
      if (bar.scrollWidth <= bar.clientWidth + 1) return;
      if (!more) { bar.insertAdjacentHTML('beforeend', `<button type="button" class="more-tabs5" data-menu="more-panels" data-align="end" aria-haspopup="menu" aria-expanded="false">More${U.CHEV}</button>`); more = bar.lastElementChild; bar.insertAdjacentHTML('afterend', '<div id="menu-more-panels" hidden aria-label="More panels"></div>'); menu = bar.nextElementSibling; }
      more.hidden = false; const hiddenTabs = [];
      for (let i = tabs.length - 1; i > 0 && bar.scrollWidth > bar.clientWidth + 1; i--) { if (tabs[i].getAttribute('aria-selected') === 'true') continue; tabs[i].hidden = true; hiddenTabs.unshift(tabs[i]); }
      menu.innerHTML = hiddenTabs.map((t) => `<button type="button" data-act="d5-tab" data-arg="${t.id}">${esc(t.textContent)}</button>`).join('');
    });
  }
  K.acts['d5-tab'] = (el) => { const t = document.getElementById(el.dataset.arg); if (t) { t.hidden = false; t.click(); fitTabs(); t.focus(); } };
  const after = K.afterRender;
  K.afterRender = (root) => { after(root); if (root === document) fitTabs(); };
  let rt = 0; addEventListener('resize', () => { clearTimeout(rt); rt = setTimeout(fitTabs, 80); });
  const otab = K.acts['r4-otab']; K.acts['r4-otab'] = (el, e) => { otab(el, e); fitTabs(); };
})();
