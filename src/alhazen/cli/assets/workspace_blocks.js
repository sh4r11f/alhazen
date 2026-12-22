/* Feature blocks shared by the four concepts: one function per inventory
 * item, returning HTML built from the fixtures. The concepts differ in where
 * they put these blocks and how you move between them, not in the blocks. */
(function () {
  'use strict';
  const fx = window.FX, K = window.K, esc = K.esc, B = (window.B = {});
  const proj = K.proj, S = () => K.setup;
  const f = (label, control, hint) => `<label class="f"><span>${label}</span>${control}${hint ? `<span class="hint">${hint}</span>` : ''}</label>`;
  const check = (bind, label) => `<label class="check"><input type="checkbox" data-bind="${bind}"${S()[bind] ? ' checked' : ''}> ${label}</label>`;
  const key = (label, name, arg, cls = '') => `<button type="button" class="${cls}" data-act="open" data-name="${name}"${arg ? ` data-arg="${esc(arg)}"` : ''}>${label}</button>`;
  const say = (label, msg, cls = '') => `<button type="button" class="${cls}" data-act="toast" data-msg="${esc(msg)}">${label}</button>`;
  /* A key that does something real: workspace_actions.js holds A[name](el). */
  const act = (label, name, arg, cls = '') => `<button type="button" class="${cls}" data-act="do" data-do="${name}"${arg != null && arg !== '' ? ` data-arg="${esc(arg)}"` : ''}>${label}</button>`;
  B.key = key; B.say = say; B.f = f; B.act = act;
  /* Through Mana (fx.experiments.remote) experiments are added only from the library on the platform: where the
   * dashboard offers to register a folder, it says so, with a key that has the page around this one open it. */
  B.remote = () => (fx.experiments || {}).remote || {};
  B.fromLibrary = () => { const h = window.Boot.host; return `<div class="row" data-from-library><p class="flush">${esc(B.remote().add)}</p>${h && h.library ? '<button type="button" data-act="from-library">Open My library</button>' : ''}</div>`; };
  B.addExperiment = () => (B.remote().add ? B.fromLibrary() : key('Register an experiment…', 'r4-register'));
  B.noExperiment = () => { const why = B.remote().library; return `${why ? `<p class="flush" data-library-why>${esc(why)}</p>` : `<h3>${K.projects.length ? 'Every experiment is archived' : 'No experiment from your library is on this machine'}</h3>`}${B.fromLibrary()}`; };
  K.acts['from-library'] = () => window.Boot.host.library();

  /* ================= Session setup ================= */
  B.fExperiment = () => f('Experiment', `<select data-bind="experiment" name="experiment">${K.opts([[proj.id, `${proj.title} · v${proj.version}`]], S().experiment)}</select>`);
  B.fSubject = () => `${f('Subject', `<select data-bind="subject" name="subject">${K.opts(K.activeSubjects().map((s) => [s.code, `sub-${s.code} · ${s.initials}${s.age ? ` · ${s.age} y · ${s.sex}` : ''}`]).concat([['_new', 'Unregistered subject…']]), S().subject)}</select>`)}
    <div class="well stack tight" data-when="subject=_new"><div class="grid2">${f('Subject id', `<input data-bind="usubject" name="usubject" autocomplete="off" spellcheck="false" placeholder="e.g. 021…" value="${esc(S().usubject)}">`)}${f('Initials', `<input data-bind="uinitials" name="uinitials" autocomplete="off" spellcheck="false" value="${esc(S().uinitials)}">`)}${f('Age', `<input data-bind="uage" name="uage" inputmode="numeric" autocomplete="off" value="${esc(S().uage)}">`)}${f('Sex', `<select data-bind="usex" name="usex">${K.opts([['', 'Not recorded'], 'female', 'male', 'other', 'prefer_not_to_say'], S().usex)}</select>`)}</div></div>`;
  B.fExperimenter = () => f('Experimenter', `<select data-bind="experimenter" name="experimenter">${K.opts(K.activeExperimenters().map((e) => e.name), S().experimenter)}</select>`);
  B.fMode = (style) => style === 'select'
    ? f('Mode', `<select data-bind="mode" name="mode">${K.opts(K.modes.map((m) => [m.id, m.label]), S().mode)}</select>`, `<span data-mode-desc></span>`)
    : `<fieldset class="stack tight" data-css="border:0;padding:0;margin:0;min-width:0"><legend class="f" data-css="padding:0;margin-bottom:5px">Mode</legend><div class="seg">${K.modes.map((m) => `<label><input type="radio" name="mode" value="${m.id}" data-bind="mode"${S().mode === m.id ? ' checked' : ''}>${m.label}</label>`).join('')}</div><p class="muted" data-mode-desc aria-live="polite"></p><p class="small muted">Measure rig is offered with the rig, where it is used.</p></fieldset>`;
  B.fRig = (withLamps = true) => `<div class="stack tight">${f('Rig config', `<select data-bind="rig" name="rig">${K.opts(K.rigs.map((r) => [r.name, r.name + (r.default ? ' (default)' : '')]), S().rig)}</select>`)}
    ${withLamps ? '<div data-rig-devices></div><div class="well stack tight" data-rig-lamps></div>' : ''}
    <div class="row">${key('Rig settings', 'rig-settings')}${key('Measure rig', 'measure')}</div></div>`;
  /* A TRACKPixx3 rig whose file does not say which eye is on the left of the camera image (eyetracker.camera_left_is). Never blocks a session. */
  B.eyesUnknown = (et) => (et && et.backend === 'viewpixx' && !et.camera_left_is ? 'Left and right on this rig are the sides of the camera image. Which is the subject’s left eye is not tested: run the cover test and set “Left of the camera image” in Rig settings.' : '');
  /* A TRACKPixx3 rig with no species, in the rig file or chosen for this run: the device keeps its mode, which cannot be read back. Never blocks a session. `kind` is the task's subject_kind when the page knows it. */
  B.speciesUnset = (et, chosen, kind) => (et && et.backend === 'viewpixx' && !et.species && !chosen ? 'Species is not set: the TRACKPixx3 keeps whatever species mode it holds, and that cannot be read back. ' + ({human: 'This task’s subject is a human: set TRACKPixx3 species to human.', monkey: 'This task’s subject is a monkey: set TRACKPixx3 species to nhp.'}[kind] || 'Set TRACKPixx3 species to human, or nhp for a monkey.') : '');
  B.eyeLine = (et) => `${et.backend === 'viewpixx' ? 'TRACKPixx3 (viewpixx)' : et.backend} · ${et.calibration_type}${et.eye ? ' · ' + (B.eyesUnknown(et) && et.eye !== 'average' ? 'camera’s ' : '') + et.eye + ' eye' : ''}`;
  B.fEye = () => `<div class="stack tight"><div class="label">Eye tracker</div><p data-eye-line></p><p class="small muted" data-eye-naming role="status" hidden></p><p class="small muted" data-eye-species-note role="status" hidden></p>
    <div data-eye-species>${f('TRACKPixx3 species', `<select data-bind="species" name="species">${K.opts([['', 'Not set'], 'human', 'nhp'], S().species)}</select>`, 'Human or non-human primate optimization. Not set keeps the device setting.')}</div></div>`;
  B.fSeed = () => f('Seed', `<input class="num" data-bind="seed" name="seed" inputmode="numeric" autocomplete="off" placeholder="New seed each run…" value="${esc(S().seed)}">`);
  B.fTrials = () => `<div class="stack tight">${f('Trials per condition', `<input class="num" type="number" min="1" data-bind="trials" name="trials" value="${esc(S().trials)}">`, 'The task file says 100; rehearsal modes reduce it.')}
    ${f('Task parameters', `<select data-bind="paramSet" name="paramSet">${K.opts(proj.parameter_sets.map((p) => [p.label, `${p.label} · ${p.params}`]), S().paramSet)}</select>`)}<div class="row">${key('Edit task parameters', 'params')}</div></div>`;
  B.fCalibration = () => {
    const ps = K.presets;
    return `<div class="stack tight">${f('Calibration preset', `<select data-bind="preset" name="preset">${K.opts(Object.entries(ps).map(([k, v]) => [k, v.label]), S().preset)}</select>`)}
    <div class="row"><div class="display" data-css="width:120px;height:68px;display:grid;place-items:center;background:#8a8a8a" data-preset-preview role="img" aria-label="Calibration target preview"></div><div class="stack tight">${key('Calibration settings', 'calibration')}</div></div>
    ${check('autoCal', 'Automated calibration')}${check('rewardCal', 'Reward during calibration')}</div>`;
  };
  B.fOptions = () => `<div class="stack tight"><div class="grid2">${f('Session number', `<input class="num" type="number" min="1" data-bind="sessionNo" name="sessionNo" value="${esc(S().sessionNo)}">`)}${B.fSeed()}</div>
    ${check('windowed', 'Windowed display')}${check('headless', 'Headless (no window)')}${check('mouseGaze', 'Mouse as gaze')}
    <div class="label">Live monitor streams</div>${check('gazeTraces', 'Gaze traces')}${check('camera', 'Eye camera')}
    <div class="well stack tight" data-when="mode=movie"><div class="label">Movie options ${K.illus('Illustrative values')}</div><div class="grid2">${f('Trials to record', '<input class="num" type="number" name="movie-n" value="3">')}${f('Frame rate', '<input class="num" type="number" name="movie-fps" value="60">')}</div></div>
    ${f('Extra run.py arguments', `<input class="mono" data-bind="extra" name="extra" autocomplete="off" spellcheck="false" placeholder="--flag value…" value="${esc(S().extra)}">`)}</div>`;
  /* The duration estimate as POST /api/estimate answered it (the shell asks; S4.est holds the answer). */
  /* What the answer says beyond its headline, as v3.10.0's estimate listed it: one trial, measurements, conditions, what is not included, and the basis. */
  B.estimateParts = (e) => { const sec = (x) => { const r = Math.round(x * 100) / 100; return `${r}`; }, plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`, out = [], c = e.counts, per = e.per_trial, pc = c && c.per_condition;
    const span = (x) => { if (x.expected_s != null && x.min_s === x.max_s) return `${sec(x.min_s)} s`; const range = `${sec(x.min_s)}–${x.max_s == null ? 'no limit' : sec(x.max_s)} s`;
      return x.expected_s != null ? `${sec(x.expected_s)} s (${range})` : x.kind === 'wait' ? `${x.min_s > 0 ? `${sec(x.min_s)}–` : 'up to '}${sec(x.max_s)} s, waiting on the subject` : range; };
    const trials = (c) => (c.trials_max === c.trials ? plural(c.trials, 'trial') : c.trials_max == null ? `${c.trials}+ trials` : `${c.trials}–${c.trials_max} trials`);
    if (e.reason && e.status !== 'ok') out.push(['Why', [e.reason]]);
    if (per && per.spans) out.push(['One trial', per.spans.map((x) => `${x.label}: ${span(x)}${x.basis ? ` — ${x.basis}` : ''}`)]);
    else if (per) out.push(['One trial', [`${sec(per.min_s)}–${per.max_s == null ? 'no limit' : sec(per.max_s)} s, by condition`]]);
    if (e.jobs) out.push(['Measurements', e.jobs.map((j) => `${j.title}: ${j.note || (j.timed_s == null ? 'not declared' : `${sec(j.timed_s)} s timed`)}${j.operator ? `; ${j.operator}` : ''}`)]);
    if (pc) { const l = [];
      if (c.kind === 'planned') { (pc.groups || []).forEach((g) => l.push(`${plural(g.conditions, 'condition')} × ${plural(g.trials, 'trial')}`)); (pc.rows || []).forEach((r) => l.push(`${r.label}: ${plural(r.trials, 'trial')}`)); const more = (pc.rows_total || 0) - (pc.rows || []).length; if (more > 0) l.push(`… and ${plural(more, 'more condition')}`); }
      else { const t = pc.per_estimator; l.push(t && pc.estimators ? `${plural(pc.estimators, 'estimator')} (${pc.decided_by}), ${t.max == null ? `at least ${t.min}` : t.min === t.max ? `${t.min}` : `${t.min}–${t.max}`} trials each` : `Which conditions run, and how many trials of each, is decided by ${pc.decided_by} as the session runs`); }
      if (l.length) out.push(['Conditions', l]); }
    if (c && c.kind === 'adaptive') out.push(['Trials', [`${trials(c)}, set by the stopping rule`]]);
    if ((e.manual || []).length) out.push(['Not included: up to a person', e.manual]);
    if ((e.excluded || []).length) out.push(['Not included', e.excluded]);
    const basis = [].concat((e.basis && e.basis.refresh) || [], e.basis && e.basis.params ? `params: ${e.basis.params}` : [], ((e.basis && e.basis.reductions) || []).map((r) => `reduced for this mode: ${r}`), e.assumptions || []);
    if (basis.length) out.push(['Basis', basis]);
    let counts = '';
    if (c && c.trials != null) { counts = trials(c); const n = c.conditions, g = (pc && pc.groups) || [];
      const each = !pc ? '' : c.kind === 'planned' ? (!g.length || !n ? '' : g.length === 1 ? `${plural(n, 'condition')} × ${plural(g[0].trials, 'trial')}` : `${plural(n, 'condition')}, ${g[g.length - 1].trials}–${g[0].trials} trials each`) : ((d) => (n ? `${plural(n, 'condition')}, ${d}` : d))(`trials decided by ${pc.decided_by || 'the stopping rule'}`);
      if (each) counts = c.kind === 'planned' ? `${each} = ${counts}` : `${counts} · ${each}`; if (c.blocks) counts += ` · ${plural(c.blocks, 'block')}`; }
    return {counts, parts: out}; };
  /* The duration estimate as POST /api/estimate answered it (the shell asks; S4.est holds the answer). */
  B.estimate = () => { const st = (window.S4 && window.S4.est) || {}, e = st.answer;
    if (!e) return `<p class="muted">${st.pending ? 'Estimating…' : esc(st.error || 'No estimate yet: the form does not describe a launch that can be estimated.')}</p>`;
    const d = B.estimateParts(e);
    return `<div class="stack tight"><div class="row"><span class="label">Estimated session duration</span><span class="num est-big">${esc(e.headline || '')}</span></div>${d.counts || e.plus ? `<p class="small muted" data-est-counts>${esc([d.counts, e.plus].filter(Boolean).join(' · '))}</p>` : ''}
    ${d.parts.length ? `<details class="fold" data-est-how${e.status && e.status !== 'ok' ? ' open' : ''}><summary>How this is worked out</summary>${d.parts.map(([h, l]) => `<div class="label">${esc(h)}</div><ul class="plain small">${l.map((x) => `<li>${esc(x)}</li>`).join('')}</ul>`).join('')}</details>` : ''}</div>`; };
  B.checks = () => { const same = proj.alhazen_version === fx.system.alhazen, r = K.rig(S().rig), ok = (v) => (v ? 'live' : 'bad');
    return `<div class="stack tight">
    <div class="lampline"><span class="lamp ${ok(proj.available)}" aria-hidden="true"></span><span><b>Environment</b> · ${proj.available ? 'Ready' : 'Not ready'}</span><span class="reading mono">${esc(proj.python || 'no interpreter found')}${proj.python_version ? ` · Python ${esc(String(proj.python_version).split(' ')[0])}` : ''}</span></div>
    <div class="lampline"><span class="lamp ${proj.alhazen_version ? (same ? 'live' : 'warn') : 'bad'}" aria-hidden="true"></span><span><b>alhazen</b> · <span class="num">${esc(proj.alhazen_version || 'not installed')}</span></span><span class="reading">${same ? 'Same as this dashboard' : 'This dashboard runs'} (<span class="num">${esc(fx.system.alhazen)}</span>)</span></div>
    <div class="lampline"><span class="lamp ${proj.psychopy_version ? 'live' : 'warn'}" aria-hidden="true"></span><span><b>PsychoPy</b> · <span class="num">${esc(proj.psychopy_version || 'not found')}</span></span><span class="reading">${proj.psychopy_version ? 'Imports in the experiment’s interpreter' : 'Simulate and Record movies run without it; a real display needs it.'}</span></div>
    ${r.problem ? `<div class="lampline"><span class="lamp bad" aria-hidden="true"></span><span><b>Rig config</b> · ${esc(r.name)}</span><span class="reading">Does not load</span></div>${K.rigProblemHtml(r.name)}` : ''}
    ${[proj.error, proj.tasks_error, proj.parameter_sets_error, proj.measurements_error, proj.version_error, proj.rigs_note].filter(Boolean).map((x) => `<div class="lampline"><span class="lamp warn" aria-hidden="true"></span><span><b>Experiment</b></span><span class="reading">${esc(K.errLine(x))}</span></div>${window.Problem.read(x) ? K.err(x) : ''}`).join('')}
    <div class="row">${act('Re-check environment', 'recheck')}</div></div>`; };
  B.simulateFirst = () => `<div class="banner"><span class="lamp off" aria-hidden="true"></span><div><b>Safe first run.</b> Simulate runs the whole session with a simulated subject and keeps its data out of the rig’s own. <a href="#" data-act="simfirst">Simulate first</a></div></div>`;
  /* Each line of the form is brought up to date on its own, so one that fails leaves the others (K.refresh). */
  (K.onRefresh = K.onRefresh || []).push(
    function modeLine() {
      document.querySelectorAll('[data-mode-desc]').forEach((n) => { n.textContent = K.mode(S().mode).desc; });
    },
    function eyeLines() {
      const et = (K.rig(S().rig).values.devices || {}).eyetracker;
      document.querySelectorAll('[data-eye-line]').forEach((n) => { n.textContent = et ? B.eyeLine(et) : `None in “${S().rig}”. Simulate brings a simulated tracker; Test session can use the mouse as gaze.`; });
      document.querySelectorAll('[data-eye-naming]').forEach((n) => { const t = B.eyesUnknown(et); n.textContent = t; n.hidden = !t; });
      document.querySelectorAll('[data-eye-species]').forEach((n) => { n.hidden = !(et && et.backend === 'viewpixx'); });
      document.querySelectorAll('[data-eye-species-note]').forEach((n) => { const t = B.speciesUnset(et, S().species, (K.tempParams || {}).subject_kind); n.textContent = t; n.hidden = !t; });
    },
    function presetPreview() {
      const p = K.presets[S().preset];
      document.querySelectorAll('[data-preset-preview]').forEach((n) => { n.innerHTML = !p ? '' : p.target.appearance === 'standard' ? `<span data-css="display:block;width:${p.target.dot_size_px / 1.5}px;height:${p.target.dot_size_px / 1.5}px;border-radius:50%;background:${p.target.dot_color}"></span>` : '<span data-css="color:#111;font-size:13px">random pictures</span>'; });
    });

  /* Setup dialogs */
  const rigForm = (r, withName) => { const v = r.values, m = v.monitor, et = (v.devices || {}).eyetracker;
    return `${withName ? f('Name', `<input name="rig-name" autocomplete="off" value="${esc(r.name)}">`) : ''}
    <h3>Display</h3><div class="grid3">${f('Width (px)', `<input class="num" name="w" value="${m.width_px}">`)}${f('Height (px)', `<input class="num" name="h" value="${m.height_px}">`)}${f('Refresh (Hz)', `<input class="num" name="hz" value="${m.refresh_rate_hz}">`)}${f('Width (cm)', `<input class="num" name="cm" value="${m.width_cm}">`)}${f('Distance (cm)', `<input class="num" name="dist" value="${m.distance_cm}">`)}${f('Data folder', `<input class="mono" name="root" value="${esc(v.data_root)}">`)}</div>
    <h3>Eye tracker</h3><div class="grid2">${f('Backend', `<select name="et-backend">${K.opts([['', 'None'], 'eyelink', ['viewpixx', 'viewpixx (TRACKPixx3)'], 'mouse_sim'], et ? et.backend : '')}</select>`)}${f('Calibration type', `<select name="et-cal">${K.opts(['HV5', 'HV9', 'HV13'], et ? et.calibration_type : 'HV5')}</select>`)}
    ${f('TRACKPixx3 species', `<select name="et-species"${et && et.backend === 'viewpixx' ? '' : ' disabled'}>${K.opts([['', 'Not set'], 'human', 'nhp'], '')}</select>`, et && et.backend === 'viewpixx' ? 'Not set keeps the device setting.' : 'Only for the viewpixx backend.')}</div>
    <h3>Reward and event lines</h3><p class="muted">${esc(K.lamps(r.name).filter((l) => ['Reward', 'Event lines'].includes(l.name)).map((l) => `${l.name}: ${l.reading}`).join(' · '))}</p>
    <details class="fold"><summary>YAML</summary><pre class="display log" data-css="max-height:220px;margin:0" tabindex="0">${esc(r.text.split('\n').filter((l) => !l.startsWith('#') && l.trim()).slice(0, 40).join('\n'))}</pre></details>`; };
  K.dialogs['rig-settings'] = (name) => { const r = K.rig(name || S().rig); return {title: `Rig config “${r.name}”`, scope: 'Machine', body: `<form class="stack">${rigForm(r, true)}<div class="row end">${key('Measure rig', 'measure', r.name)}${say('Save rig config', 'Rig config saved', 'primary')}</div></form>`}; };
  K.dialogs.measure = (name) => ({title: `Measure rig “${name || S().rig}”`, scope: 'Machine', body: `<p class="muted">Measurements this experiment’s alhazen offers. Each runs on the rig and writes its result into the rig config.</p><div class="tablewrap"><table class="tbl"><thead><tr><th>Measurement</th><th>Group</th><th><span class="sr">Run</span></th></tr></thead><tbody>${proj.measurements.map((m) => `<tr><td><b>${esc(m.title)}</b><div class="small muted">${esc(m.description)}</div></td><td>${esc(m.group)}</td><td>${say('Run', m.title + ' started')}</td></tr>`).join('')}</tbody></table></div>`});
  K.dialogs.calibration = () => { const p = fx.session_rig.calibration_presets.presets[S().preset], t = p.target; return {title: `Calibration preset “${p.label}”`, scope: 'Session', body: `<form class="stack"><div class="grid2">${f('Target', `<select name="appearance">${K.opts([['standard', 'Dot'], ['random_images', 'Random pictures']], t.appearance)}</select>`)}${f('Dot size (px)', `<input class="num" name="dot" value="${t.dot_size_px}">`)}${f('Dot colour', `<input class="mono" name="colour" value="${esc(t.dot_color)}">`)}${f('Motion', `<select name="motion">${K.opts(['still', 'pulse'], t.motion)}</select>`)}${f('Picture size (°)', `<input class="num" name="img" value="${t.image_size_dva}">`)}${f('Pulse rate (Hz)', `<input class="num" name="pulse" value="${t.pulse.rate_hz}">`)}</div><p class="small muted">${proj.calibration_targets.images.length} calibration pictures ship with alhazen (animal, food, monkey, tree).</p>${check('autoCal', 'Automated calibration')}${check('rewardCal', 'Reward during calibration')}<div class="row end">${say('Save preset', 'Preset saved', 'primary')}</div></form>`}; };
  K.dialogs.params = () => { const props = fx.task_schema.properties, sec = {}; for (const [k, v] of Object.entries(props)) (sec[v['x-alhazen-section'] || 'other'] = sec[v['x-alhazen-section'] || 'other'] || []).push([k, v]);
    const val = (v) => (v.default == null ? '' : typeof v.default === 'object' ? JSON.stringify(v.default) : v.default);
    return {title: 'Task parameters', scope: 'Session', body: `<p class="muted">${esc(S().paramSet)}. Fields and defaults from the task’s schema; changes apply to this session only.</p>${Object.entries(sec).map(([name, items]) => `<details class="fold"${name === 'session' ? ' open' : ''}><summary>${name[0].toUpperCase() + name.slice(1)} (${items.length})</summary><div class="grid2">${items.map(([k, v]) => f(`<span class="mono">${esc(k)}</span>`, v.enum ? `<select name="p-${k}">${K.opts(v.enum, v.default)}</select>` : `<input class="mono" name="p-${k}" autocomplete="off" spellcheck="false" value="${esc(val(v))}">`)).join('')}</div></details>`).join('')}<div class="row end">${say('Use for this session', 'Parameters kept for this session', 'primary')}</div>`}; };

  /* ================= Live ================= */
  B.liveNote = () => '';
  /* The session's own live monitor (alhazen.live_monitor's page), framed: its trial view, the eye camera beside it
   * and its plots. The feed gives the frame its address, its height and the bar of the monitor's panel groups, which
   * stays in view above it (workspace_feed.js, "The framed monitor"). Right of it, what the session reports; under
   * it, the last trial's events. Nothing here is redrawn by this page. */
  B.monitor = (note) => `<div class="mon" data-mon><div class="tabs monbar" role="tablist" aria-label="Plots of the live monitor" data-monbar hidden></div>
    <div class="livegrid"><div class="monpane"><p class="monnote" data-mon-note>${note}</p><iframe data-mon-frame title="Live session monitor" sandbox="allow-scripts allow-same-origin allow-downloads allow-modals" referrerpolicy="no-referrer" hidden></iframe></div>
    <aside class="liveside" aria-label="What the session reports">${B.watch('counts')}<div class="sidebox dialbox" data-live-dial></div><div class="sidebox"><h3>Outcomes</h3><p class="small" data-live="outcomes"></p></div><div class="sidebox"><h3>Rig</h3><div data-rig-devices="compact"></div><div class="stack tight" data-rig-lamps></div></div><div data-live="lag" aria-live="polite"></div></aside></div>
    <p class="small" data-mon-own hidden></p>
  <ol class="phasestrip" data-live="phasestrip" aria-label="The last trial’s events"></ol></div>`;
  B.watch = (cls = 'display') => { const cell = (k, v) => `<div class="readout"><span class="v" data-live="${v}">–</span><span class="k">${k}</span></div>`;
    return `<div class="${cls} watch"><div class="readout"><span class="v" data-live="trials-n">–</span><span class="k" data-live="trials-k">Trials done</span></div>${cell('Correct', 'correct')}${cell('Fixation breaks, aborts', 'breaks')}${cell('Reward', 'reward')}${cell('Frame drops', 'drops')}</div>`; };
  B.liveWarn = (only = '') => `<div data-live="warn"${only ? ` data-only="${only}"` : ''} aria-live="polite"></div>`;
  /* A launch without trials (Demo, Record movies, an experiment's own script): what it is doing, in the trial view's place.
   * Filled by the feed from the launch's own report (viewer, in /api/runs/<id>). */
  /* Only a Demo, a movie recording and the experiment's own scripts run no trials; a session recorded without a mode is read as one that did. */
  B.trialMode = (m) => !m || ['run', 'test', 'simulate', 'training', 'measure'].includes(m);
  B.viewer = (s) => `<div class="display viewer" data-live="viewer" data-mode="${esc(s && s.mode || '')}"><p class="cap">Reading what this launch is doing…</p></div>`;
  /* The bar of the monitor's panel groups: the choice is the monitor's own, so it is asked to show the group. */
  K.acts.monsec = (el) => window.Live.section(el.dataset.arg);

  /* ================= Records ================= */
  /* opts.href(s) -> link; opts.id list id */
  B.sessionFilters = (id = 'sessions') => `<div class="row" data-filters="${id}" role="group" aria-label="Filter sessions">
    <label class="f grow150"><span>Mode</span><select data-f="mode" name="f-mode">${K.opts([['', 'All modes']].concat(K.modes.map((m) => [m.id, m.label])), '')}</select></label>
    <label class="f grow150"><span>Subject</span><select data-f="subject" name="f-subject">${K.opts([['', 'All subjects']].concat(K.subjects.map((s) => [s.code, 'sub-' + s.code])), '')}</select></label>
    <label class="f grow150"><span>Sort</span><select data-f="sort" name="f-sort">${K.opts([['started:desc', 'Newest first'], ['started:asc', 'Oldest first'], ['trials:desc', 'Most trials'], ['subject:asc', 'Subject']], '')}</select></label>
    <label class="check"><input type="checkbox" data-f="failed" name="f-failed"> Failed</label><label class="check"><input type="checkbox" data-f="notup" name="f-notup"> Not uploaded</label>
    <span class="muted num" data-count aria-live="polite"></span></div>`;
  const rowData = (s) => `data-row data-mode="${s.mode}" data-subject="${s.subject}" data-status="${s.status}" data-upload="${s.hasData && !s.upload ? 'no' : 'yes'}" data-trials="${s.trials}" data-started="${s.started}" data-root="${K.esc(s.root || '')}" data-version="${K.esc(s.data ? s.data.version ?? 'pre-2.0' : '')}" data-task="${K.esc(s.data ? s.data.task ?? '—' : '')}"`;
  B.rowData = rowData;
  B.sessionsTable = (href, id = 'sessions', list = K.sessions) => `<div class="tablewrap"><table class="tbl" id="${id}"><caption class="sr">Sessions</caption><thead><tr><th>Session</th><th>Started</th><th>Mode</th><th class="num">Trials</th><th>Status</th><th>Upload</th></tr></thead><tbody>${list.map((s) => `<tr ${rowData(s)}><td><a class="rowlink" href="${href(s)}">${esc(s.name)}</a></td><td class="num">${K.date(s.started)} ${K.time(s.started)}</td><td>${esc(s.modeLabel)}</td><td class="num">${s.trials}</td><td>${K.statusTag(s)}</td><td>${K.uploadTag(s)}</td></tr>`).join('')}</tbody></table></div><p class="muted" id="${id}-empty" hidden>No session matches these filters.</p>`;
  B.sessionHead = (s) => `<div class="row"><h1>${esc(s.name)}</h1>${K.statusTag(s)}${K.uploadTag(s)}</div><p class="muted">${esc(proj.title)} · ${esc(s.modeLabel)} · ${K.date(s.started)} ${K.time(s.started)} · ${K.dur(s.seconds)} · ${s.trials} ${s.trials === 1 ? 'trial' : 'trials'}</p>`;
  B.sessionFailure = (s) => s.failure ? `<div class="banner bad"><span class="lamp bad" aria-hidden="true"></span><div><b>${esc(s.failure.heading)}.</b> ${esc(s.failure.reason)}</div></div>` : '';
  /* What a session's rig changed from this machine's config, and the events it marked (session.json's rig.origin). */
  B.rigChanges = (changes) => { const val = (v) => (v === undefined ? 'not set' : typeof v === 'string' ? v : JSON.stringify(v));
    return (changes || []).filter((c) => !String(c.path).startsWith('devices.sync.event_lines') && !String(c.path).startsWith('display.photodiode.events'))
      .map((c) => `${c.path}: ${val(c.absent === 'machine' ? undefined : c.machine)} → ${val(c.absent === 'session' ? undefined : c.session)}`); };
  B.eventLines = (ev) => Object.entries((ev && ev.event_lines) || {}).map(([e, l]) => `${e} → ${l}`).concat(((ev && ev.photodiode_events) || []).length ? [`photodiode: ${ev.photodiode_events.join(', ')}`] : []);
  B.rigOrigin = (o) => { if (!o) return ''; const ch = B.rigChanges(o.changes), ev = B.eventLines(o.events);
    return `<dt>Rig changes</dt><dd class="wrapany">${ch.length ? ch.map((c) => `<div class="mono small">${esc(c)}</div>`).join('') : 'Nothing: the rig config as saved on this machine'}</dd><dt>Event lines</dt><dd class="wrapany${ev.length ? ' mono small' : ''}">${ev.length ? esc(ev.join(', ')) : 'None'}</dd>`; };
  /* Where a fact of a launch is written: v3.10.0's "— also in session.json" or "— kept with the launch only". */
  const kept = (where) => (where === 'session.json' ? ' — also in session.json' : ' — kept with the launch only');
  const sexWord = (v) => (((window.O5 && window.O5.sexes && window.O5.sexes.options) || []).find((o) => o[0] === v) || [0, v])[1];
  const ageSex = (x) => (!x || (x.age == null && !x.sex) ? '' : `${x.age == null ? 'age not recorded' : `${x.age} y`} · ${x.sex ? sexWord(x.sex) : 'sex not recorded'}`);
  B.sessionAgeSex = (s) => { const l = s.raw || {}, who = l.identity && l.identity.subject, d = s.data && s.data.demographics;
    if (who) { const t = ageSex(who); return t ? t + kept(l.demographics_recorded_in) : 'not recorded'; }
    if (!s.data) return '';
    return d && d.recorded ? ageSex(d) || 'not recorded (session.json says none)' : 'not recorded (session.json from before the fields)'; };
  /* session.json as a person reads it (v3.10.0's run card on Data): what the session folder itself says of the experiment, rig and parameters. */
  B.sessionCard = (s) => { if (!s.hasData) return ''; const d = K.dataDetail(s); if (!d || d.error) return ''; const c = d.card, x = (v) => (v == null || v === '' ? '—' : String(v));
    const rows = !c ? [['Layout', d.layout === 'pre-2.0' ? 'Recorded before alhazen 2.0 (no session.json)' : 'No session.json'], ['Subject', x(d.subject)], ['Session', x(d.session)], ['Run', x(d.run)], ['Task', x(d.task)], ['Date', x(d.date)], ['Rig', x(d.rig)]]
      : ((e, r, u) => [['Experiment', `${x(e.name === undefined ? '?' : e.name)} ${e.version == null ? '' : e.version}${e.git ? ` (git ${e.git})` : ''}`], ['Task', x(c.task)], ['Mode', x(c.mode)], ['Subject', u.initials ? `${u.id} · ${u.initials}` : x(u.id)], ['Session / run', `${x(c.session)} / ${x(c.run)}`], ['Seed', x(c.seed)], ['Recorded', x(c.created == null ? c.date : c.created)], ['Rig', `${x(r.name)}${r.source ? ` (${r.source})` : ''}`], ['Params file', c.params_file == null ? 'task defaults' : String(c.params_file)], ['alhazen', x(c.alhazen && c.alhazen.version)]])(c.experiment || {}, c.rig || {}, c.subject || {});
    return `<details class="fold" data-card><summary>${c ? 'What session.json says' : 'No session.json in this folder'}</summary><dl class="kv">${rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd class="wrapany">${esc(v)}</dd>`).join('')}</dl></details>`; };
  B.sessionSetup = (s) => { const l = s.raw || {}, o = s.data && s.data.rig_origin, who = l.identity && l.identity.subject, as = B.sessionAgeSex(s);
    const from = (l.rig_events_source && l.rig_events_source.label) || (o && o.events && o.events.source && o.events.source.label) || '';
    const rig = o ? B.rigOrigin(o) : s.launch && l.rig_source === 'machine' ? ((ch) => `<dt>Rig changes</dt><dd class="wrapany">${ch.length ? ch.map((c) => `<div class="mono small">${esc(c)}</div>`).join('') : 'Nothing: the rig config as saved on this machine'}</dd>`)(B.rigChanges(l.rig_changes)) : '';
    return `<dl class="kv"><dt>Experiment</dt><dd>${esc(proj.title)} <span class="num">v${esc(proj.version)}</span></dd><dt>Subject</dt><dd>${s.subject ? `sub-${esc(s.subject)}` : 'none'}${s.initials ? ` · ${esc(s.initials)}` : ''}${s.launch && s.subject && who ? (who.record_id ? ' (registered)' : ' (typed)') : ''}</dd>${as ? `<dt>Age, sex</dt><dd>${esc(as)}</dd>` : ''}<dt>Experimenter</dt><dd>${esc(s.experimenter || 'not recorded')}${s.launch && l.experimenter ? kept(l.experimenter_recorded_in) : ''}</dd><dt>Mode</dt><dd>${s.mode ? esc(s.modeLabel) : `not recorded${s.rootKind ? ` (${esc(s.rootKind)} folder)` : ''}`}</dd>${s.site ? `<dt>Site</dt><dd class="wrapany">${esc(K.siteLine(s.site))}${s.site.source && s.site.source.rfmap ? ` · centre from ${esc(s.site.source.rfmap)}` : ''}${s.site.note ? ` · ${esc(s.site.note)}` : ''}</dd>` : ''}<dt>Task parameters</dt><dd>${esc(s.paramSet || 'the task’s own file')}</dd><dt>Rig config</dt><dd>${esc(s.rig)}${K.machine.name ? ` on ${esc(K.machine.name)}` : ''}</dd>${rig}${from && rig ? `<dt>Event lines from</dt><dd>${esc(from)}</dd>` : ''}<dt>Seed</dt><dd class="num">${s.seed ?? 'none drawn'}</dd><dt>Session, run</dt><dd class="num">${s.ses ? `ses ${s.ses}` : '–'}${s.data ? ` · run ${s.data.run}` : ''}</dd><dt>Data folder</dt><dd class="mono">${s.dataId ? esc(s.rootPath + '/' + s.dataId) : 'nothing recorded'}</dd><dt>Launched</dt><dd>${s.launch ? 'from this workspace' : 'not from this workspace, or before it kept launch records'}</dd></dl>
    ${s.launch ? `<details class="fold" data-need-launch="${esc(s.launch)}"><summary>Command and log</summary>${B.launchLog(s)}</details>` : ''}`; };
  /* A launch's command and the end of its console (GET /api/runs/<id>). */
  B.launchLog = (s) => { const d = K.need(`/api/runs/${s.launch}`); if (!d) return K.loading('Reading the log…'); if (d.error) return `<div class="muted">${K.err(d.error)}</div>`;
    return `<div class="display log h260 flush" tabindex="0"><div>${esc((d.command || []).map((c, i) => (i ? c : c.split(/[\\/]/).pop())).join(' '))}</div><div>&nbsp;</div>${K.consoleHtml(d, 12)}</div>`; };
  /* The dashboard keeps no notes of a session: the experiment's own notes are on General. */
  /* A session's notes are a file beside its run folder (GET/POST /api/data/notes). What is typed and not yet saved is kept through a redraw. */
  const drafts = (K.noteDrafts = K.noteDrafts || {});
  B.sessionNotes = (s) => { if (!s.hasData) return '<p class="muted">Notes are kept with a session’s data, and this one saved none.</p>';
    const d = K.need(`/api/data/notes?${K.runQuery(s)}`); if (!d) return K.loading('Reading the notes…'); if (d.error) return `<div class="muted">${K.err(d.error)}</div>`;
    const text = s.id in drafts ? drafts[s.id] : d.text.replace(/\n$/, '');
    return `<label class="f"><span>Notes</span><textarea name="notes-${s.id}" data-notes="${esc(s.id)}" maxlength="20000" placeholder="What happened in this session…">${esc(text)}</textarea></label><div class="row end"><span class="small muted">${d.saved ? `Saved ${K.date(d.saved)} ${K.time(d.saved)} in <span class="mono">${esc(d.name)}</span>` : 'Nothing saved yet'}</span>${act('Save notes', 'notes-save', s.id)}</div>`; };
  document.addEventListener('input', (e) => { const t = e.target; if (t.dataset && t.dataset.notes) drafts[t.dataset.notes] = t.value; });
  const col = (t, n) => t.columns.indexOf(n);
  const trialStats = (t) => { const ok = col(t, 'success'), rt = col(t, 'rt_ms'), rw = col(t, 'rewarded');
    /* Rewarded is counted over the trials that say true or false; one that says neither was not judged. */
    const judged = rw < 0 ? [] : t.rows.map((r) => String(r[rw]).toLowerCase()).filter((x) => x === 'true' || x === 'false');
    const rts = rt < 0 ? [] : t.rows.map((r) => parseFloat(r[rt])).filter((x) => Number.isFinite(x)).sort((x, y) => x - y);
    const mid = rts.length ? (rts.length % 2 ? rts[(rts.length - 1) / 2] : (rts[rts.length / 2 - 1] + rts[rts.length / 2]) / 2) : null;
    return {n: t.rows.length, ok: ok < 0 ? null : t.rows.filter((r) => String(r[ok]).toLowerCase() === 'true').length, rt: mid, rewarded: judged.length ? {n: judged.filter((x) => x === 'true').length, of: judged.length} : null}; };
  /* A run stopped before its first trial has no trials table: say so rather than ask for a file that is not there. */
  B.table = (s, kind) => (kind === 'trials' && s.noTable ? {error: 'This session saved no trials table.'} : K.need(`/api/data/table?project=${encodeURIComponent(proj.id)}&root=${encodeURIComponent(s.root)}&runs=${encodeURIComponent(s.dataId)}&kind=${kind}`));
  B.sessionDials = (s) => { if (!s.hasData) return '<p class="muted">No trials file: this session recorded nothing.</p>';
    const t = B.table(s, 'trials'); if (!t) return K.loading('Reading the trials…');
    if (t.error || !t.rows) return `<div class="dials">${K.dial({fraction: 1, value: String(s.trials), label: 'Trials'})}</div><p class="small muted">${esc(t.error || 'The trials file could not be read.')}</p>`;
    const st = trialStats(t), fr = K.need(`/api/data/table?project=${encodeURIComponent(proj.id)}&root=${encodeURIComponent(s.root)}&runs=${encodeURIComponent(s.dataId)}&kind=frames`);
    const dc = fr && fr.columns ? col(fr, 'dropped') : -1, drops = dc < 0 ? null : fr.rows.filter((r) => String(r[dc]).toLowerCase() === 'true').length;
    return `<div class="dials">${st.ok == null ? K.dial({fraction: 1, value: String(st.n), label: 'Trials'}) : K.dial({fraction: st.n ? st.ok / st.n : 0, value: (st.n ? Math.round((100 * st.ok) / st.n) : 0) + '%', label: `Correct (${st.ok} of ${st.n})`})}${st.rt == null ? '' : K.dial({fraction: st.rt / 500, value: String(Math.round(st.rt)), label: 'Median RT (ms)'})}${st.rewarded ? K.dial({fraction: st.rewarded.n / st.rewarded.of, value: Math.round((100 * st.rewarded.n) / st.rewarded.of) + '%', label: `Rewarded (${st.rewarded.n} of ${st.rewarded.of})`}) : ''}${drops == null ? '' : K.dial({fraction: fr.total ? Math.min(1, (drops / fr.total) * 20) : 0, value: String(drops), label: `Dropped frames (${fr.total ? ((100 * drops) / fr.total).toFixed(1) : 0}%)`})}</div><p class="small muted">From the session’s trials and frames files.</p>`; };
  const figName = (i) => String(i.name || i).split('/').pop().replace(/\.\w+$/, '');
  B.sessionFigures = (s) => { if (!s.hasData) return '<p class="muted">No figures: this session recorded nothing.</p>';
    const d = K.dataDetail(s); if (!d) return K.loading('Reading the figures…'); if (d.error) return `<div class="muted">${K.err(d.error)}</div>`;
    if (!d.images.length) return '<p class="muted">This session saved no figure.</p>';
    const fig = (i) => `<figure class="figure"><img src="${esc(K.fileUrl(s, i.name || i))}" alt="Figure ${esc(figName(i))} of ${esc(s.name)}" loading="lazy" tabindex="0" role="button" data-large="${esc(figName(i))}" title="Open at full size"><figcaption><b>${esc(figName(i))}</b></figcaption></figure>`;
    /* One picture per figure: the PNG where a figure was saved in two formats. */
    const byName = new Map(); d.images.forEach((i) => { const n = figName(i); if (!byName.has(n) || /\.png$/i.test(String(i.name || i))) byName.set(n, i); });
    const imgs = [...byName.values()], first = imgs.slice(0, 2), rest = imgs.slice(2);
    return `${first.map(fig).join('')}${rest.length ? `<details class="fold"><summary>The other saved figures (${rest.length})</summary><div class="stack tight">${rest.map(fig).join('')}</div></details>` : ''}`; };
  /* What a launch itself saved (Demo's screenshots, Record movies' clips), and the saved monitor page. */
  B.sessionMedia = (s, now) => { const d = now || (s.launch ? K.need(`/api/runs/${s.launch}`) : null), arts = (d && d.artifacts) || [];
    const url = (a) => `/media/${s.launch}/${String(a.path || a.name || a).split('/').map(encodeURIComponent).join('/')}?token=${encodeURIComponent(window.Boot.token())}`;
    const one = (a) => { const n = String(a.path || a.name || a); return /\.(png|jpe?g|gif|webp)$/i.test(n) ? `<figure class="figure"><img src="${esc(url(a))}" alt="${esc(n)}" loading="lazy" tabindex="0" role="button" data-large="${esc(n)}" title="Open at full size"><figcaption><b>${esc(n)}</b></figcaption></figure>` : /\.(mp4|webm|mov)$/i.test(n) ? `<figure class="figure"><video src="${esc(url(a))}" controls preload="metadata"></video><figcaption><b>${esc(n)}</b></figcaption></figure>` : `<p><a class="mono" href="${esc(url(a))}" target="_blank" rel="noopener">${esc(n)}</a></p>`; };
    return `${s.launch && d === undefined ? K.loading('Reading the media…') : arts.length ? arts.map(one).join('') : `<p class="muted">${s.hasData ? 'No screenshots or movies: this mode saved none.' : 'No media.'}</p>`}${s.hasData && s.page ? `<div class="row">${act('Open saved live monitor', 'open-page', s.id)}</div>` : ''}`; };
  /* What a session paid through the reward line, trial by trial (workspace_juice.js draws it). */
  B.sessionJuice = (s) => { const d = s.hasData ? K.dataDetail(s) : null, j = d && d.juice; if (!j || !j.form) return '';
    return j.form === 'juice' ? `<div data-mount="juice" data-arg="${esc(s.id)}"></div>` : j.form === 'empty' ? '<p class="muted">The reward line was open; no juice was delivered.</p>' : ''; };
  /* What the dashboard itself kept of the launch (run.json, launch.json, the rig and parameter files it ran with, console.log), each readable as text. */
  B.sessionRecords = (s) => { const files = (s.raw && s.raw.files) || []; if (!s.launch || !files.length) return '';
    return `<div class="row" role="group" aria-label="Launch records">${files.map((n) => `<button type="button" class="key small mono" data-act="open" data-name="launch-text" data-arg="${esc(s.id + '|' + n)}">${esc(n)}</button>`).join('')}</div>`; };
  B.sessionFiles = (s) => { if (!s.hasData) return '<p class="muted">No data files.</p>'; const d = K.dataDetail(s); if (!d) return K.loading('Reading the files…'); if (d.error) return `<div class="muted">${K.err(d.error)}</div>`;
    const trials = d.tables.find((t) => t.kind === 'trials');
    return `<div class="row">${trials ? `<a class="key" href="${esc(K.fileUrl(s, trials.name, true))}" download>Download trials (CSV)</a>` : ''}${act('Copy folder path', 'copy', d.path || s.rootPath + '/' + s.dataId)}</div><p class="mono small wrap">${esc(d.path || s.rootPath + '/' + s.dataId)}</p>
    <details class="fold"><summary>${d.files.length} files${d.files_capped ? ' (the first of more)' : ''}</summary><div class="tablewrap"><table class="tbl"><thead><tr><th>File</th><th class="num">Size</th><th><span class="sr">Open</span></th></tr></thead><tbody>${d.files.map((x) => `<tr><td class="mono"><a href="${esc(K.fileUrl(s, x.name, true))}" download>${esc(x.name)}</a></td><td class="num">${K.size(x.size)}</td><td>${d.texts.includes(x.name) ? `<button type="button" data-act="open" data-name="text" data-arg="${esc(s.id + '|' + x.name)}">Read</button>` : ''}</td></tr>`).join('')}</tbody></table></div></details>`; };
  /* A table as GET /api/data/table gives it: the first n rows and 7 columns here, all of it in the table viewer. */
  B.tableView = (t, n = 8, what = '') => { if (!t) return K.loading('Reading the table…'); if (t.error) return `<div class="muted">${K.err(t.error)}</div>`; const cols = t.columns.slice(0, 7), shown = Math.min(n, t.rows.length);
    return `<div class="tablewrap"><table class="tbl data"><caption class="sr">${esc(t.kind)} table</caption><thead><tr>${cols.map((c) => `<th>${esc(c)}</th>`).join('')}</tr></thead><tbody>${t.rows.slice(0, n).map((r) => `<tr>${cols.map((c, i) => `<td class="num">${esc(String(r[i]).slice(0, 14))}</td>`).join('')}</tr>`).join('')}</tbody></table></div><p class="small muted">${shown} of ${t.total} rows, ${cols.length} of ${t.columns.length} columns${what ? ` (${esc(what)})` : ''}.${t.capped ? ` Only the first ${t.limit} rows were read.` : ''}${(t.problems || []).map((x) => ' ' + esc(x.message || x)).join('')}</p>`; };
  B.tablePreview = (kind = 'trials', n = 8, s = K.recorded) => (s && s.hasData ? B.tableView(B.table(s, kind), n, s.name) : '<p class="muted">No session with data yet.</p>');
  B.sessionTables = (s) => { const d = K.dataDetail(s); if (!d || d.error) return ''; return `<div class="row" data-ptabs>${d.tables.map((t) => `<button type="button" class="tag mono" data-act="open" data-name="table" data-arg="${esc(s.id + '|' + t.kind)}">${esc(t.kind)}</button>`).join('')}</div>${B.tablePreview('trials', 6, s)}`; };
  const servers = () => fx.servers.servers || [];
  /* An rsync server's own terminal line: the SSH connection its uploads ride is opened once, by hand. */
  B.openCommand = (s) => (s && s.protocol === 'rsync' && s.openCommand ? `<div class="opencmd stack tight"><p class="small muted flush">Open the connection once in a terminal on this machine, then upload:</p><div class="row"><code class="mono small wrapany">${esc(s.openCommand)}</code><button type="button" class="key small" data-act="do" data-do="copy" data-arg="${esc(s.openCommand)}" data-msg="Command copied">Copy</button></div></div>` : '');
  B.serverPick = (name = 'up-server') => f('Server', `<select name="${name}" data-up-server>${K.opts(servers().map((x) => [x.id, `${x.name} · ${x.protocol === 'local' ? 'folder' : x.protocol}`]), fx.servers.default || (servers()[0] || {}).id)}</select>`);
  /* The upload in progress (GET /api/upload/job), wherever an Upload block is drawn. */
  /* The box is named for what it uploads, so a redraw can put what it was asking (shell: asking) back where it was. */
  B.uploadJob = (of = 'all') => `<div class="up-host" data-upload-job aria-live="polite"><div data-up-progress></div><div data-up-box="${esc(of)}"></div></div>`;
  B.sessionUpload = (s) => { if (!s.hasData) return '<p class="muted">Nothing to upload.</p>';
    if (!servers().length) return `<div class="stack tight"><p>${K.lamp(s.upload ? 'live' : 'warn', s.upload ? 'Uploaded' : 'Not uploaded')}</p><p class="muted">No upload server yet. <a href="#/settings/servers">Add one in Settings, Servers.</a></p></div>`;
    if (!s.upload) return `<div class="stack tight"><p>${K.lamp('warn', 'Not uploaded')}</p>${B.serverPick()}<div class="row">${act('Upload this session', 'upload', s.id, B.orangeUpload ? 'primary' : '')}</div>${B.uploadJob(s.id)}</div>`;
    const rs = K.need(`/api/upload/receipts?${K.runQuery(s)}`), r = rs && rs.receipts ? rs.receipts[0] : null, u = s.upload;
    return `<div class="stack tight"><p>${K.lamp('live', u.verified === false ? 'Uploaded' : 'Uploaded and verified')}</p><dl class="kv"><dt>Server</dt><dd>${esc(u.server)}</dd><dt>Destination</dt><dd class="mono">${esc(u.destination)}</dd><dt>Files</dt><dd class="num">${esc(u.files)}</dd><dt>Finished</dt><dd class="num">${K.date(u.finished)} ${K.time(u.finished)}</dd>${r ? `<dt>Check</dt><dd>${esc(r.verify_method)}</dd>` : ''}</dl>
    ${r ? `<details class="fold"><summary>Receipt <span class="mono">${esc(r.file)}</span></summary><div class="tablewrap"><table class="tbl"><thead><tr><th>File</th><th class="num">Size</th><th>SHA-256</th></tr></thead><tbody>${r.files.slice(0, 8).map((x) => `<tr><td class="mono">${esc(x.path.split('/').slice(-2).join('/'))}</td><td class="num">${K.size(x.size)}</td><td class="mono">${esc(String(x.sha256 || '').slice(0, 12))}…</td></tr>`).join('')}</tbody></table></div><p class="small muted">${Math.min(8, r.files.length)} of ${r.files.length} files.</p></details>` : ''}
    <div class="row">${B.serverPick()}${act('Upload again', 'upload', s.id)}</div>${B.uploadJob(s.id)}</div>`; };
  B.dataFolders = (href) => { const roots = fx.data_roots, withData = K.sessions.filter((s) => s.hasData), left = withData.filter((s) => !s.upload).length;
    return `<div class="stack"><div class="grid2">${(roots.roots || []).map((r) => `<div class="well"><b>${esc(r.name)}</b> <span class="tag">${esc(r.kind)}</span><div class="mono small">${esc(r.path)}</div><div class="small muted">${withData.filter((s) => s.root === r.id).length} sessions with data</div></div>`).join('')}${(roots.missing || []).map((r) => `<div class="well"><b>${esc(r.name)}</b> <span class="tag">${esc(r.kind)}</span><div class="mono small">${esc(r.path)}</div><div class="small muted">Not created yet: no ${r.kind === 'real' ? 'Run experiment' : 'rehearsal'} session has been recorded.</div></div>`).join('')}</div>${(roots.problems || []).map((x) => `<div class="banner warn"><span class="lamp warn" aria-hidden="true"></span><div>${esc(x.message || x)}</div></div>`).join('')}
    <div class="row" data-filters="dataruns" role="group" aria-label="Filter data"><label class="f grow200"><span>Find</span><input type="search" data-f="q" name="q-data" autocomplete="off" placeholder="Subject, mode, date…"></label><label class="check"><input type="checkbox" data-f="notup" name="d-notup"> Not uploaded</label><span class="muted num" data-count></span></div>
    ${B.sessionsTable(href, 'dataruns', withData)}
    <div class="row">${key('Load and pool tables', 'pool')}${servers().length && left ? `${B.serverPick('up-all-server')}${act('Upload all not uploaded', 'upload-all')}` : ''}</div>${B.uploadJob()}</div>`; };

  /* ================= Experiments ================= */
  const env = () => (proj.available ? K.lamp('live', 'Environment ready') : K.lamp('bad', 'Environment not ready'));
  B.envLamp = env;
  /* Whether the experiment's alhazen writes a fact into session.json: yes, no (kept with the launch only), or not asked yet. */
  B.recorded = (v) => (v === true ? 'Recorded' : v === false ? `Not by this alhazen (${esc(proj.alhazen_version || 'version unknown')}); kept with each launch only` : 'Not known: open Project settings and save to ask it');
  B.projectSettings = () => `<div class="stack"><dl class="kv"><dt>Folder</dt><dd class="mono">${esc(proj.path)}</dd><dt>Short name</dt><dd class="mono">${esc(proj.slug || proj.name || '')}</dd><dt>Protocol version</dt><dd class="mono">${esc(proj.version ? `v${proj.version}` : `unknown: ${proj.version_error || 'not read'}`)}</dd><dt>Interpreter</dt><dd class="mono">${esc(proj.python || 'not found')}</dd><dt>Python</dt><dd class="num">${esc(String(proj.python_version || '–').split(' ')[0])}</dd><dt>alhazen</dt><dd class="num">${esc(proj.alhazen_version || '–')}</dd><dt>PsychoPy</dt><dd class="num">${esc(proj.psychopy_version || '–')}</dd><dt>Experimenter in session.json</dt><dd>${B.recorded(proj.records_experimenter)}</dd><dt>Age and sex in session.json</dt><dd>${B.recorded(proj.records_demographics)}</dd><dt>Protocol features</dt><dd>${(proj.capabilities || []).map((c) => `<span class="tag mono">${esc(c)}</span>`).join(' ') || 'none'}</dd><dt>Tasks</dt><dd>${(proj.tasks || []).map((t) => `<span class="mono">${esc(t.name || t)}</span>`).join(', ') || 'one task'} · parameter sets: ${(proj.parameter_sets || []).map((x) => esc(x.label)).join(', ') || 'none'}</dd><dt>Registered</dt><dd class="num">${proj.registered ? `${K.date(proj.registered)}, ${K.time(proj.registered)}` : '–'}</dd></dl>
    <div class="row">${key('Project settings…', 'project')}${act('Re-check environment', 'recheck')}</div></div>`;
  B.descNotes = () => `<form class="stack" data-meta>${f('Description', `<textarea name="exp-desc">${esc((proj.meta || {}).description || '')}</textarea>`, 'Shown in lists and on the Experiment Platform.')}${f('Notes', `<textarea name="exp-notes" placeholder="Lab notes for this experiment…">${esc((proj.meta || {}).notes || '')}</textarea>`)}<div class="row end">${act('Save', 'meta-save')}</div></form>`;

  /* ================= Machine ================= */
  const KINDS = {platform: 'Experiment Platform', server: 'Experiment Platform server', mana: 'Mana', local: 'Local platform'};
  const facts = (rows) => `<dl class="kv">${rows.filter((r) => r[1] != null && r[1] !== '').map(([k, v, mono]) => `<dt>${esc(k)}</dt><dd${mono ? ' class="mono"' : ''}>${esc(v)}</dd>`).join('')}</dl>`;
  const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
  const STATES = {connected: 'Connected', unreachable: 'Cannot be reached', 'signed-out': 'Signed out', expired: 'Token expired', unsupported: 'Connected, no account details', error: 'Not readable', 'not-read': 'Not read yet'};
  const PROTOS = {sftp: 'SFTP', rsync: 'rsync over SSH', local: 'A folder on the machine'}, PROVIDERS = {anthropic: 'Anthropic', openai: 'OpenAI', google: 'Google'};
  B.account = () => { const A = fx.account, s = A.summary, lib = A.library, links = A.links || {};
    const link = (k, t) => (links[k] ? `<a class="key" href="${esc(links[k])}" target="_blank" rel="noopener">${t}</a>` : '');
    if (!A.configured || !lib) return `<div class="stack"><div class="banner"><span class="lamp off" aria-hidden="true"></span><div>${esc(A.message || 'No library is connected, so there is no account to show.')}</div></div><div class="row">${key('Connect a library…', 'library-connect')}${act('Refresh', 'account-refresh')}</div></div>`;
    const when = (t) => (t ? `${K.date(t)} ${K.time(t)}` : null), a = (s && s.account) || {}, m = s && s.machine, sv = (s && s.uploadServers) || {}, ai = (s && s.ai) || {}, gh = (s && s.githubTokens) || {}, rg = (s && s.rigConfigs) || {}, ls = (s && s.listings) || {}, mana = lib.kind === 'mana';
    /* A list of named things kept on the account, each with its details and the default marked (v3.10.0's lists). */
    const list = (items, none) => (items.length ? items.map(([n, d, def]) => `${n || '—'}${d ? ` (${d})` : ''}${def ? ' · default' : ''}`).join('; ') : none);
    const shared = [ls.public ? `${ls.public} public` : '', ls.people ? `${ls.people} shared with people` : '', ls.private ? `${ls.private} only you` : ''].filter(Boolean).join(', ');
    const state = A.state === 'connected' ? `Connected to ${lib.label || 'the library'}${lib.readAt ? `. Last synced ${when(lib.readAt)}` : ''}.` : A.state === 'unsupported' ? `${A.message}. Showing the connection only.`.replace(/\.\./g, '.') : `${A.message || 'The account could not be read.'}${A.stale && lib.readAt ? ` Showing what it said on ${when(lib.readAt)}.` : ''}`;
    return `<div class="stack"><p class="muted">Read only here: change anything on the platform. Passwords, keys and tokens are never shown.</p><div class="banner${A.state === 'connected' ? '' : ' warn'}" data-account-state><span class="lamp ${A.state === 'connected' ? 'live' : 'warn'}" aria-hidden="true"></span><div>${esc(state)}</div></div>
      ${mana ? '<p class="note flush"><span class="lamp off" aria-hidden="true"></span><span>Account settings live on the Mana platform page (Alhazen Experiment Platform in Mana). Mana’s library shares who you are and what you keep there; upload servers stay on this machine (Settings, Upload servers).</span></p>' : ''}
      <h3>Library</h3>${facts([['Platform', lib.label], ['Kind', KINDS[lib.kind] || lib.kind], ['Address', lib.address, 1], ['Connection', STATES[A.state] || A.state], ['Last synced', when(lib.readAt) || 'Not yet'], ['Copies read', when(lib.copiesReadAt)], ['Link expires', when(lib.expires)], ['Copies folder', lib.copies, 1]])}
      ${s ? `<h3>Account</h3>${facts([['Name', a.name], ['Username', a.username], ['Email', a.email], ['Lab', a.affiliation], ['Account id', a.uid, 1], ['Created', when(a.created)], ['Role', a.role]])}
      <h3>This machine</h3>${facts(m ? [['Name', m.name], ['Machine id', m.id, 1], ['Added', when(m.created)], ['Token', m.token && m.token.name], ['Token used', when(m.token && m.token.lastUsed)]] : [['Name', lib.machine || K.machine], ['As the account sees it', lib.kind === 'local' ? 'The local platform’s own machine; it has no machine token' : 'Not named by the platform']])}
      <h3>Kept on the account</h3>${facts([['Upload servers', sv.kept ? list((sv.servers || []).map((x) => [x.name, [PROTOS[x.protocol] || x.protocol, x.host].filter(Boolean).join(' · '), x.default]), 'None on the account.') : mana ? 'Not kept in Mana: this machine keeps its own.' : 'This platform keeps no upload servers.'], ['Rig configs', rg.kept ? `${plural(rg.configs || 0, 'config', 'configs')} on ${plural(rg.machines || 0, 'machine', 'machines')}` : 'Not kept'], ['AI providers', ai.kept ? list((ai.providers || []).map((x) => [PROVIDERS[x.provider] || x.provider, x.model, x.default]), 'No provider key saved.') : mana ? 'Not kept in Mana.' : 'This platform keeps no AI provider keys.'], ['GitHub tokens', gh.kept ? list((gh.tokens || []).map((x) => [x.repo, x.updated ? `saved ${when(x.updated)}` : '', false]), 'No GitHub token saved.') : mana ? 'Not kept in Mana.' : 'This platform keeps no GitHub tokens.'], ['My experiments', plural(s.copies || 0, 'copy', 'copies')], ['Listings', `${ls.total || 0}${shared ? ` (${shared})` : ''}`]])}` : '<p class="muted">This platform does not describe the account to a dashboard yet.</p>'}
      <div class="row">${link('account', 'Open account on the platform')}${link('library', 'Open the library')}${link('machine', 'This machine on the platform')}${link('servers', 'Upload servers on the platform')}${link('ai', 'AI providers on the platform')}${link('github', 'GitHub tokens on the platform')}${link('experiments', 'Rigs and experiments on the platform')}${act('Refresh', 'account-refresh')}</div></div>`; };
  B.machineIntro = () => { const d = fx.system.disk; return `<p class="muted">Machine <b>${esc(K.machine)}</b> · alhazen <span class="num">${esc(fx.system.alhazen)}</span>${d ? ` · <span class="num">${Math.round(d.free / 1e9)} GB</span> free` : ''}</p>`; };
})();
