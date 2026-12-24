/* Round 4 shell: the old dashboard's organization (sidebar tree, Settings
 * menu, breadcrumb, one form "Configure a run", Run output) in the Rams +
 * Signal look. One implementation for the three round 4 prototypes, which
 * differ only in how they lay out the Run page:
 *
 *   S4.mount({n, name, startSub, run(ctx) -> html})
 *   S4.form({cols, head})  the form, in one column or two
 *   S4.launch(layout)      estimate, summary, reason, Simulate first, Start/Stop
 *                          layout: 'row' | 'end' | 'head'
 *   S4.output({...})       the Run output block; S4.recent() the Recent runs
 *
 * mount({menu: true, live(ctx) -> html}) swaps the sidebar's Run and History
 * for the round 2 Signal menu: Session setup, Live session, Sessions, Results
 * (routes #/setup, #/live, #/sessions, #/results).
 *
 * mount({ui: window.U5}) is idea 1b's component layer (ui5.js): the shell
 * hands it the open-state keys of the address and uses its menu for Settings.
 *
 * Needs fixtures.js, kit.js, live.js and blocks.js before it. */
(function () {
  'use strict';
  const fx = window.FX, K = window.K, B = window.B, Live = window.Live, esc = K.esc, proj = K.proj;
  const S4 = (window.S4 = {});
  const f = B.f, say = B.say, key = B.key;
  /* The run this page shows: the one in progress, else the one started from it. */
  const cur = () => K.sessions.find((x) => x.launch === run.id) || null;
  const refused = () => { const s = cur(); return s && s.failure && s.failure.kind === 'refused' ? s : null; };
  const shown = () => cur() || K.recorded || K.last;
  const panel = (t, b, cls = '', head = '') => `<section class="panel ${cls}">${head ? `<div class="panel-head"><h2>${t}</h2>${head}</div>` : `<h2>${t}</h2>`}${b}</section>`;
  const sub = (t, b) => `<div class="sub">${t ? `<h3>${t}</h3>` : ''}${b}</div>`;
  const svg = (d) => `<svg viewBox="0 0 20 20" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">${d}</svg>`;
  const IC = {
    general: svg('<circle cx="10" cy="10" r="7"/><path d="M10 9.2v4.6M10 6.3v.1"/>'),
    run: svg('<path d="M6.5 4.5l9 5.5-9 5.5z"/>'),
    data: svg('<ellipse cx="10" cy="5.5" rx="6" ry="2.5"/><path d="M4 5.5v9c0 1.4 2.7 2.5 6 2.5s6-1.1 6-2.5v-9M4 10c0 1.4 2.7 2.5 6 2.5s6-1.1 6-2.5"/>'),
    history: svg('<circle cx="10" cy="10" r="7"/><path d="M10 6v4l2.5 2"/>'),
    gear: svg('<circle cx="10" cy="10" r="2.6"/><path d="M10 2.5v2.2M10 15.3v2.2M2.5 10h2.2M15.3 10h2.2M4.7 4.7l1.6 1.6M13.7 13.7l1.6 1.6M4.7 15.3l1.6-1.6M13.7 6.3l1.6-1.6"/>'),
    plus: svg('<path d="M10 4.5v11M4.5 10h11"/>'),
    side: svg('<rect x="2.5" y="3.5" width="15" height="13" rx="2.5"/><path d="M7.5 3.5v13"/>'),
    overview: svg('<rect x="3" y="3.5" width="5.5" height="5.5" rx="1.2"/><rect x="11.5" y="3.5" width="5.5" height="5.5" rx="1.2"/><rect x="3" y="11.5" width="5.5" height="5.5" rx="1.2"/><rect x="11.5" y="11.5" width="5.5" height="5.5" rx="1.2"/>'),
    exp: svg('<path d="M3 6.5A1.5 1.5 0 0 1 4.5 5h3l1.5 2h6.5A1.5 1.5 0 0 1 17 8.500v6a1.5 1.5 0 0 1-1.5 1.5h-11A1.5 1.5 0 0 1 3 14.500z"/>'),
    play: '<svg viewBox="0 0 20 20" width="16" height="16" fill="currentColor" aria-hidden="true" focusable="false"><path d="M6 3.8l10 6.2-10 6.2z"/></svg>',
    stop: '<svg viewBox="0 0 20 20" width="16" height="16" fill="currentColor" aria-hidden="true" focusable="false"><rect x="5" y="5" width="10" height="10" rx="1.5"/></svg>',
  };
  const MARK = '<svg class="brandmark" viewBox="0 0 64 64" aria-hidden="true" focusable="false"><path class="mark-ink" d="M7.83 56.61L11.81 49.72L11.98 49.52L12.21 49.35L12.38 49.28L12.64 49.24L20.6 49.24L16.62 42.35L16.55 42.2L16.51 42.01L16.5 41.82L16.53 41.64L16.62 41.39L26.31 24.61L26.49 24.39L26.73 24.23L26.92 24.16L27.12 24.13L27.41 24.16L27.6 24.23L27.77 24.33L27.92 24.47L28.02 24.61L37.41 40.87L44.77 40.87L27.17 10.39L4.15 50.24ZM55.59 57.61L59.27 51.24L13.24 51.24L9.57 57.61ZM26.59 40.87L30.85 33.5L27.17 27.13L19.23 40.87Z"/><path class="mark-face" d="M22.91 49.24L59.27 49.24L36.26 9.39L28.9 9.39L47.38 41.39L47.45 41.55L47.49 41.75L47.5 41.95L47.46 42.14L47.34 42.41L47.14 42.64L46.89 42.79L46.7 42.85L46.52 42.87L19.23 42.87Z"/></svg>';
  /* The ring round the mark: it turns while something is read (body.is-loading, workspace_boot.js). */
  const RING = '<svg class="brandring" viewBox="0 0 40 40" aria-hidden="true" focusable="false"><circle cx="20" cy="20" r="18.75"/></svg>';

  /* ---- Routes: every state is in the hash; the theme is in the query string ---- */
  let cfg = {}, ctx = {parts: ['run'], q: new URLSearchParams(), p0: 'run', state: 'ready'};
  const run = (S4.run = {state: 'ready', id: '', key: '', href: '', at: 0, fresh: false, confirm: false, starting: false, stopping: false});
  const STATES = ['running', 'done', 'refused', 'stopped'];
  /* Route names: the old menu's Run and History, or the Session menu's pages. */
  const RP = () => (cfg.menu ? 'setup' : 'run'), HP = () => (cfg.menu ? 'sessions' : 'history'), HN = () => (cfg.menu ? 'Sessions' : 'History');
  const onRun = (p0) => p0 === RP() || (!!cfg.menu && p0 === 'live');
  const rec = (s) => `#/${HP()}/${s.id}`;
  const parse = () => { const raw = (location.hash || '#/').slice(1) || '/'; const [path, qs] = raw.split('?'); return {path, parts: path.split('/').filter(Boolean), q: new URLSearchParams(qs || '')}; };
  S4.href = (path, params = {}) => { const q = new URLSearchParams(); for (const [k, v] of Object.entries(params)) if (v != null && v !== '' && v !== false) q.set(k, v === true ? '1' : v); /* The open experiment is part of every address but Overview's (Boot.target). */
    if (window.Boot.project && path !== '/overview' && !q.has('project')) q.set('project', window.Boot.project);
    const s = q.toString(); return '#' + path + (s ? '?' + s : ''); };
  /* The Run page's address with some parameters changed (null removes one). */
  S4.runHref = (changes = {}, subPath) => {
    const cur = onRun(ctx.p0) ? Object.fromEntries(ctx.q) : {};
    const sp = subPath === undefined ? (ctx.p0 === RP() && ctx.parts[1] ? ctx.parts[1] : '') : subPath;
    return S4.href('/' + (onRun(ctx.p0) ? ctx.p0 : RP()) + (sp ? '/' + sp : ''), Object.assign(cur, changes));
  };
  const hashNow = () => (cfg.ui ? cfg.ui.clean(location.hash) : location.hash);
  /* Drawing the same page again is not a move to another: the page keeps its place. */
  /* What was typed and not saved is not lost to a redraw: the page's own text boxes get it back, with the caret, and a redraw
   * nobody asked for (bg: something read arrived, a run ended) leaves a dialog that holds edits as it is (U.close). A box that
   * holds the keyboard keeps it though nothing is typed in it yet (or what was is its draft, drawn as its own): what is typed next goes in it. */
  /* A choice of the session's form is taken when its box is left. One being typed when the page is drawn again is taken then, so the form drawn holds it and the box keeps the caret. */
  const BOUND = 'main input[data-bind][name]:not([type=checkbox]):not([type=radio])';
  const takeBound = () => { let any = false; document.querySelectorAll(BOUND).forEach((n) => { if (n.disabled || n.readOnly || n.value === n.defaultValue) return; K.setup[n.dataset.bind] = n.value; any = true; }); if (any) K.store.set('setup.' + proj.id, K.setup); };
  const TYPED = 'main textarea[name], main input[type=text][data-keep][name], ' + BOUND;
  const typed = () => { const seen = {}; return [...document.querySelectorAll(TYPED)].map((n) => { const i = (seen[n.name] = (seen[n.name] || 0) + 1) - 1; const same = n.value === n.defaultValue, focus = n === document.activeElement; return n.disabled || n.readOnly || (same && !focus) ? null : {name: n.name, i, value: n.value, same, focus, a: n.selectionStart, b: n.selectionEnd, top: n.scrollTop}; }).filter(Boolean); };
  const retype = (was) => { for (const t of was) { const n = [...document.querySelectorAll(TYPED)].filter((x) => x.name === t.name)[t.i]; if (!n || n.disabled || n.readOnly || n.value !== n.defaultValue) continue; if (!t.same) n.value = t.value; n.scrollTop = t.top; if (t.focus && !document.querySelector('dialog[open]')) { n.focus({preventScroll: true}); try { n.setSelectionRange(t.a, t.b); } catch { /* not a text control */ } } } };
  /* Nor is what an upload is asking (trust this host, a code, the preview's Upload now): its box, with its keys, goes back where the redraw left an empty one. */
  const UPBOX = 'main [data-up-box]';
  const asking = () => [...document.querySelectorAll(UPBOX)].filter((n) => n.dataset.upBox && n.firstChild);
  const reask = (was) => { for (const old of was) { const n = [...document.querySelectorAll(UPBOX)].find((x) => x.dataset.upBox === old.dataset.upBox); if (n && n !== old && !n.firstChild) n.replaceWith(old); } };
  function keepLaunchBlocker(launch) {
    const details = launch.querySelector('.launch-blocker details');
    const summary = details?.querySelector('summary');
    if (!summary) return () => {};
    const {open} = details, reason = summary.textContent, focused = document.activeElement === summary;
    return (next) => {
      const details = next?.querySelector('.launch-blocker details');
      const summary = details?.querySelector('summary');
      if (!summary) return;
      details.open = open && summary.textContent === reason;
      if (focused && !document.querySelector('dialog[open]')) summary.focus({preventScroll: true});
    };
  }
  const rerender = (bg) => {
    K._nav = false;
    const was = typed(), asked = asking(), hash = hashNow();
    const typedFold = '#launch-form details.typed';
    const subjectOpen = document.querySelector(typedFold)?.open;
    const launches = [...document.querySelectorAll('main [data-launch]')].map((n) =>
      [n.dataset.launch, keepLaunchBlocker(n)]);
    takeBound();
    K._bg = bg === true;
    try { window.dispatchEvent(new HashChangeEvent('hashchange')); } finally { K._bg = false; }
    const subject = hashNow() === hash && document.querySelector(typedFold);
    if (subjectOpen && subject) subject.open = true;
    retype(was); reask(asked);
    if (hashNow() === hash) {
      for (const [layout, restore] of launches) restore(document.querySelector(`main [data-launch="${layout}"]`));
    }
  };
  const replaceHash = (href) => { if (location.hash === href) rerender(); else location.replace(href); };
  const quiet = (href) => { try { history.replaceState(null, '', href); } catch { /* file:// in some browsers */ } const p = parse(); ctx.q = p.q; if (onRun(ctx.p0) && run.state !== 'ready') run.href = hashNow(); };
  const mmss = (s) => { s = Math.max(0, Math.floor(s)); return String(Math.floor(s / 60)).padStart(2, '0') + ':' + String(s % 60).padStart(2, '0'); };
  const when = (iso) => `${K.date(iso)}, ${K.time(iso)}`;
  const whenShort = (iso) => `${K.date(iso).replace(/ \d{4}$/, '')}, ${K.time(iso)}`;
  const runTag = (s) => (s.failure && s.failure.kind === 'refused' ? '<span class="tag bad">Refused</span>' : K.statusTag(s));

  /* ---- What the form would start ---- */
  const S = () => K.setup;
  const usesWho = (m = S().mode) => ['run', 'test', 'simulate', 'training'].includes(m);
  const usesParams = (m = S().mode) => ['run', 'test', 'simulate', 'demo', 'movie'].includes(m);
  const isScript = (m) => (proj.scripts || []).some((x) => x.id === m);
  const subjectText = () => (S().usubject ? 'sub-' + S().usubject : S().subject ? 'sub-' + S().subject : 'no subject');
  S4.summary = () => {
    const parts = [K.mode(S().mode).label];
    if (usesParams() && S().paramSet) parts.push(S().paramSet);
    if (S().rig) parts.push(S().rig);
    if (usesWho()) parts.push(`${subjectText()}, session ${S().sessionNo}`);
    return parts.join(' · ');
  };
  /* The same line for the run on the page, from its own record, not from the form. */
  S4.ranSummary = () => {
    const x = cur();
    if (!x) return S4.summary();
    const parts = [x.modeLabel];
    if (x.paramSet) parts.push(x.paramSet);
    if (x.rig) parts.push(x.rig);
    if (x.subject) parts.push(`sub-${x.subject}, session ${x.ses}`);
    return parts.join(' · ');
  };
  /* Why Start cannot go, in plain words, naming the stage to fix. */
  /* What the backend would refuse this launch for (workspace_gate.js). The estimate speaks for the form's own mode only. */
  /* Whether a launch of this mode opens a fullscreen PsychoPy window on the rig's display. */
  S4.fullscreen = (m = S().mode) => { const s = S(), r = K.rig(s.rig), v = (m !== 'measure' && K.tempRig && K.tempRig.name === r.name ? K.tempRig.values : r.values) || {}, backend = (v.display || {}).backend;
    const as = m === 'training' ? (s.rehearse ? 'simulate' : 'run') : m;
    const opens = ['demo', 'measure'].includes(as) || (['test', 'run', 'simulate'].includes(as) && !(as === 'simulate' && s.headless) && (backend || 'psychopy') === 'psychopy');
    return opens && !s.windowed && (v.monitor || {}).fullscreen !== false; };
  S4.gate = (m = S().mode) => window.Gate.refusal({usesRig: !isScript(m) && K.rigs.length > 0, rigLine: K.rigProblem(S().rig), displayLine: K.displayProblem(S().rig, m !== 'measure'), fullscreen: S4.fullscreen(m),
    estimate: m === S().mode && S4.est && !S4.est.pending && S4.est.key === JSON.stringify(S4.draft()) ? S4.est.answer : null});
  S4.blocker = (m = S().mode) => {
    const s = S(), other = fx.experiments.active && !K.sessions.some((x) => x.launch === fx.experiments.active);
    if (!proj.id) return B.remote().add ? `No experiment from your library is on this machine. ${B.remote().add}` : 'No experiment is registered yet. Register one with the + beside Experiments.';
    if (!proj.available) return `${proj.title}’s environment is not ready${proj.error ? ': ' + proj.error : ''}. See General, Project settings.`;
    if (other) { const why = ((fx.experiments.runs || []).find((r) => r.id === fx.experiments.active) || {}).watch_only;
      return why ? `Another experiment is running a session. ${why}` : 'Another experiment is running a session. Stop it first, or wait until it ends.'; }
    if (proj.tasks_error) return `Nothing can be launched until run.py’s task table (TASKS) can be read: ${K.errLine(proj.tasks_error)}`;
    if (!isScript(m) && !K.rigs.length) return 'This machine has no rig config yet. Add one in Settings, Rigs.';
    const gate = S4.gate(m); if (gate) return gate.reason;
    if (usesWho(m)) {
      if (!s.usubject && !s.subject && ['run', 'test'].includes(m)) return `${K.mode(m).label} needs a subject. Choose or type one in stage 2, Subject & session.`;
      if (!(Number(s.sessionNo) >= 1) || (cfg.ui && !Number.isInteger(Number(s.sessionNo)))) return `Session must be ${cfg.ui ? 'a whole number, ' : ''}1 or more. Fix it in stage 2, Subject & session.`;
      if (!s.usubject && (['run', 'test'].includes(m) || (m === 'training' && !s.rehearse)) && K.subjects.some((x) => x.code === s.subject) && !K.experimenters.some((x) => x.name === s.experimenter)) return 'Choose the experimenter who runs this session, in stage 2, Subject & session.';
      if (s.usubject && ['run', 'test'].includes(m) && !s.uinitials) return `${K.mode(m).label} needs the initials of sub-${s.usubject}. Type them in stage 2, Subject & session.`;
      const site = S4.site(); if (site && site.error) return site.error;
      if (site && proj.takes_site !== true) return `${proj.title}’s alhazen${proj.alhazen_version ? ` (${proj.alhazen_version})` : ''} does not take a recording site. Update it, or clear the Site fields in stage 2.`;
    }
    if (['test', 'simulate'].includes(m) && (!(Number(s.trials) >= 1) || (cfg.ui && !Number.isInteger(Number(s.trials))))) return `Trials per condition must be ${cfg.ui ? 'a whole number, ' : ''}1 or more. Fix it in stage 3, Run options.`;
    if (m === 'measure' && !(s.measurements || []).length) return 'Tick at least one measurement to run.';
    if (m === 'training' && !s.rehearse && !K.rig(s.rig).values.real_data) return K.rig(s.rig).training_refusal; /* the server's own words (machine_status), so the line is the one its estimate and the launch refuse with */
    if (m === 'run' && !K.rig(s.rig).values.real_data) return `Rig config “${s.rig}” keeps rehearsal data only, so it cannot collect a real session. Choose another in stage 4, Rig.`;
    return '';
  };
  /* What a launch without PsychoPy prints, said before the click (alhazen.display.psychopy_backend.PSYCHOPY_INSTALL
     and PSYCHOPY_INSTALL_UV; a Python test holds them together). */
  /* An experiment with no configs/calibration.yaml (or pinned to an alhazen from before presets) has none to choose. */
  const NOPRESETS = 'This experiment has no calibration presets (configs/calibration.yaml).';
  const NOPRESETS_MEANS = 'A run calibrates the eye tracker with the target its rig config names.';
  /* What the chosen subject's record says of age and sex, and whether this experiment's alhazen writes them, and the experimenter, into session.json. */
  S4.subjectFacts = (who, s, now = Date.now()) => {
    if (!who) return 'No subject is registered: add one on General, or type one below.';
    const sex = who.sex ? (((window.O5.sexes || {}).options || []).find((o) => o[0] === who.sex) || [0, who.sex])[1] : '', days = who.age_recorded ? (now - Date.parse(who.age_recorded)) / 86400000 : 0;
    const age = who.age == null ? 'age not recorded' : `${who.age} years (${who.age_recorded ? (days > 365 ? `entered ${who.age_recorded}, over a year ago: check it` : `entered ${who.age_recorded}`) : 'date entered not known'})`;
    const out = [`sub-${who.code}’s record: ${age}, ${sex ? `sex ${sex}` : 'sex not recorded'}.`], both = who.age == null && !who.sex, v = proj.alhazen_version;
    if (who.age == null || !who.sex) out.push(`Add ${both ? 'them' : 'it'} on General, or the session records ${both ? 'them' : 'it'} as not recorded.`);
    else if (proj.records_demographics === false) out.push(`${proj.title}’s alhazen (${v}) does not write age and sex into its session folders: they are kept with the launch only.`);
    else if (proj.records_demographics == null) out.push('Whether this experiment’s alhazen records age and sex is not known: open Project settings and save to ask it.');
    if (s && s.experimenter && proj.records_experimenter === false) out.push(`${proj.title}’s alhazen (${v}) does not record the experimenter in its session folders: the dashboard keeps it with the launch only. Update its alhazen to record it in session.json.`);
    else if (s && s.experimenter && proj.records_experimenter == null) out.push('Whether this experiment’s alhazen records the experimenter is not known: open Project settings and save to ask it. Until then it is kept with the launch only.');
    return out.join(' '); };
  S4.noPresets = () => (Object.keys(K.presets).length ? '' : NOPRESETS);
  const PSYCHOPY_INSTALL = 'pip install --upgrade "alhazen-vision"';
  const PSYCHOPY_INSTALL_UV = 'uv sync --locked --inexact';
  /* A launch that would open a PsychoPy window in an interpreter that has none: said, not refused (the run says it again). */
  /* What v3.10.0 reminded of before a start that touches a real subject. */
  S4.reminder = (m = S().mode) => (m === 'run' ? 'This mode records real subject data. Check the rig and subject ID before starting.' : m === 'training' && !S().rehearse ? 'Training drives the rig and pays juice on the stage’s success. Check the stage, the rig and the subject before starting.' : '');
  S4.caution = (m = S().mode) => { const s = S(), backend = ((K.rig(s.rig).values || {}).display || {}).backend;
    let as = m === 'training' ? (s.rehearse ? 'simulate' : 'run') : m;
    const needs = ['demo', 'measure'].includes(as) || (['test', 'run', 'simulate'].includes(as) && !(as === 'simulate' && s.headless) && backend === 'psychopy');
    if (!needs || !proj.id) return '';
    const opens = `${K.mode(m).label} opens a PsychoPy window`;
    if (!('psychopy_version' in proj)) return `${opens}. Whether this experiment’s interpreter (${proj.python}) has PsychoPy is unknown: it was registered before the dashboard checked. Save Project settings in General to check.`;
    if (proj.psychopy_version !== null) return '';
    return `${opens}, and this experiment’s interpreter (${proj.python}${proj.alhazen_version ? ` with alhazen ${proj.alhazen_version}` : ''}) has no PsychoPy, so the run will stop with an error. Update that environment (${PSYCHOPY_INSTALL_UV} in a project that pins alhazen 3.8.15 or later, or ${PSYCHOPY_INSTALL}), or choose another interpreter in General, Project settings.`; };
  /* What a launch of the form would run: POST /api/estimate is asked about it, and Start sends it with who. */
  /* Only Run, Test (without the mouse as gaze) and Training calibrate the eye tracker, and only on a rig that has one. */
  const tracked = () => { const r = K.rig(S().rig), v = K.tempRig && K.tempRig.name === r.name ? K.tempRig.values : r.values; return !!(v && v.devices && v.devices.eyetracker); };
  S4.calibrates = (m = S().mode) => ['run', 'test', 'training'].includes(m) && !(m === 'test' && S().mouseGaze) && !(m === 'training' && S().rehearse) && tracked();
  S4.keptTarget = () => { const k = K.presets[S().preset] ? S().preset : Object.keys(K.presets)[0]; return K.tempTarget && K.tempTargetOf === k ? K.tempTarget : null; };
  S4.draft = (m = S().mode) => {
    const s = S(), script = isScript(m), ps = (proj.parameter_sets || []).find((x) => x.label === s.paramSet), rig = K.rig(s.rig);
    const d = {project: proj.id, mode: m, task: script ? null : (ps && ps.task) || proj.default_task || null, parameter_set: !script && usesParams(m) && ps ? ps.label : null,
      trials: Number(s.trials), headless: m === 'simulate' && !!s.headless, mouse: m === 'test' && !!s.mouseGaze, extra_args: s.extra || ''};
    if (m === 'training' && s.ladder) Object.assign(d, {task: null, parameter_set: null, ladder: s.ladder, stage: s.stage || (((proj.ladders || []).find((l) => l.label === s.ladder) || {}).stages || [{}])[0].id || null, rehearse: !!s.rehearse, headless: !!s.rehearse && !!s.headless});
    if (m === 'measure') d.measurements = (proj.measurements || []).map((x) => x.key).filter((k) => (s.measurements || []).includes(k));
    /* A target kept with Use for this run is the preset's it was changed in: another preset chosen since runs as itself. */
    const kt = S4.keptTarget();
    if (S4.calibrates(m) && s.preset && K.presets[s.preset] && !kt) d.calibration_preset = s.preset;
    if (rig.id) { d.rig_config = rig.id; const v = K.tempRig && K.tempRig.name === rig.name ? JSON.parse(JSON.stringify(K.tempRig.values)) : null;
      if (m !== 'measure' && (v || (kt && S4.calibrates(m)))) { d.rig_values = v || JSON.parse(JSON.stringify(rig.values)); if (kt && S4.calibrates(m) && d.rig_values.devices && d.rig_values.devices.eyetracker) d.rig_values.devices.eyetracker.calibration_target = kt; } }
    /* The Run page's species choice goes into the session's own copy of the rig. "Not set" leaves the rig config as it is saved. */
    const tracker = ((d.rig_values || rig.values || {}).devices || {}).eyetracker;
    if (rig.id && m !== 'measure' && s.species && tracker && tracker.backend === 'viewpixx' && tracker.species !== s.species) {
      d.rig_values = d.rig_values || JSON.parse(JSON.stringify(rig.values));
      d.rig_values.devices.eyetracker.species = s.species;
    }
    if (usesParams(m) && K.tempParams && K.tempParamsOf === S().paramSet) d.parameters = K.tempParams;
    return d;
  };
  /* The Run page's recording site: null when every field is empty, {error} when it is not a site, else what the launch sends. */
  S4.site = () => { const v = K.site, num = (t) => (String(t).trim() === '' ? NaN : Number(t));
    if (![v.x, v.y, v.size, v.area, v.note].some((t) => String(t).trim())) return null;
    const x = num(v.x), y = num(v.y), size = num(v.size);
    const wrong = [!Number.isFinite(x) && 'x', !Number.isFinite(y) && 'y', !(size > 0) && 'size'].filter(Boolean);
    if (wrong.length) return {wrong, error: 'A recording site needs its RF centre (x and y) and a diameter above 0, in degrees. Fill them, or clear the Site fields, in stage 2.'};
    return {rf_center_dva: [x, y], rf_size_dva: size, area: String(v.area).trim(), note: String(v.note).trim()}; };
  /* Whose last site is shown: the subject the launch would name. */
  S4.siteSubject = () => { const s = S(); return s.usubject || s.subject || ''; };
  K.acts['r4-site-last'] = () => { const last = K.lastSite(S4.siteSubject()); if (!last) return; const v = last.site;
    Object.assign(K.site, {x: String(v.rf_center_dva[0]), y: String(v.rf_center_dva[1]), size: String(v.rf_size_dva), area: v.area || '', note: v.note || ''});
    document.querySelectorAll('[data-site]').forEach((n) => { n.value = K.site[n.dataset.site]; }); K.refresh(); };
  K.acts['r4-site-clear'] = () => { K.clearSite(); document.querySelectorAll('[data-site]').forEach((n) => { n.value = ''; }); K.refresh(); };
  /* The site fields to mark, with what each needs: the wrong ones the operator has been in, or all of them once a start was asked. */
  S4.siteErrors = () => { const set = S4.site(), needs = {x: 'RF centre x needs a number, in degrees.', y: 'RF centre y needs a number, in degrees.', size: 'RF diameter needs a number above 0, in degrees.'};
    return ((set && set.wrong) || []).filter((k) => K.siteTried || K.siteTouched.has(k)).map((k) => ({field: k, text: needs[k]})); };
  S4.request = (m = S().mode) => {
    const s = S(), d = S4.draft(m), script = isScript(m), rec = !s.usubject && usesWho(m) ? K.subjects.find((x) => x.code === s.subject) : null, who = K.experimenters.find((x) => x.name === s.experimenter);
    Object.assign(d, {subject: usesWho(m) && !rec ? s.usubject || '' : '', initials: usesWho(m) && !rec ? s.uinitials || '' : '', session: Number(s.sessionNo) || 1,
      seed: m === 'measure' || script || s.seed === '' || s.seed == null ? null : Number(s.seed), windowed: m !== 'movie' && !script && !!s.windowed,
      scale: Number(s.scale || 0.5), sheet: !!s.sheet, columns: s.columns ? Number(s.columns) : null, clips: String(s.clips || '').split(',').map((x) => x.trim()).filter(Boolean)});
    if (rec) d.subject_record = rec.id;
    if (usesWho(m) && who && rec) d.experimenter = who.id;
    if (usesWho(m) && !rec && s.uage) d.age = s.uage;
    if (usesWho(m) && !rec && s.usubject && s.usex) d.sex = s.usex;
    const site = usesWho(m) ? S4.site() : null; if (site && !site.error) d.site = site;
    if (['run', 'test', 'simulate', 'measure', 'training'].includes(m) && proj.live_streams) d.live_streams = {gaze_traces: !!s.gazeTraces, camera: !!s.camera};
    return d;
  };
  /* The duration estimate: asked again when what would run changes, never computed here. */
  const est = (S4.est = {key: '', answer: null, error: '', pending: false, timer: 0});
  function askEstimate() {
    if (!proj.id || !proj.available || (!isScript(S().mode) && !K.rigs.length)) { est.key = ''; est.answer = null; est.error = ''; return; }
    const d = S4.draft(), k = JSON.stringify(d); if (k === est.key) return;
    est.key = k; est.pending = true; clearTimeout(est.timer);
    est.timer = setTimeout(() => { window.Boot.api('/api/estimate', d).then((a) => { if (est.key !== k) return; est.answer = a; est.error = ''; }, (e) => { if (est.key !== k) return; est.answer = null; est.error = K.errLine(e.message); }).then(() => { if (est.key !== k) return; est.pending = false; renderLaunch(); }); }, 400);
  }
  S4.estWord = () => (est.pending && !est.answer ? 'estimating…' : est.answer ? (est.answer.duration && est.answer.duration.text) || String(est.answer.headline || 'not estimated').split(' — ').pop() : 'not estimated');
  const stageOf = (name) => { const hidden = !usesWho(); return {rig: hidden ? 3 : 4}[name]; };

  const lastLine = (x) => [x.modeLabel, x.subject ? `sub-${x.subject}` : '', x.ses ? `ses ${x.ses}` : ''].filter(Boolean).join(' · ');
  /* ---- The form ---- */
  const sw = (bind, label, whenAttr) => `<label class="sw"${whenAttr ? ` data-when="${whenAttr}"` : ''}><input type="checkbox" role="switch" data-bind="${bind}" name="${bind}"${S()[bind] ? ' checked' : ''}>${label}</label>`;
  const stage = (id, title, body, whenAttr) => `<section class="cstage" aria-labelledby="st-${id}"${whenAttr ? ` data-when="${whenAttr}"` : ''}><h3 class="stage-title" id="st-${id}">${title}</h3>${body}</section>`;
  const SEXES = [['', 'Not recorded'], 'female', 'male', 'other', ['prefer_not_to_say', 'prefer not to say']];
  /* While a typed subject is in force the Subject menu is not the one that launches: greyed, and it says why. */
  const SUBJ_TYPED_WHY = 'The subject typed under “Type an unregistered subject instead” launches. Clear it to choose from this menu.';
  const SUBJ_TYPED = ` disabled title="${SUBJ_TYPED_WHY}"`;
  S4.form = ({cols = 1, head = ''} = {}) => {
    /* Every stage is drawn on its own, so a stage that fails leaves the others and the launch row. */
    const part = window.Safe.part;
    const s = S(), last = refused() || K.last, presets = K.presets;
    const mode = part('Session setup, mode', () => stage('mode', '<label for="f-mode">Mode</label>', `<select id="f-mode" data-bind="mode" name="mode">${K.opts(K.modes.map((m) => [m.id, m.label]), s.mode)}</select><p class="muted" data-mode-desc aria-live="polite"></p><p class="note modenote" data-mode-caution hidden></p>`));
    const who = part('Session setup, who', () => stage('who', 'Subject &amp; session', `<div class="who-row">
        ${f('Subject', `<select data-bind="subject" name="subject"${s.usubject ? SUBJ_TYPED : ''}>${K.opts(K.activeSubjects().length ? K.activeSubjects().map((x) => [x.code, `sub-${x.code}${x.initials ? ' · ' + x.initials : ''}`]) : [['', 'No subject registered']], s.subject)}</select>`)}
        ${f('Session', `<input class="num" type="number" min="1" data-bind="sessionNo" name="sessionNo" autocomplete="off" value="${esc(s.sessionNo)}">`)}
        ${f('Experimenter', `<select data-bind="experimenter" name="experimenter">${K.opts([['', 'Not recorded']].concat(K.activeExperimenters().map((e) => [e.name, e.name])), s.experimenter)}</select>`)}</div>
      <p class="taskline" data-r4="facts"></p>
      <details class="fold typed"${s.usubject ? ' open' : ''}><summary>Type an unregistered subject instead</summary><div class="frow">
        ${f('Subject ID', `<input data-bind="usubject" name="usubject" autocomplete="off" spellcheck="false" placeholder="e.g. s01…" value="${esc(s.usubject)}">`)}
        ${f('Initials', `<input data-bind="uinitials" name="uinitials" autocomplete="off" spellcheck="false" maxlength="5" placeholder="e.g. HD…" value="${esc(s.uinitials)}">`)}
        ${f('Age (years)', `<input data-bind="uage" name="uage" inputmode="decimal" autocomplete="off" maxlength="5" placeholder="optional…" value="${esc(s.uage)}">`)}
        ${f('Sex', `<select data-bind="usex" name="usex">${K.opts(cfg.ui && window.O5 ? [['', 'Not recorded'], ...window.O5.sexes.options.map((o) => o.slice(0, 2))] : SEXES, s.usex)}</select>`)}</div></details>
      <details class="fold site"${S4.site() ? ' open' : ''}><summary>Recording site</summary><div class="frow">
        ${f('RF centre x (dva)', `<input class="num" data-site="x" name="site-x" inputmode="decimal" autocomplete="off" value="${esc(K.site.x)}">`)}
        ${f('RF centre y (dva)', `<input class="num" data-site="y" name="site-y" inputmode="decimal" autocomplete="off" value="${esc(K.site.y)}">`)}
        ${f('RF diameter (dva)', `<input class="num" data-site="size" name="site-size" inputmode="decimal" autocomplete="off" value="${esc(K.site.size)}">`)}
        ${f('Area', `<input data-site="area" name="site-area" autocomplete="off" maxlength="80" value="${esc(K.site.area)}">`)}
        ${f('Note', `<input data-site="note" name="site-note" autocomplete="off" maxlength="500" value="${esc(K.site.note)}">`)}</div>
      <p class="siteerr" data-r4="siteerr" id="site-err" role="alert" hidden></p>
      <p class="taskline lastsite" data-r4="lastsite"></p></details>`, 'mode=run|test|simulate|training'));
    const options = part('Session setup, options', () => stage('options', 'Run options', `<div class="frow" data-when="mode=run|test|simulate|demo|movie">
        ${f('Random seed', `<input class="num" type="number" min="0" step="1" inputmode="numeric" data-bind="seed" name="seed" autocomplete="off" data-seed value="${esc(s.seed)}">`)}<p class="fhint" data-seed-help></p>
        <div data-when="mode=test|simulate">${f('Trials per condition', `<input class="num" type="number" min="1" data-bind="trials" name="trials" autocomplete="off" value="${esc(s.trials)}">`)}</div></div>
      <div class="checks" data-when="mode=run|test|simulate|demo|measure">${sw('headless', 'Headless simulation', 'mode=simulate')}${sw('mouseGaze', 'Mouse as gaze', 'mode=test')}${sw('windowed', 'Windowed display')}</div>
      <div class="checks" role="group" aria-labelledby="lm-label" data-when="mode=run|test|simulate|measure"><span class="label" id="lm-label">Live monitor</span>${sw('gazeTraces', 'Gaze traces')}${sw('camera', 'Eye camera')}</div>
      <div class="stack tight" data-when="mode=movie"><div class="frow">
        ${f('Movie scale', `<select name="scale" data-bind="scale">${K.opts([['0.25', '¼ resolution'], ['0.5', '½ resolution'], ['1', 'Full resolution']], String(s.scale || '0.5'))}</select>`)}
        ${f('Sheet columns', `<input class="num" type="number" min="1" name="columns" data-bind="columns" autocomplete="off" placeholder="Automatic…" value="${esc(s.columns || '')}">`)}</div>
        ${sw('sheet', 'Combine clips into a contact sheet')}
        ${f('Clip names (optional, comma separated)', `<input name="clips" data-bind="clips" autocomplete="off" spellcheck="false" placeholder="Leave empty to record every clip…" value="${esc(s.clips || '')}">`)}</div>
      ${f('<span data-when="mode=run|test|simulate|demo|movie|measure">Extra run.py arguments (optional)</span><span data-when="mode=preview">Extra script arguments (optional)</span>', `<input class="mono" data-bind="extra" name="extra" autocomplete="off" spellcheck="false" placeholder="e.g. --curriculum configs/shaping.yaml…" value="${esc(s.extra)}">`)}`));
    const rig = part('Session setup, rig', () => stage('rig', 'Rig', `<div class="pick three">${f('Rig config', `<select data-bind="rig" name="rig">${K.opts(K.rigs.length ? K.rigs.map((r) => [r.name, r.name + (r.default ? ' (default)' : '')]) : [['', 'No rig config on this machine']], s.rig)}</select>`)}${key('Settings', 'r4-rig', '', 'setkey')}${key('Measure rig', 'measure')}</div>
      <div data-rig-devices></div>
      <div class="display lamps" data-r4-lamps role="group" aria-label="What this rig config reports"></div>
      <p class="small muted" data-eye-naming role="status" hidden></p>
      <p class="small muted" data-eye-species-note role="status" hidden></p>
      <div data-eye-species>${f('TRACKPixx3 species', `<select data-bind="species" name="species">${K.opts([['', 'Not set (keep the device setting)'], 'human', 'nhp'], s.species)}</select>`)}</div>
      ${Object.keys(presets).length
        ? `<div class="pick three" data-when="mode=run|test|simulate">${f('Calibration preset', `<select data-bind="preset" name="preset">${K.opts(Object.entries(presets).map(([k, v]) => [k, v.label]), s.preset)}</select>`)}${key('Settings', 'r4-cal', '', 'setkey')}<div class="calprev" data-preset-preview role="img" aria-label="Calibration target preview"></div></div>`
        : `<div class="pick nopresets" data-when="mode=run|test|simulate" data-no-presets><div class="f"><span class="label">Calibration preset</span><p class="taskline">${NOPRESETS} ${NOPRESETS_MEANS}</p></div><button type="button" class="setkey" disabled title="${NOPRESETS}">Settings</button></div>`}`));
    const task = part('Session setup, task', () => stage('task', '<label for="f-params">Task parameters</label>', `<div class="pick"><select id="f-params" data-bind="paramSet" name="paramSet">${K.opts((proj.parameter_sets || []).map((p) => p.label), s.paramSet)}</select>${key('Settings', 'r4-params', '', 'setkey')}</div><p class="taskline" data-r4="taskline"></p>`, 'mode=run|test|simulate|demo|movie'));
    /* Training runs one stage of a ladder; the stage names its own task and parameters, so it takes Task parameters' place. */
    const lad = (proj.ladders || []).find((l) => l.label === s.ladder) || (proj.ladders || [])[0];
    const training = part('Session setup, training', () => (lad ? stage('training', '<label for="f-ladder">Training stage</label>', `<div class="frow">${f('Ladder', `<select id="f-ladder" data-bind="ladder" name="ladder">${K.opts(proj.ladders.map((l) => [l.label, l.title || l.label]), lad.label)}</select>`)}${f('Stage', `<select data-bind="stage" name="stage">${K.opts((lad.stages || []).map((x) => [x.id, x.title || x.label || x.id]), s.stage || ((lad.stages || [])[0] || {}).id)}</select>`)}</div><div class="checks">${sw('rehearse', 'Rehearse with a simulated subject')}</div>${lad.description ? `<p class="taskline">${esc(lad.description)}</p>` : ''}`, 'mode=training') : ''));
    const measure = part('Session setup, measure', () => stage('measure', 'Measurements', `<p class="taskline">Run in a fixed order into one report.</p><div class="mlist">${(proj.measurements || []).map((m) => `<label class="check"><input type="checkbox" name="mx-${esc(m.key)}" data-measure="${esc(m.key)}"${(s.measurements || []).includes(m.key) ? ' checked' : ''}> <span>${esc(m.title)} <span class="muted">· ${esc(m.group)}</span></span></label>`).join('')}</div>`, 'mode=measure'));
    return `<section class="panel cfg${cols === 2 ? ' two' : ''}" aria-labelledby="cfg-title"><div class="panel-head"><h2 id="cfg-title">Configure a run</h2><p class="lastline">${last ? `Same as the last ${last.failure ? 'launch' : 'run'}: ${esc(lastLine(last))} · ${whenShort(last.started)}` : 'No run yet: these are the experiment’s own defaults.'}</p>${head}</div>
      <form id="launch-form" class="cfg-cols"><div class="cfg-col">${mode}${who}${options}</div><div class="cfg-col">${rig}${task}${training}${measure}</div></form></section>`;
  };

  /* ---- The launch row: estimate, summary, reason, Simulate first, Start/Stop ---- */
  S4.launch = (layout) => `<section class="panel launchbar" aria-label="Run controls"><div class="launch ${layout}" data-launch="${layout}"></div></section>`;
  S4.stateChip = () => {
    const st = run.state, map = {ready: window.Gate.chip(!!S4.blocker()), running: ['live', 'Running'], done: ['live', 'Completed'], refused: ['bad', 'Refused'], stopped: ['warn', 'Stopped']}[st === 'done' && cur() && cur().failure ? 'failed' : st] || ['bad', 'Failed'];
    const t = st === 'running' ? '<span class="num" data-r4-clock>00:00</span>' : st === 'done' || st === 'stopped' ? `<span class="num">${mmss((cur() || {seconds: 0}).seconds)}</span>` : '';
    return `<span class="display statechip" data-r4-state><span class="lamp ${map[0]}" aria-hidden="true"></span>${map[1]}${t}</span>`;
  };
  function launchInner(layout) {
    /* Start run is drawn whatever else fails: a reason, estimate or summary that cannot be worked out is left out, not fatal. */
    const soft = window.Safe.soft;
    const st = run.state, active = st === 'running', blk = active ? '' : soft('Launch row, reason', () => S4.blocker(), ''), m = S().mode;
    /* Asked here, or already being stopped when the page was opened: the key says so and cannot be pressed again. */
    const stopping = run.stopping || !!(cur() && cur().status === 'stopping');
    const go = active
      ? (run.confirm ? `<span class="confirm go" role="group" aria-label="Stop this run?"><b>Stop this run?</b><button type="button" class="big stopkey" data-act="r4-stop-yes">${IC.stop}Yes, stop the run</button><button type="button" class="big" data-act="r4-stop-no">Keep running</button></span>` : `<button type="button" class="big stopkey go" data-act="r4-stop"${stopping ? ' disabled' : ''}>${IC.stop}${stopping ? 'Stopping…' : 'Stop run'}</button>`)
      : `<button type="button" class="primary big go" data-act="r4-start"${blk || run.starting ? ' disabled aria-describedby="launch-note"' : ''}>${IC.play}${layout === 'head' && st !== 'ready' && st !== 'refused' ? 'Start run again' : 'Start run'}</button>`;
    if (layout === 'head') {
      if (active) return go;
      if (cfg.menu) return `<a class="key" href="${S4.href('/setup', {})}">Go to Session setup</a>`;
      const back = `<a class="key" href="${cfg.startSub ? S4.runHref({}, 'configure') : S4.runHref({wide: null})}">${st === 'done' || st === 'stopped' ? 'Change settings' : 'Configure a run'}</a>`;
      return st === 'done' || st === 'stopped' ? go + back : back;
    }
    const sim = soft('Launch row, Simulate first', () => (!active && ['run', 'test'].includes(m) ? `<button type="button" class="simfirst big" data-act="r4-simfirst"${S4.gate('simulate') ? ' disabled aria-describedby="launch-note"' : ''} title="Run the whole session with a simulated subject first; its data stays out of the rig’s own">Simulate first</button>` : ''), '');
    const groupActions = layout === 'row' && sim;
    const est = soft('Launch row, estimate', () => {
      const word = esc(S4.estWord()), brief = word === 'This launch would be refused' ? '<span class="num est-brief" aria-hidden="true">Refused</span>' : '';
      const label = groupActions ? '<span class="est-label-full">Estimate</span><span class="est-label-short">Est.</span>' : 'Estimate';
      return `<button type="button" class="est" data-act="open" data-name="r4-estimate" title="How the estimate is made" aria-label="Estimate: ${word}"><span class="k">${label}</span><span class="num${brief ? ' est-full' : ''}">${word}</span>${brief}</button>`;
    }, '');
    const sum = soft('Launch row, summary', () => `<p class="sum" aria-live="polite">${window.Gate.word(active, !!blk)}: ${esc(S4.summary())}</p>`, '');
    const note = soft('Launch row, note', () => { let note = '';
    if (blk) note = `<div class="note bad launch-blocker"><span class="lamp bad" aria-hidden="true"></span><details><summary><span id="launch-note"><b>Cannot start.</b> ${esc(blk)}</span></summary><p>${esc(blk)}</p></details>${(S4.gate() || {}).fix ? `<button type="button" class="key small" data-act="open" data-name="${S4.gate().fix}">Fix</button>` : ''}</div>`;
    else if (st === 'refused' && refused()) note = `<p class="note bad" id="launch-note"><span class="lamp bad" aria-hidden="true"></span><span><b>The last launch was refused:</b> ${esc(String(refused().failure.reason).split(' — ')[0].split(/\.\s/)[0].replace(/\.$/, ''))}. Fix it in stage ${stageOf('rig')}, Rig (Settings or Measure rig).</span></p>`;
    else if (run.error) note = `<p class="note bad" id="launch-note"><span class="lamp bad" aria-hidden="true"></span><span><b>Not started.</b> ${esc(K.errLine(run.error))}</span></p>`;
    else if (!active && K.rig(S().rig).problem) note = `<p class="note" id="launch-note"><span class="lamp warn" aria-hidden="true"></span><span>${esc(K.rigProblem(S().rig))}. <button type="button" data-act="open" data-name="r4-env">Details</button></span></p>`;
    else if (!active && S4.caution()) note = `<p class="note" id="launch-note"><span class="lamp warn" aria-hidden="true"></span><span>${esc(S4.caution())} <button type="button" data-act="open" data-name="r4-env">Details</button></span></p>`;
    else if (!active && S4.reminder()) note = `<p class="note" id="launch-note" data-reminder><span class="lamp off" aria-hidden="true"></span><span>${esc(S4.reminder())}</span></p>`;
    return note; }, '');
    const actions = groupActions ? `<div class="launch-actions">${est}${sim}${go}</div>` : est + sim + go;
    return `<div class="txt">${active ? '' : sum}${note}</div>${actions}${blk ? '' : soft('Launch row, state', () => S4.stateChip(), '')}`;
  }
  function renderLaunch() {
    window.Safe.soft('Launch row, estimate', askEstimate);
    document.querySelectorAll('[data-launch]').forEach((n) => {
      const active = document.activeElement, control = active && n.contains(active) && active.dataset;
      const restore = keepLaunchBlocker(n);
      n.innerHTML = launchInner(n.dataset.launch);
      restore(n);
      if (control && control.act) {
        const next = [...n.querySelectorAll('[data-act]')].find((el) => el.dataset.act === control.act && el.dataset.name === control.name);
        if (next) next.focus({preventScroll: true});
      }
    });
    tick();
  }

  let launchBar;
  function launchClearance() {
    document.documentElement.style.setProperty('--launch-clearance', launchBar ? launchBar.offsetHeight + 'px' : '0px');
  }
  const launchSize = new ResizeObserver(launchClearance);
  function watchLaunch(main) {
    launchSize.disconnect();
    launchBar = main.querySelector('.launchbar');
    if (launchBar) launchSize.observe(launchBar);
    launchClearance();
  }
  document.addEventListener('focusin', (e) => {
    const el = e.target;
    if (!launchBar || !el.closest('main') || launchBar.contains(el)) return;
    if (el.getBoundingClientRect().top < launchBar.getBoundingClientRect().bottom) {
      el.scrollIntoView({block: 'start'});
    }
  });

  /* ---- Run output ---- */
  const cmdOf = (s) => { const d = s.launch ? K.need(`/api/runs/${s.launch}`) : null; return d && d.command ? d : null; };
  const cmdFold = (s) => { const d = cmdOf(s); return `<details class="fold"><summary>Command &amp; working directory</summary><pre class="display log flush" tabindex="0">${d ? esc(['run.py'].concat(d.command.slice(1)).join(' ')) : 'Reading…'}\n${esc(proj.path)}</pre></details>`; };
  /* The monitor's own tab: this page's Live monitor alone. */
  const monitorHref = () => S4.href('/monitor', {});
  /* What the output shows: the replayed session while a run is active or over,
   * the refused launch, else the last run's record. */
  const uploadNow = (s) => B.sessionUpload(s);
  const resultsBlock = (s, upload) => `<div class="resgrid"><div class="stack">${sub('Dials', B.sessionDials(s))}${sub('Saved figures', B.sessionFigures(s))}</div><div class="stack">${sub('', B.sessionNotes(s))}${sub('Upload', upload)}<div class="row"><a class="key" href="${rec(s)}">Open this run’s record</a></div></div></div>`;
  const failBanner = (s, st) => `<div class="banner bad"><span class="lamp bad" aria-hidden="true"></span><div><b>${esc((s.failure && s.failure.heading) || 'The session failed')}.</b> ${esc(String((s.failure && s.failure.reason) || '').replace(/^./, (c) => c.toUpperCase()))}</div></div>`;
  const keptConsole = (s) => { const d = s.launch ? K.need(`/api/runs/${s.launch}`) : null; return `<div class="display log flush h420" tabindex="0" role="log" aria-label="Console">${d ? K.consoleHtml(d.error ? {log: d.error} : d, 200) : 'Reading the console…'}</div>${cmdFold(s)}`; };
  const trialLine = '<span class="trialn num" data-live="trials">no trial yet</span>';
  /* Session setup's Run output. While the run goes: its state, clock and trial, the Console, the command, and the way
   * to Live session; no trial view, plots or media here, in any mode. A run that finished or was stopped leaves one
   * line. One that failed or was refused keeps its reason and its Console until the next start or until dismissed. */
  S4.setupOutput = () => {
    const st = run.state, s = cur();
    if (st === 'ready' || !s) return `<div class="out-head"><h2>Run output</h2><span class="runline">The run opens here when you press Start run.</span></div>`;
    const trials = B.trialMode(s.mode), what = `${esc(lastLine(s))} · ${when(s.started)}`;
    if (st === 'running') return `<div class="out-head"><h2>Run output</h2><span class="spacer"></span>${window.Boot.host ? '' : '<button type="button" class="key" data-act="r4-monitor">Open the Live monitor in a new tab</button>'}<a class="key golive" href="#/live${runQ()}">${IC.live}Open Live session</a></div>
      <p class="runline statusline" data-setup-status><b data-live="state">Running</b> · <span class="num" data-r4-clock>00:00</span>${trials ? ' · ' + trialLine : ''} · ${what}</p>
      <div class="display log h420" data-live="console" tabindex="0" role="log" aria-label="Console"></div>${cmdFold(s)}`;
    if (st === 'refused' || s.status === 'failed' || s.failure) return `<div class="out-head"><h2>Run output</h2>${runTag(s)}<span class="spacer"></span><button type="button" class="key" data-act="r4-dismiss">Dismiss</button></div>
      <p class="runline">${what}</p>${failBanner(s, st)}${keptConsole(s)}`;
    /* The count the saved live monitor gives, as Live session shows it; the trial table's count until it is read, or without one. */
    const fin = trials && s.hasData && s.page === 'figures/live_monitor.html' && s.root && s.dataId ? Live.finalFor(K.runQuery(s)) : null;
    const n = trials && s.hasData ? ' · ' + (fin && fin.available ? Live.trialCount(fin, Live.run === s.launch ? Live.total : 0).line : `${s.trials} ${s.trials === 1 ? 'trial' : 'trials'}`) : '';
    return `<p class="runline endline" data-setup-ended>${runTag(s)}<span>${what} · ${mmss(s.seconds)}${n}</span><span class="spacer"></span>${s.hasData && trials ? `<a class="key" href="#/results/${s.id}">Results</a>` : ''}<a class="key" href="${rec(s)}">Sessions</a></p>`;
  };
  /* Live session: the session's own live monitor framed as the main view (a launch without trials: what it is
   * doing), what the session reports beside it, and under it the switch between its Console and its Media. */
  S4.output = ({lead = '', extra = '', chip = true, empty = false, last = K.last} = {}) => {
    const st = run.state, replay = ['running', 'done', 'stopped'].includes(st);
    const s = replay || st === 'refused' ? cur() || last : last;
    if (!s) empty = true;
    const head = (line, more = '') => `<div class="out-head">${lead}<h2 title="${esc(proj.title)} · ${esc(proj.path)}">Live session</h2>${chip ? S4.stateChip() : ''}${more}<span class="runline" title="${line}">${more ? '· ' : ''}${line}</span><span class="spacer"></span>${extra}<a class="key" data-mon-open target="_blank" rel="noreferrer" hidden>Open in new tab</a></div>`;
    if (empty) return `${head('')}<div class="empty"><h3>No run yet</h3><p class="muted">The run shows here once it starts.</p><a class="key" href="${S4.runHref({empty: null}, cfg.startSub ? 'configure' : '')}">Configure a run</a></div>`;
    const line = `${st === 'ready' ? 'Last run: ' : ''}${esc(lastLine(s))} · ${when(s.started)}`;
    const trials = B.trialMode(s.mode);
    /* After the end the count stays in the bar, read from the saved monitor shown below it. */
    const trialn = trials && (st === 'running' || (s.hasData && s.page === 'figures/live_monitor.html')) ? trialLine : '';
    let top = '', tabs, panels = {};
    if (st === 'running') top = B.liveWarn('failure');
    if (st === 'stopped') top = `<div class="banner warn"><span class="lamp warn" aria-hidden="true"></span><div><b>Stopped by the operator</b>${trials ? ' with <span class="num" data-live="trials"></span>' : ''}, after ${mmss(s.seconds)}.${trials ? ' The finished trials are kept.' : ''}</div></div>`;
    if (s.failure && (!replay || st === 'done')) top = failBanner(s, st);
    const saved = s.hasData ? `<span>The live monitor of this run was saved with its figures (figures/live_monitor.html).</span> ${B.act('Open saved live monitor', 'open-page', s.id)}` : '<span>No live monitor: the launch ended before the first trial.</span>';
    /* The saved monitor is framed in the note's place (live(), below); its key for a new tab moves to the bar. */
    const keptPage = st !== 'running' && trials && s.hasData && s.page === 'figures/live_monitor.html';
    if (keptPage) extra += B.act('Open saved live monitor', 'open-page', s.id);
    const main = !trials ? B.viewer(s) : B.monitor(st === 'running' ? '<span>The live monitor shows here once the session has started it.</span>' : saved);
    if (replay) {
      panels.console = `<div class="display log h420" data-live="console" tabindex="0" role="log" aria-label="Console"></div>${cmdFold(s)}`;
      panels.media = `<div data-live="media">${B.sessionMedia(s)}</div>`;
    } else {
      panels.console = keptConsole(s);
      panels.media = B.sessionMedia(s);
    }
    /* A launch without trials has no results: its console and its media. */
    tabs = ['console', 'media'];
    if (trials && (st === 'done' || (st === 'ready' && s.hasData))) { panels.results = resultsBlock(s, st === 'done' ? uploadNow(s) : B.sessionUpload(s)); tabs.push('results'); }
    const names = {results: 'Results', console: 'Console', media: 'Media'};
    const open = tabs.includes(ctx.q.get('out')) ? ctx.q.get('out') : tabs[0];
    /* The switch sits under the monitor, joined to the pane it switches. */
    return `${head(line, trialn)}${top}${main}<div class="under"><div class="ftabs" role="tablist" aria-label="Console and media" data-otabs>${tabs.map((t) => `<button type="button" role="tab" id="ot-${t}" aria-controls="op-${t}" aria-selected="${t === open}" data-act="r4-otab" data-arg="${t}">${names[t]}</button>`).join('')}</div>
      ${tabs.map((t) => `<div role="tabpanel" id="op-${t}" aria-labelledby="ot-${t}" class="stack"${t === open ? '' : ' hidden'}>${panels[t]}</div>`).join('')}</div>`;
  };
  S4.recent = () => `<section class="recent" aria-labelledby="recent-title"><div class="row"><h3 id="recent-title" class="pushr">Recent runs</h3><a class="key" href="#/${HP()}">All in ${HN()}</a></div>
    <div class="mini">${K.sessions.slice(0, 3).map((s) => `<a href="${rec(s)}"><b>${esc(s.name)}</b><span class="muted">${esc(s.modeLabel)} · ${when(s.started)}${s.hasData ? ` · ${s.trials} ${s.trials === 1 ? "trial" : "trials"}` : ''}</span>${runTag(s)}</a>`).join('')}</div></section>`;

  /* ---- Pages (the old dashboard's, from the shared blocks) ---- */
  const pages = {
    record: (s) => `<div class="row"><a class="key" href="#/${HP()}">All in ${HN()}</a></div>${B.sessionHead(s).replace('<h1>', '<h2 class="rectitle">').replace('</h1>', '</h2>')}${B.sessionFailure(s)}
      <div class="g12"><div class="c7 stack">${panel('Dials', B.sessionDials(s))}${((j) => (j ? panel('Reward delivered', j) : ''))(B.sessionJuice(s))}${panel('Saved figures', B.sessionFigures(s))}${panel('Media and the saved live monitor', B.sessionMedia(s))}</div>
      <div class="c5 stack">${panel('The setup it ran with', B.sessionSetup(s) + B.sessionCard(s))}${panel('Notes', B.sessionNotes(s))}${panel('Data files', B.sessionFiles(s) + B.sessionTables(s))}${((r) => (r ? panel('Launch records', r) : ''))(B.sessionRecords(s))}${panel('Upload', B.sessionUpload(s))}</div></div>`,
    /* The Session menu's Results: one session's results, with a select for the others. */
    results: (s, other) => { const all = K.sessions.filter((x) => x.hasData);
      const opt = (x, on, href) => `<option value="${href(x)}"${on ? ' selected' : ''}>${esc(x.name)} · ${esc(x.modeLabel)} · ${when(x.started)}</option>`;
      const none = '<div class="empty"><h3>No results yet</h3><p class="muted">A session’s dials and figures show here once one has recorded data.</p><a class="key" href="#/setup">Go to Session setup</a></div>';
      if (other === undefined || !s) return panel('Results', `${!all.length ? '' : f('Session', `<select name="results-session" data-r4-goto>${all.map((x) => opt(x, x === s, (y) => `#/results/${y.id}`)).join('')}</select>`)}${s ? resultsBlock(s, B.sessionUpload(s)) : none}`, 'out results', s && all.length > 1 ? `<a class="key" href="#/results/${s.id}/compare" data-cmp-open>Compare with another session</a>` : '');
      /* Compare: session B against session A, from what each one's monitor saved. It reads two sessions and writes nothing. */
      const names = {a: s.name, b: other ? other.name : ''}, pair = (a, b) => `#/results/${a.id}/compare/${b.id}`;
      const ask = other && other !== s ? K.need(`/api/data/compare?${K.runQuery(s)}&root_b=${encodeURIComponent(other.root)}&run_b=${encodeURIComponent(other.dataId)}`) : null;
      const body = !other ? '<p class="cmp-note" role="status">Choose a second session to set against session A.</p>' : other === s ? '<p class="cmp-note" role="status">A and B are the same session. Choose another for one of them.</p>' : window.Compare.html(ask, names);
      return panel('Results <span class="muted">/</span> Compare sessions', `<div class="cmp-pick">${f('Session A', `<select name="compare-a" data-r4-goto>${all.map((x) => opt(x, x === s, (y) => (other ? pair(y, other) : `#/results/${y.id}/compare`))).join('')}</select>`)}<a class="key cmp-swap${other && other !== s ? '' : ' off'}" ${other && other !== s ? `href="${pair(other, s)}"` : 'aria-disabled="true"'} data-cmp-swap>⇄ Swap</a>${f('Session B', `<select name="compare-b" data-r4-goto>${other ? '' : '<option value="" selected>Choose a session</option>'}${all.map((x) => opt(x, x === other, (y) => pair(s, y))).join('')}</select>`)}</div><div data-cmp-root>${body}</div>`, 'out results compare', `<a class="key" href="#/results/${s.id}">Back to session A’s results</a>`); },
    monitor: () => { const s = cur() || K.last;
      if (s && !B.trialMode(s.mode)) return panel(K.mode(s.mode).label, `<div class="out">${B.viewer(s)}</div>`, 'stack');
      return panel('Live monitor', `${B.liveWarn()}<div class="out">${B.monitor('<span>The live monitor is framed here while a session runs.</span>')}</div>`, 'stack'); },
    settings: {
      experiments: ['Experiments', () => ''],
      rigs: ['Rigs', () => ''],
      servers: ['Servers', () => ''],
      account: ['Account', () => panel('Account', B.account())],
    },
  };
  /* ---- Overview: every registered experiment as a tile; the page the dashboard opens on ----
   * What a tile says of the experiment itself is in FX.experiments; its sessions, its data and the rig config it
   * last ran on come in one answer for all of them (GET /api/manage/overview), read when the page is shown and
   * again when a run starts or ends. Until it arrives, and while it is read again, the tiles show what is known. */
  const OVERVIEW = '/api/manage/overview';
  let overviewKnown = null;
  const overviewRows = () => { const a = K.need(OVERVIEW); if (a && !a.error) overviewKnown = a; return {rows: Object.fromEntries(((overviewKnown || {}).projects || []).map((r) => [r.id, r])), error: a && a.error ? a.error : '', reading: a === undefined}; };
  const tile = (x, o, reading) => {
    const live = window.Boot.running() === x.id || !!(o && o.running);
    const why = (o && o.problem) || x.title_error || '';
    const tags = `${live ? '<span class="tag run">Running</span>' : ''}${why ? '<span class="tag bad">Not readable</span>' : !x.available && !x.archived ? '<span class="tag">Environment not ready</span>' : ''}`;
    const fact = (k, v) => `<div><dt>${k}</dt><dd>${v}</dd></div>`;
    const sessions = !o ? (reading ? '…' : '–') : o.sessions ? `${o.sessions}, last ${esc(K.date(o.last_session))}` : o.launches ? `None saved, last launch ${esc(K.date(o.last_session))}` : 'None yet';
    const data = !o ? (reading ? '…' : '–') : o.has_results ? 'Data and results' : o.has_data ? 'Data, no results yet' : 'No data yet';
    const mr = x.machine_rig || {}, rig = o && o.rig ? `${esc(o.rig)} <span class="muted">last used</span>` : mr.name ? `${esc(mr.name)} <span class="muted">this machine’s default</span>` : 'None set';
    return `<div class="xcell"><a class="xtile" href="${openHref(x)}" title="${esc(K.expTip(x))}"><span class="xt-head"><span class="xt-title">${K.expLabel(x)}</span>${tags ? `<span class="xt-tags">${tags}</span>` : ''}</span>
      <dl class="xt-facts">${x.alhazen_version ? fact('Alhazen', `<span class="mono">${esc(x.alhazen_version)}</span>`) : ''}${fact('Sessions', sessions)}${fact('Data', data)}${fact('Rig config', rig)}</dl>
      ${why ? `<span class="xt-why">${esc(K.errLine(why))}</span>` : ''}</a>${tileMenu(x, live)}</div>`;
  };
  /* A tile's own actions, beside its link (a menu inside a link is not a control): open, read the
   * folder again, archive or restore, delete from the dashboard. None needs the experiment opened
   * first, so an experiment that cannot be read can still be read again or deleted. */
  const tileMenu = (x, live) => { const arg = `data-arg="${esc(x.id)}"`, t = esc(x.title || x.name || x.id);
    return window.U5 ? window.U5.rowMenu('xt-' + x.id, x.title || x.name || x.id, [['Open', `href="${openHref(x)}"`],
      ['Reload from disk', `data-act="do" data-do="reload" ${arg} data-msg="${t} read again"`], '-',
      x.archived ? ['Restore', `data-act="do" data-do="restore" ${arg} data-msg="Experiment restored"`] : ['Archive…', `${live ? 'disabled ' : ''}data-act="open" data-name="archive" ${arg}`],
      ['Delete from dashboard…', `class="danger" ${live ? 'disabled ' : ''}data-act="open" data-name="unregister" ${arg}`]]) : ''; };
  pages.overview = () => {
    const {rows, error, reading} = overviewRows(), open = K.projects.filter((x) => !x.archived), archived = K.projects.filter((x) => x.archived);
    const grid = (list) => `<div class="xgrid">${list.map((x) => tile(x, rows[x.id], reading)).join('')}</div>`;
    return `<div class="phead xhead"><h1>Overview</h1>${B.remote().add && !open.length ? '' : B.addExperiment()}</div>
      ${error ? `<p class="note"><span class="lamp warn" aria-hidden="true"></span><span>The sessions and data of the experiments could not be read: ${esc(K.errLine(error))}</span></p>` : ''}
      ${open.length ? grid(open) : B.remote().add ? `<div class="empty">${B.noExperiment()}</div>` : `<div class="empty"><h3>${archived.length ? 'Every experiment is archived' : 'No experiment yet'}</h3><p class="muted">Register the folder that holds an experiment’s run.py.</p>${key('Register an experiment…', 'r4-register')}</div>`}
      ${archived.length ? `<details class="xarch"><summary>Archived</summary>${grid(archived)}</details>` : ''}`;
  };
  const NAV = [['general', 'General'], ['run', 'Run'], ['data', 'Data'], ['history', 'History']];
  const MENU = [['setup', 'Session setup', 'run'], ['live', 'Live session', 'live'], ['sessions', 'Sessions', 'history'], ['results', 'Results', 'results'], null, ['general', 'General', 'general'], ['data', 'Data', 'data']];
  IC.live = svg('<path d="M2.5 10h3.2l2-5 3.2 10 2.2-5h4.4"/>');
  IC.results = svg('<path d="M4 16V9.500M10 16V4M16 16v-4.500"/>');
  const runQ = () => { const q = (run.href || '').split('?')[1]; return q ? '?' + q : ''; };

  /* ---- Shell ---- */
  let themeChoice = new URLSearchParams(location.search).get('theme');
  if (!themeChoice) { try { themeChoice = localStorage.getItem('adc.theme'); } catch { /* ignore */ } }
  if (!['light', 'dark'].includes(themeChoice)) themeChoice = 'system';
  const narrow = matchMedia('(max-width: 900px)');
  let userFolded = false, overlay = false;
  try { userFolded = localStorage.getItem('adc.r4.side') === 'folded'; } catch { /* ignore */ }
  function applySide() {
    const folded = narrow.matches ? !overlay : userFolded;
    document.body.classList.toggle('side-folded', folded);
    const t = document.getElementById('side-toggle');
    if (t) { t.setAttribute('aria-expanded', String(!folded)); const l = folded ? 'Open the sidebar' : 'Close the sidebar'; t.setAttribute('aria-label', l); t.title = l; }
  }
  narrow.addEventListener('change', () => { overlay = false; applySide(); });
  function shell() {
    const rigMachine = fx.rig_configs.machine;
    const machine = (rigMachine?.name_state !== 'none' && rigMachine?.label) || fx.system.hostname || 'this machine';
    const connected = esc('Connected to ' + (B.remote().from === 'mana' ? machine : 'localhost'));
    document.body.classList.add('r4');
    document.getElementById('app').innerHTML = `<aside class="side" id="side" aria-label="Workspace">
      <div class="side-head"><a class="brand" href="#/overview" aria-label="Alhazen home: Overview"><span class="markbox">${MARK}${RING}</span><span class="brand-name">Alhazen<small>Experiment workspace</small></span></a>
        <button type="button" class="icon flat" id="side-toggle" data-act="r4-side" aria-controls="side">${IC.side}</button></div>
      <a class="runchip display" id="runchip" hidden></a>
      <div class="nav-head"><span class="label lbl">Experiments</span>${B.remote().add ? '' : `<button type="button" class="icon flat" data-act="open" data-name="r4-register" aria-label="Register an experiment" title="Register an experiment">${IC.plus}</button>`}</div>
      <nav class="tree" aria-label="Experiments" id="tree"></nav>
      <div class="side-bottom">${cfg.ui ? `<button type="button" class="key setbtn" data-menu="settings" aria-haspopup="menu" aria-expanded="false" title="Settings">${IC.gear}<span class="lbl">Settings</span></button><div id="menu-settings" hidden aria-label="Settings"></div>` : `<details class="menu" id="setmenu"><summary class="key" title="Settings">${IC.gear}<span class="lbl">Settings</span></summary><div class="pop" id="setpop"></div></details>`}
        <p class="conn" title="${connected}"><span class="lamp live" aria-hidden="true"></span><span class="lbl" aria-hidden="true">${connected}</span><span class="sr">${connected}</span></p></div></aside>
      <div class="mainc"><header class="top"><nav class="crumb" aria-label="Breadcrumb" id="crumb"></nav>
        <span class="spacer"></span>${key('Ask AI', 'ai')}${key('Shut down', 'shutdown')}</header>
        <main id="main"></main></div>`;
  }
  /* The address of the page that is drawn: where a refused opening comes back to. */
  let shownHash = '';
  /* An experiment's own address: a link to it opens it in place, at Session setup. */
  const openHref = (x) => `#/${RP()}?project=${encodeURIComponent(x.id)}`;
  function chrome(p0, parts) {
    const here = (id) => (id === p0 ? ' aria-current="page"' : '');
    const live = '<span class="lamp live" aria-hidden="true"></span><span class="sr">, a session is running</span>';
    const links = cfg.menu
      ? MENU.map((m) => (m ? `<a href="#/${m[0]}" title="${m[1]}"${here(m[0] === 'live' && p0 === 'monitor' ? 'monitor' : m[0])}>${IC[m[2]]}<span class="lbl">${m[1]}</span>${m[0] === 'live' && run.state === 'running' ? live : ''}</a>` : '<hr>')).join('')
      : NAV.map(([id, t]) => `<a href="#/${id}" title="${t}"${here(id === 'run' && p0 === 'monitor' ? 'monitor' : id)}>${IC[id]}<span class="lbl">${t}</span></a>`).join('');
    /* On Overview no experiment is selected: its pages are not listed, and a line says how to reach them. */
    const sel = p0 === 'overview' ? '' : proj.id, shownProjects = K.projects.filter((x) => !x.archived || x.id === sel);
    const over = `<a class="ovlink" href="#/overview" title="Overview"${here('overview')}>${IC.overview}<span class="lbl">Overview</span></a>`;
    const hint = p0 === 'overview' && shownProjects.length ? '<p class="muted treenote lbl">Open an experiment to see its pages.</p>' : '';
    document.getElementById('tree').innerHTML = over + (shownProjects.length ? shownProjects.map((x) => (x.id === sel ? `<a class="exp" href="#/${RP()}" title="${esc(K.expTip(x))}" aria-expanded="true">${IC.exp}<span class="lbl">${K.expLabel(x)}</span></a><div class="pages">${links}</div>` : `<a class="exp" href="${openHref(x)}" title="${esc(K.expTip(x))}">${IC.exp}<span class="lbl">${K.expLabel(x)}</span></a>`)).join('') + hint : '<p class="muted treenote">No experiment yet. Register one with the + above.</p>');
    document.getElementById(cfg.ui ? 'menu-settings' : 'setpop').innerHTML = `${Object.entries(pages.settings).map(([id, [t]]) => `<a href="#/settings/${id}"${p0 === 'settings' && parts[1] === id ? ' aria-current="page"' : ''}>${t}</a>`).join('')}<span class="label">Theme</span>
      <div class="themeseg" role="group" aria-label="Colour theme">${[['system', 'System'], ['light', 'Light'], ['dark', 'Dark']].map(([v, t]) => `<button type="button" data-act="r4-theme" data-arg="${v}" aria-pressed="${themeChoice === v}">${t}</button>`).join('')}</div>`;
    const chip = document.getElementById('runchip');
    chip.hidden = run.state !== 'running';
    chip.href = cfg.menu ? '#/live' + runQ() : run.href || '#/run';
    chip.innerHTML = `<span class="lamp live" aria-hidden="true"></span><span class="lbl" aria-hidden="true">Running · ${esc(proj.title)}</span><span class="sr">Running, ${esc(proj.title)}</span><span class="num" data-r4-clock>00:00</span>`;
  }
  const crumb = (items) => { document.getElementById('crumb').innerHTML = ['Workspace'].concat(items).map((it, i, a) => (i === a.length - 1 ? `<span aria-current="page">${Array.isArray(it) ? it[1] : it}</span>` : Array.isArray(it) ? `<a href="${it[0]}">${it[1]}</a>` : `<span>${it}</span>`)).join('<span class="sl">/</span>'); };
  const phead = () => `<div class="phead"><h1>${esc(proj.title)}</h1><p class="pslug mono">${esc(proj.slug)} · ${esc(proj.path)}</p></div>`;

  /* A run that failed or was refused keeps its reason and Console until the next start or Dismiss, through a reload too: when the
   * page has no run of its own, the newest run record is taken up again if it ended that way and was not dismissed. */
  const DISMISSED = 'adc.r4.dismissed';
  /* What was dismissed is kept per experiment: dismissing one experiment's failure does not bring another's back. */
  const dismissed = () => { try { const v = JSON.parse(localStorage.getItem(DISMISSED) || '{}'); return v && typeof v === 'object' ? v : {}; } catch { return {}; } };
  let restored = false;
  function restore() {
    if (restored || run.id) return; restored = true;
    const l = K.sessions[0], gone = dismissed()[proj.id] || '';
    if (l && l.launch && l.launch !== gone && (l.status === 'failed' || (l.failure && l.failure.kind === 'refused'))) run.id = l.launch;
  }
  /* Where the run stands, from the dashboard's own state: never from the address. */
  function derive() {
    const act = fx.experiments.active, mine = act && K.sessions.find((x) => x.launch === act);
    if (mine) { if (run.id !== act) { run.id = act; run.fresh = true; } run.state = 'running'; return; }
    restore();
    const s = cur(); run.stopping = false;
    if (!s) run.state = 'ready';
    else if (['running', 'stopping'].includes(s.status)) run.state = 'running';
    else if (s.failure && s.failure.kind === 'refused') run.state = 'refused';
    else if (['stopped', 'cancelled', 'killed'].includes(s.status) || run.stopAsked) run.state = 'stopped';
    else if (s.status === 'completed' || s.status === 'failed') run.state = 'done';
    else run.state = 'ready';
  }
  function syncRun(q) {
    if (K.modes.some((m) => m.id === q.get('mode'))) K.setup.mode = q.get('mode');
    /* A link may name the rig; it is taken once, so the picker and Reset still decide afterwards. */
    if (cfg.ui && q.has('rig')) { if (K.rigs.some((r) => r.name === q.get('rig'))) K.setup.rig = q.get('rig'); q.delete('rig'); try { history.replaceState(null, '', location.hash.replace(/([?&])rig=[^&]*&?/, '$1').replace(/[?&]$/, '')); } catch { /* ignore */ } }
    run.href = hashNow(); return true;
  }
  /* The dashboard's state, read again: on its own every two seconds, and after a start or a stop. */
  let seen = '', running = fx.experiments.active || '';
  /* The experiments a page from Mana is shown: when they change (one left the library, one was put here), the library list and the rig presets are read again too. */
  const offered = () => (B.remote().add ? (B.remote().library || '') + (fx.experiments.projects || []).map((p) => p.id).join(',') : '');
  let listed = offered();
  async function refreshRuns(force) {
    const open = window.Boot.project;
    try { await window.Boot.load(['experiments']); } catch { return; }
    const act = fx.experiments.active || '', mark = act + '|' + (fx.experiments.runs || []).map((r) => r.id + r.status).join(',') + '|' + offered();
    if (!force && mark === seen) return; seen = mark;
    const was = running; running = act;
    const changed = offered() !== listed; listed = offered();
    await window.Boot.load(['sessions', 'data_roots'].concat(changed ? ['library', 'rig_templates'] : []));
    /* Another experiment was opened meanwhile: what was read is not its own, and it has been built from its own parts. */
    if (open !== window.Boot.project) return;
    K.drop('/api/runs/'); K.drop('/api/data/'); K.drop(OVERVIEW); K.build();
    /* A run of this experiment has ended: the form's session number moves on, as it would after a reload (unless it was changed meanwhile). Only a run that wrote a session folder: a launch that failed or was refused before it did keeps its number for the next try. */
    const ended = was && was !== act ? K.sessions.find((x) => x.launch === was) : null;
    if (ended && ended.wrote) { const next = window.Gate.nextSession(S().sessionNo, ended.ses); if (next !== String(S().sessionNo)) { K.setup.sessionNo = next; K.store.set('setup.' + proj.id, K.setup); } }
    rerender(true);
  }
  S4.refreshRuns = refreshRuns;
  /* The page around this one put an experiment on this machine: the lists are read again, until the machine has read its library again too. */
  let installing = 0;
  async function installed() {
    clearTimeout(installing);
    await window.Boot.load(['library', 'rig_templates']); await refreshRuns(true);
    if (fx.library.refreshing) { clearTimeout(installing); installing = setTimeout(installed, 1500); }
  }
  window.addEventListener('alhazen-refresh', installed);
  /* Another experiment was opened in place: the run this page showed, its estimate and what Results had chosen were the old one's. */
  K.onOpen.push(() => {
    Object.assign(run, {state: 'ready', id: '', key: '', href: '', at: 0, fresh: false, confirm: false, starting: false, stopping: false, error: '', stopAsked: false});
    restored = false; seen = ''; running = fx.experiments.active || '';
    clearTimeout(est.timer); Object.assign(est, {key: '', answer: null, error: '', pending: false, timer: 0});
    window.Compare.pick({field: '', row: ''});
    if (cfg.ui) cfg.ui.close();
  });
  function onDone() { refreshRuns(true); }
  function live() {
    const s = cur(), total = () => (est.answer && est.answer.counts && est.answer.counts.trials) || 0;
    const kept = run.state === 'running' ? null : s || K.last;
    const recorded = kept && B.trialMode(kept.mode) && kept.hasData && kept.root && kept.dataId;
    const page = recorded && kept.page === 'figures/live_monitor.html';
    if (run.state === 'running' && s) { Live.start(document.body, {run: s.launch, started: s.started, total: total(), restart: run.fresh, onDone, media: (d) => B.sessionMedia(s, d)}); run.fresh = false; }
    else if ((run.state === 'done' || run.state === 'stopped') && s) Live.final(document.body, {run: s.launch});
    /* The last run's record, of a launch without trials: its report is read once, into the same place. */
    else if (s || K.last) { const x = s || K.last; if (!B.trialMode(x.mode) && x.launch) Live.final(document.body, {run: x.launch}); else Live.stop(); }
    else Live.stop();
    Live.root = Live.root || document.body;
    const drops = recorded && !['running', 'starting', 'stopping'].includes(kept.status) && document.querySelector('[data-live="drops"]');
    Live.saved(page || drops ? K.runQuery(kept) : '', page);
  }
  function tick() {
    const t = mmss(Live.t);
    document.querySelectorAll('[data-r4-clock]').forEach((n) => { if (n.textContent !== t) n.textContent = t; });
  }
  function route(path, parts, q) {
    /* The address says which experiment is open (Boot.target): no route is Overview, or Live session of the
     * experiment a session is running in; a route without an experiment is the open one's, and is rewritten
     * in place so Back, Forward and a reload come back here. */
    const Boot = window.Boot, to = Boot.target();
    /* Another experiment was asked for while a session runs in this one: the page stays as it is, its monitor too. */
    if (to.blocked && shownHash) {
      try { history.replaceState(null, '', location.pathname + location.search + shownHash); } catch { /* file:// in some browsers */ }
      K.toast(`A session is running in ${(K.projects.find((x) => x.id === to.project) || proj).title}. Stop it before opening another experiment.`); return;
    }
    if (to.hash !== location.hash) { try { history.replaceState(null, '', location.pathname + location.search + to.hash); } catch { /* file:// in some browsers */ } const p = parse(); parts = p.parts; path = '/' + parts.join('/'); q = p.q; }
    q.delete('project');
    if (to.blocked) K.toast(`A session is running in ${(K.projects.find((x) => x.id === to.project) || proj).title}. Stop it before opening another experiment.`);
    /* Another experiment: it is read and opened in place, then this route is drawn. Until then the page stays as
     * it is, dimmed (body.is-opening), under the same sidebar and breadcrumb. */
    if (to.project !== (Boot.opening == null ? Boot.project : Boot.opening)) {
      const opened = Boot.switch(to.project);
      if (Boot.opening != null) opened.then((ok) => { if (ok) window.dispatchEvent(new HashChangeEvent('hashchange')); });
    }
    if (Boot.opening != null) return;
    shownHash = location.hash;
    const p0 = parts[0], open = cfg.ui ? cfg.ui.take(q) : null;
    /* The Session menu has no Run or History: their old addresses go to the new pages. */
    if (cfg.menu && (p0 === 'run' || p0 === 'history')) { location.replace('#/' + [p0 === 'run' ? 'setup' : 'sessions'].concat(parts.slice(1)).join('/') + (q.toString() ? '?' + q : '')); return; }
    ctx = {path, parts, q, p0, state: run.state};
    derive(); if (onRun(p0) && !syncRun(q)) return;
    ctx.state = run.state; ctx.active = run.state === 'running'; ctx.sub = parts[1] || '';
    run.confirm = false; overlay = false; applySide(); document.body.classList.remove('fit');
    const main = document.getElementById('main'), exp = [S4.href('/' + RP()), `<span title="${esc(K.expTip(proj))}">${esc(proj.title)}${K.expTwin(proj) ? ` <span class="crumbsub mono">${esc(K.expFolder(proj))}</span>` : ''}</span>`];
    let html;
    /* A page that fails as a whole says so in its place; the sidebar, the breadcrumb and the other pages go on. */
    const draw = () => {
    if (p0 === 'overview') { if (K._nav && !K._bg) K.drop(OVERVIEW); crumb(['Overview']); html = pages.overview(); }
    else if (p0 === 'settings') { const [t, fn] = pages.settings[parts[1]] || pages.settings.experiments; crumb([t]); html = `<h1>${t}</h1>${t === 'Rigs' ? B.machineIntro() : ''}${fn()}`; }
    else if (p0 === HP() && parts[1]) { const s = K.session(parts[1]); crumb([exp, ['#/' + HP(), HN()], esc(s ? s.name : parts[1])]); html = phead() + (s ? pages.record(s) : `<div class="empty"><h3>No such session</h3><p class="muted">This experiment has no session “${esc(parts[1])}”.</p><a class="key" href="#/${HP()}">All in ${HN()}</a></div>`); }
    else if (p0 === 'monitor') { crumb([exp, cfg.menu ? ['#/live', 'Live session'] : ['#/run', 'Run'], 'Live monitor']); html = phead() + pages.monitor(); }
    else if (p0 === RP()) { crumb([exp, cfg.menu ? 'Session setup' : 'Run']); html = phead() + cfg.run(ctx); }
    else if (cfg.menu && p0 === 'live') { crumb([exp, 'Live session']); html = cfg.live(ctx); }
    else if (cfg.menu && p0 === 'sessions') { crumb([exp, 'Sessions']); html = phead() + pages.history(); }
    else if (cfg.menu && p0 === 'results') { const all = K.sessions.filter((x) => x.hasData), s = all.find((x) => x.id === parts[1]) || (run.state === 'done' && cur() && cur().hasData ? cur() : all[0]) || null; const cmp = s && parts[2] === 'compare', other = cmp ? all.find((x) => x.id === parts[3]) || null : undefined; crumb(cmp ? [exp, ['#/results', 'Results'], [`#/results/${s.id}`, esc(s.name)], 'Compare'] : parts[1] && s ? [exp, ['#/results', 'Results'], esc(s.name)] : [exp, 'Results']); html = phead() + pages.results(s, other); }
    else { const id = ['general', 'data'].concat(cfg.menu ? [] : ['history']).includes(p0) ? p0 : 'general'; crumb([exp, NAV.find((n) => n[0] === id)[1]]); html = phead() + pages[id](); }
    };
    try { draw(); } catch (x) { window.Safe.report(`Page ${path}`, x); html = window.Safe.html(`Page ${path}`, x); }
    window.Safe.each('The page frame', [() => chrome(p0, parts)]);
    main.innerHTML = html;
    watchLaunch(main);
    window.Safe.each('The page frame', [() => { document.title = `${document.getElementById('crumb').lastElementChild.textContent} · Alhazen dashboard`; }, live]);
    if (open) cfg.ui.restoreLater(open);
  }
  /* The launch row is its own step and comes first: nothing else on the page can keep Start run from being drawn. */
  (K.onRefresh = K.onRefresh || []).unshift(function launchRow() { renderLaunch(); });
  K.onRefresh.push(
    function rigLamps() {
      const s = S(), et = (K.rig(s.rig).values.devices || {}).eyetracker;
      document.querySelectorAll('[data-r4-lamps]').forEach((n) => { n.innerHTML = K.lamps(s.rig).filter((l) => !l.device || !window.DeviceView || K.rig(s.rig).problem).map((l) => `<div class="lrow"><span class="lamp ${l.state}" aria-hidden="true"></span><span><b>${esc(l.name)}</b> · ${esc(l.word)}</span><span class="reading">${esc(l.name === 'Eye tracker' && et ? `${et.backend === 'viewpixx' ? 'TRACKPixx3 (viewpixx)' : et.backend} · ${et.calibration_type}${et.backend === 'viewpixx' ? ` · species ${s.species || 'not set'}` : ''}` : l.reading)}</span></div>`).join(''); });
      /* The notice follows what a launch would run: "Use for this run" values stand in for the saved ones, as in S4.draft. */
      const r = K.rig(s.rig), run = K.tempRig && K.tempRig.name === r.name ? (K.tempRig.values.devices || {}).eyetracker : et;
      document.querySelectorAll('[data-eye-naming]').forEach((n) => { const t = B.eyesUnknown(run); n.textContent = t; n.hidden = !t; });
      document.querySelectorAll('[data-eye-species-note]').forEach((n) => { const t = B.speciesUnset(run, s.species, (K.tempParams || {}).subject_kind); n.textContent = t; n.hidden = !t; });
    },
    /* An interpreter with no PsychoPy: said beside Mode, with the mode the launcher can still run there. */
    function modeCaution() { const c = S4.caution(), none = proj.id && 'psychopy_version' in proj && proj.psychopy_version === null;
      document.querySelectorAll('[data-mode-caution]').forEach((n) => { n.hidden = !c; n.innerHTML = c ? `<span class="lamp warn" aria-hidden="true"></span><span>${esc(none ? `${K.mode(S().mode).label} opens a PsychoPy window, and this experiment’s interpreter has no PsychoPy. Simulate with Headless simulation and Record movies run without it.` : c)}${none ? ' <button type="button" class="key small" data-act="r4-headless">Use headless Simulate</button>' : ''}</span>` : ''; });
    },
    function seedHint() { const s = S();
      document.querySelectorAll('[data-seed]').forEach((n) => { n.placeholder = ['run', 'test', 'simulate'].includes(s.mode) ? 'new each run…' : '0'; });
      document.querySelectorAll('[data-seed-help]').forEach((n) => { n.textContent = ['run', 'test', 'simulate'].includes(s.mode) ? 'Leave the seed empty to draw a new one for every run: the session records the seed it drew and Sessions shows it. Type a seed only to repeat a session.' : 'Leave the seed empty for seed 0, as on the command line; type another for a different random draw of the stimulus.'; });
    },
    function taskLine() { const s = S();
      const ps = (proj.parameter_sets || []).find((p) => p.label === s.paramSet) || (proj.parameter_sets || [])[0];
      /* A set with no file runs on the defaults written in the task's code: there is no file to name. */
      const kept = ps && (ps.params ? `<span class="mono">${esc(ps.params)}</span>` : 'the task’s own defaults');
      document.querySelectorAll('[data-r4=taskline]').forEach((n) => { n.innerHTML = !ps ? 'This experiment declares no task parameters.' : K.tempParams && K.tempParamsOf === ps.label ? `Runs with ${kept}, changed for this run.` : ps.task ? `Runs the task <span class="mono">${esc(ps.task)}</span> with ${kept}.` : `Runs with ${kept}.`; });
    },
    function lastSite() { const who = S4.siteSubject(), last = K.lastSite(who), set = S4.site(), nb = (t) => `<span class="nb">${esc(t)}</span>`;
      /* Each token stays whole (sub-m1:, diameter 4 dva, ses 12); the line breaks between them. */
      const v = last && last.site, tokens = last ? ['Last site for', `sub-${who}:`, `(${v.rf_center_dva[0]}, ${v.rf_center_dva[1]}) dva,`, `diameter ${v.rf_size_dva} dva${v.area ? ',' : ''}`].map(nb).concat(v.area ? [esc(v.area)] : [], last.ses ? [nb(`· ses ${last.ses}`)] : []) : [];
      /* Redrawn only when it changes: leaving a field refreshes the page between the press and the release of a click
       * on Use or Clear, and a key replaced in between would never be clicked. */
      document.querySelectorAll('[data-r4=lastsite]').forEach((n) => { const html = (last ? `${tokens.join(' ')} <button type="button" class="key small" data-act="r4-site-last">Use</button>` : who ? `No site recorded for ${nb(`sub-${who}`)}.` : '') + (set ? ' <button type="button" class="key small" data-act="r4-site-clear">Clear</button>' : ''); if (n._drawn !== html) { n._drawn = html; n.innerHTML = html; } }); },
    /* Also K.siteLeft's whole redraw: leaving a field changes which errors show and nothing else on the page. */
    K.drawSiteErrors = function siteErrors() { const errs = S4.siteErrors(), bad = new Set(errs.map((e) => e.field));
      document.querySelectorAll('[data-site]').forEach((n) => { if (bad.has(n.dataset.site)) { n.setAttribute('aria-invalid', 'true'); n.setAttribute('aria-describedby', 'site-err'); } else { n.removeAttribute('aria-invalid'); n.removeAttribute('aria-describedby'); } });
      document.querySelectorAll('[data-r4=siteerr]').forEach((n) => { n.hidden = !errs.length; n.textContent = errs.map((e) => e.text).join(' '); }); },
    function subjectFacts() { const s = S();
      const who = K.subjects.find((x) => x.code === s.subject);
      document.querySelectorAll('[data-r4=facts]').forEach((n) => { n.hidden = !!s.usubject; n.textContent = S4.subjectFacts(who, s); });
      document.querySelectorAll('select[data-bind=subject]').forEach((n) => { n.disabled = !!s.usubject; if (s.usubject) n.title = SUBJ_TYPED_WHY; else n.removeAttribute('title'); if (n._lb) window.U5.enhance(n.parentNode); });
    });

  async function start(m) {
    if (S4.blocker(m) || run.starting) { const set = S4.site(); if (set && set.error && !K.siteTried) { K.siteTried = true; K.refresh(); } return; }
    run.starting = true; run.error = ''; run.stopAsked = false; renderLaunch();
    try { const r = await window.Boot.api('/api/runs', S4.request(m)); run.id = r.id; run.fresh = true; K.tempRig = K.tempTarget = K.tempTargetOf = K.tempParams = null; K.acts['r4-site-clear'](); }
    catch (e) { run.error = e.message; }
    run.starting = false;
    await refreshRuns(true);
    if (!run.error && onRun(ctx.p0)) replaceHash(S4.runHref({settings: null, out: null, empty: null, wide: cfg.wide ? cfg.wide() : null}, cfg.startSub));
  }
  document.addEventListener('change', (e) => { if (e.target.dataset && e.target.dataset.measure) K.acts['r4-measure'](e.target); });
  /* ---- Actions ---- */
  Object.assign(K.acts, {
    'r4-side': () => { if (narrow.matches) overlay = !overlay; else { userFolded = !userFolded; try { localStorage.setItem('adc.r4.side', userFolded ? 'folded' : 'open'); } catch { /* ignore */ } } applySide(); },
    'r4-theme': (el) => {
      themeChoice = el.dataset.arg;
      const t = themeChoice === 'system' ? (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light') : themeChoice;
      K.setTheme(t);
      if (themeChoice === 'system') { try { localStorage.removeItem('adc.theme'); } catch { /* ignore */ } }
      try { const u = new URL(location.href); if (themeChoice === 'system') u.searchParams.delete('theme'); else u.searchParams.set('theme', themeChoice); history.replaceState(null, '', u); } catch { /* file:// in some browsers */ }
      document.querySelectorAll('[data-act="r4-theme"]').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.arg === themeChoice)));
    },
    'r4-start': () => start(S().mode),
    'r4-headless': () => { K.setup.headless = true; K.setSetup('mode', 'simulate'); if (ctx.p0 === RP()) quiet(S4.runHref({mode: 'simulate'})); if (K.rerender) K.rerender(); },
    'r4-simfirst': () => { K.toast('Simulate first: the same choices with a simulated subject'); start('simulate'); },
    'r4-stop': () => { run.confirm = true; renderLaunch(); const b = document.querySelector('[data-act="r4-stop-no"]'); if (b) b.focus(); },
    'r4-stop-no': () => { run.confirm = false; renderLaunch(); const b = document.querySelector('[data-act="r4-stop"]'); if (b) b.focus(); },
    'r4-stop-yes': async () => { run.confirm = false; run.stopping = true; run.stopAsked = true; renderLaunch(); Live.release();
      try { await window.Boot.api('/api/stop', {id: run.id}); } catch (e) { run.stopping = false; K.toast(K.errLine(e.message)); }
      refreshRuns(true); },
    'r4-otab': (el) => { const box = el.parentNode; box.querySelectorAll('[role=tab]').forEach((t) => t.setAttribute('aria-selected', String(t === el))); box.parentNode.querySelectorAll(':scope > [role=tabpanel]').forEach((p) => { p.hidden = p.id !== 'op-' + el.dataset.arg; }); quiet(S4.runHref({out: el.dataset.arg})); },
    'r4-dismiss': () => { try { localStorage.setItem(DISMISSED, JSON.stringify(Object.assign(dismissed(), {[proj.id]: run.id}))); } catch { /* ignore */ } run.id = ''; run.stopAsked = false; rerender(); },
    /* Opened by this tab, not on its own (no noopener): the new tab starts with a copy of this tab's sessionStorage, where the API token is kept. */
    'r4-monitor': () => { window.open(location.pathname + location.search + monitorHref(), '_blank'); },
    'r4-measure': (el) => { const k = el.dataset.measure, l = (S().measurements || []).filter((x) => x !== k); if (el.checked) l.push(k); K.setSetup('measurements', l); renderLaunch(); },
  });
  document.addEventListener('change', (e) => { if (e.target.dataset && e.target.dataset.bind === 'mode' && ctx.p0 === RP()) quiet(S4.runHref({mode: e.target.value})); if (e.target.matches && e.target.matches('[data-r4-goto]') && e.target.value) location.hash = e.target.value; });
  /* Results' Compare (workspace_compare.js): the linked condition follows the pointer, a tap and the selector's keys in
   * place; another panel is drawn again from the answer already read. */
  const cmpRoot = (t) => (t && t.closest ? t.closest('[data-cmp-root]') : null);
  const cmpRow = (e) => { const t = e.target && e.target.closest ? e.target.closest('[data-cmp-row]') : null; if (t) window.Compare.select(cmpRoot(t), Number(t.dataset.cmpRow)); };
  document.addEventListener('mouseover', cmpRow); document.addEventListener('click', cmpRow);
  document.addEventListener('change', (e) => { const t = e.target; if (!t.dataset || !cmpRoot(t)) return;
    if (t.dataset.cmpPick !== undefined) window.Compare.select(cmpRoot(t), Number(t.dataset.cmpPick));
    else if (t.dataset.cmpChoose !== undefined) { window.Compare.pick({field: t.value}); rerender(); } });

  /* The skip link moves focus; its #main is not a route. */
  document.addEventListener('click', (e) => { const a = e.target.closest('a.skip'); if (!a) return; e.preventDefault(); const m = document.getElementById('main'); m.setAttribute('tabindex', '-1'); m.focus(); m.scrollIntoView(); });
  Object.assign(S4, {pages, panel, rec, runTag});
  S4.mount = (c) => {
    /* Every block, page and output part is a guarded part of its page (workspace_safe.js). */
    const Safe = window.Safe;
    Safe.wrap(B, 'Block '); Safe.wrap(pages, 'Page ');
    for (const k of Object.keys(pages.settings || {})) { const fn = pages.settings[k][1]; pages.settings[k][1] = () => Safe.part(`Settings ${k}`, fn); }
    for (const k of ['form', 'output', 'recent', 'launch']) { const fn = S4[k]; S4[k] = (...a) => Safe.part(`Session ${k}`, fn, ...a); }
    for (const k of ['run', 'live']) { const fn = c[k]; if (fn) c[k] = (...a) => Safe.part(`Page ${k}`, fn.bind(c), ...a); }
    cfg = c; shell(); applySide();
    window.Boot.pages = {home: RP(), live: cfg.menu ? 'live' : 'run'};
    /* A run being started is not left for another experiment either. */
    window.Boot.hold = () => run.starting;
    setInterval(tick, 250);
    setInterval(() => { if (!document.hidden) refreshRuns(false); }, 2000);
    K.rerender = rerender;
    K.router(route);
  };
})();
