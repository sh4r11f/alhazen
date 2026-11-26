/* Round 4 shell: the old dashboard's organization (sidebar tree, Settings
 * menu, breadcrumb, one form "Configure a run", Run output) in the Rams +
 * Signal look. One implementation for the three round 4 prototypes, which
 * differ only in how they lay out the Run page:
 *
 *   S4.mount({n, name, startSub, run(ctx) -> html})
 *   S4.form({cols, end})   the form, in one column or two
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
  const SHORT = 'MIB RDK';
  const f = B.f, say = B.say, key = B.key;
  if (proj.measurements.length && !K.modes.some((m) => m.id === 'measure')) K.modes.push({id: 'measure', label: 'Measure rig', desc: 'Check the physical display, response keys and eye tracker.'});
  const REFUSED = K.sessions.find((s) => s.mode === 'test' && s.failure);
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
    exp: svg('<path d="M3 6.5A1.5 1.5 0 0 1 4.5 5h3l1.5 2h6.5A1.5 1.5 0 0 1 17 8.500v6a1.5 1.5 0 0 1-1.5 1.5h-11A1.5 1.5 0 0 1 3 14.500z"/>'),
    play: '<svg viewBox="0 0 20 20" width="16" height="16" fill="currentColor" aria-hidden="true" focusable="false"><path d="M6 3.8l10 6.2-10 6.2z"/></svg>',
    stop: '<svg viewBox="0 0 20 20" width="16" height="16" fill="currentColor" aria-hidden="true" focusable="false"><rect x="5" y="5" width="10" height="10" rx="1.5"/></svg>',
  };
  const MARK = '<svg class="brandmark" viewBox="0 0 64 64" aria-hidden="true" focusable="false"><path class="mark-ink" d="M7.83 56.61L11.81 49.72L11.98 49.52L12.21 49.35L12.38 49.28L12.64 49.24L20.6 49.24L16.62 42.35L16.55 42.2L16.51 42.01L16.5 41.82L16.53 41.64L16.62 41.39L26.31 24.61L26.49 24.39L26.73 24.23L26.92 24.16L27.12 24.13L27.41 24.16L27.6 24.23L27.77 24.33L27.92 24.47L28.02 24.61L37.41 40.87L44.77 40.87L27.17 10.39L4.15 50.24ZM55.59 57.61L59.27 51.24L13.24 51.24L9.57 57.61ZM26.59 40.87L30.85 33.5L27.17 27.13L19.23 40.87Z"/><path class="mark-face" d="M22.91 49.24L59.27 49.24L36.26 9.39L28.9 9.39L47.38 41.39L47.45 41.55L47.49 41.75L47.5 41.95L47.46 42.14L47.34 42.41L47.14 42.64L46.89 42.79L46.7 42.85L46.52 42.87L19.23 42.87Z"/></svg>';

  /* ---- Routes: every state is in the hash; the theme is in the query string ---- */
  let cfg = {}, ctx = {parts: ['run'], q: new URLSearchParams(), p0: 'run', state: 'ready'};
  const run = (S4.run = {state: 'ready', key: '', href: '', at: 0, fresh: false, confirm: false});
  const STATES = ['running', 'done', 'refused', 'stopped'];
  /* Route names: the old menu's Run and History, or the Session menu's pages. */
  const RP = () => (cfg.menu ? 'setup' : 'run'), HP = () => (cfg.menu ? 'sessions' : 'history'), HN = () => (cfg.menu ? 'Sessions' : 'History');
  const onRun = (p0) => p0 === RP() || (!!cfg.menu && p0 === 'live');
  const rec = (s) => `#/${HP()}/${s.id}`;
  const parse = () => { const raw = (location.hash || '#/').slice(1) || '/'; const [path, qs] = raw.split('?'); return {path, parts: path.split('/').filter(Boolean), q: new URLSearchParams(qs || '')}; };
  S4.href = (path, params = {}) => { const q = new URLSearchParams(); for (const [k, v] of Object.entries(params)) if (v != null && v !== '' && v !== false) q.set(k, v === true ? '1' : v); const s = q.toString(); return '#' + path + (s ? '?' + s : ''); };
  /* The Run page's address with some parameters changed (null removes one). */
  S4.runHref = (changes = {}, subPath) => {
    const cur = onRun(ctx.p0) ? Object.fromEntries(ctx.q) : {};
    const sp = subPath === undefined ? (ctx.p0 === RP() && ctx.parts[1] ? ctx.parts[1] : '') : subPath;
    return S4.href('/' + (onRun(ctx.p0) ? ctx.p0 : RP()) + (sp ? '/' + sp : ''), Object.assign(cur, changes));
  };
  const hashNow = () => (cfg.ui ? cfg.ui.clean(location.hash) : location.hash);
  const rerender = () => window.dispatchEvent(new HashChangeEvent('hashchange'));
  const replaceHash = (href) => { if (location.hash === href) rerender(); else location.replace(href); };
  const quiet = (href) => { try { history.replaceState(null, '', href); } catch { /* file:// in some browsers */ } const p = parse(); ctx.q = p.q; if (onRun(ctx.p0) && run.state !== 'ready') run.href = hashNow(); };
  const mmss = (s) => { s = Math.max(0, Math.floor(s)); return String(Math.floor(s / 60)).padStart(2, '0') + ':' + String(s % 60).padStart(2, '0'); };
  const when = (iso) => `${K.date(iso)}, ${K.time(iso)}`;
  const whenShort = (iso) => `${K.date(iso).replace(/ \d{4}$/, '')}, ${K.time(iso)}`;
  const runTag = (s) => (s.failure && s.failure.kind === 'refused' ? '<span class="tag bad">Refused</span>' : K.statusTag(s));

  /* ---- What the form would start ---- */
  const S = () => K.setup;
  const usesWho = () => ['run', 'test', 'simulate', 'training'].includes(S().mode);
  const usesParams = () => ['run', 'test', 'simulate', 'demo', 'movie'].includes(S().mode);
  const subjectText = () => (S().usubject ? 'sub-' + S().usubject : 'sub-' + S().subject);
  S4.summary = () => {
    const parts = [K.mode(S().mode).label];
    if (usesParams()) parts.push(S().paramSet);
    parts.push(S().rig);
    if (usesWho()) parts.push(`${subjectText()}, session ${S().sessionNo}`);
    return parts.join(' · ');
  };
  /* Why Start cannot go, in plain words, naming the stage to fix. */
  S4.blocker = (m = S().mode) => {
    const s = S();
    if (usesWho()) {
      if (!(Number(s.sessionNo) >= 1) || (cfg.ui && !Number.isInteger(Number(s.sessionNo)))) return `Session must be ${cfg.ui ? 'a whole number, ' : ''}1 or more. Fix it in stage 2, Subject & session.`;
      if (s.usubject && ['run', 'test'].includes(m) && !s.uinitials) return `${K.mode(m).label} needs the initials of sub-${s.usubject}. Type them in stage 2, Subject & session.`;
    }
    if (['test', 'simulate'].includes(m) && (!(Number(s.trials) >= 1) || (cfg.ui && !Number.isInteger(Number(s.trials))))) return `Trials per condition must be ${cfg.ui ? 'a whole number, ' : ''}1 or more. Fix it in stage 3, Run options.`;
    if (m === 'run' && !K.rig(s.rig).values.real_data) return `Rig config “${s.rig}” keeps rehearsal data only, so it cannot collect a real session. Choose another in stage 4, Rig.`;
    return '';
  };
  const stageOf = (name) => { const hidden = !usesWho(); return {rig: hidden ? 3 : 4}[name]; };

  /* ---- The form ---- */
  const sw = (bind, label, whenAttr) => `<label class="sw"${whenAttr ? ` data-when="${whenAttr}"` : ''}><input type="checkbox" role="switch" data-bind="${bind}" name="${bind}"${S()[bind] ? ' checked' : ''}>${label}</label>`;
  const stage = (id, title, body, whenAttr) => `<section class="cstage" aria-labelledby="st-${id}"${whenAttr ? ` data-when="${whenAttr}"` : ''}><h3 class="stage-title" id="st-${id}">${title}</h3>${body}</section>`;
  const SEXES = [['', 'Not recorded'], 'female', 'male', 'other', ['prefer_not_to_say', 'prefer not to say']];
  S4.form = ({cols = 1, end = '', head = ''} = {}) => {
    const s = S(), last = ctx.state === 'refused' ? REFUSED : K.last, presets = fx.session_rig.calibration_presets.presets;
    const mode = stage('mode', '<label for="f-mode">Mode</label>', `<select id="f-mode" data-bind="mode" name="mode">${K.opts(K.modes.map((m) => [m.id, m.label]), s.mode)}</select><p class="muted" data-mode-desc aria-live="polite"></p>`);
    const who = stage('who', 'Subject &amp; session', `<div class="who-row">
        ${f('Subject', `<select data-bind="subject" name="subject">${K.opts(K.subjects.map((x) => [x.code, `sub-${x.code} · ${x.initials}`]), s.subject)}</select>`)}
        ${f('Session', `<input class="num" type="number" min="1" data-bind="sessionNo" name="sessionNo" autocomplete="off" value="${esc(s.sessionNo)}">`)}
        ${f('Experimenter', `<select data-bind="experimenter" name="experimenter">${K.opts(K.experimenters.map((e) => e.name), s.experimenter)}</select>`)}</div>
      <p class="taskline" data-r4="facts"></p>
      <details class="fold typed"${s.usubject ? ' open' : ''}><summary>Type an unregistered subject instead</summary><div class="frow">
        ${f('Subject ID', `<input data-bind="usubject" name="usubject" autocomplete="off" spellcheck="false" placeholder="e.g. s01…" value="${esc(s.usubject)}">`)}
        ${f('Initials', `<input data-bind="uinitials" name="uinitials" autocomplete="off" spellcheck="false" maxlength="5" placeholder="e.g. HD…" value="${esc(s.uinitials)}">`)}
        ${f('Age (years)', `<input data-bind="uage" name="uage" inputmode="decimal" autocomplete="off" maxlength="5" placeholder="optional…" value="${esc(s.uage)}">`)}
        ${f('Sex', `<select data-bind="usex" name="usex">${K.opts(cfg.ui && window.O5 ? [['', 'Not recorded'], ...window.O5.sexes.options.map((o) => o.slice(0, 2))] : SEXES, s.usex)}</select>`)}</div></details>`, 'mode=run|test|simulate|training');
    const options = stage('options', 'Run options', `<div class="frow" data-when="mode=run|test|simulate|demo|movie">
        ${f('Random seed', `<input class="num" type="number" min="0" step="1" inputmode="numeric" data-bind="seed" name="seed" autocomplete="off" data-seed value="${esc(s.seed)}">`)}
        <div data-when="mode=test|simulate">${f('Trials per condition', `<input class="num" type="number" min="1" data-bind="trials" name="trials" autocomplete="off" value="${esc(s.trials)}">`)}</div></div>
      <div class="checks" data-when="mode=run|test|simulate|demo|measure">${sw('headless', 'Headless simulation', 'mode=simulate')}${sw('mouseGaze', 'Mouse as gaze', 'mode=test')}${sw('windowed', 'Windowed display')}</div>
      <div class="checks" role="group" aria-labelledby="lm-label" data-when="mode=run|test|simulate|measure"><span class="label" id="lm-label">Live monitor</span>${sw('gazeTraces', 'Gaze traces')}${sw('camera', 'Eye camera')}</div>
      <div class="stack tight" data-when="mode=movie"><div class="frow">
        ${f('Movie scale', `<select name="scale">${K.opts([['0.25', '¼ resolution'], ['0.5', '½ resolution'], ['1', 'Full resolution']], '0.5')}</select>`)}
        ${f('Sheet columns', '<input class="num" type="number" min="1" name="columns" autocomplete="off" placeholder="Automatic…">')}</div>
        <label class="sw"><input type="checkbox" role="switch" name="sheet">Combine clips into a contact sheet</label>
        ${f('Clip names (optional, comma separated)', '<input name="clips" autocomplete="off" spellcheck="false" placeholder="Leave empty to record every clip…">')}</div>
      ${f('<span data-when="mode=run|test|simulate|demo|movie|measure">Extra run.py arguments (optional)</span><span data-when="mode=preview">Extra script arguments (optional)</span>', `<input class="mono" data-bind="extra" name="extra" autocomplete="off" spellcheck="false" placeholder="e.g. --curriculum configs/shaping.yaml…" value="${esc(s.extra)}">`)}`);
    const rig = stage('rig', 'Rig', `<div class="pick three">${f('Rig config', `<select data-bind="rig" name="rig">${K.opts(K.rigs.map((r) => [r.name, r.name + (r.default ? ' (default)' : '')]), s.rig)}</select>`)}${key('Settings', 'r4-rig', '', 'setkey')}${key('Measure rig', 'measure')}</div>
      <div class="display lamps" data-r4-lamps role="group" aria-label="What this rig config reports"></div>
      <div data-eye-species>${f('TRACKPixx3 species', `<select data-bind="species" name="species">${K.opts([['', 'Not set (keep the device setting)'], 'human', 'nhp'], s.species)}</select>`)}</div>
      <div class="pick three" data-when="mode=run|test|simulate">${f('Calibration preset', `<select data-bind="preset" name="preset">${K.opts(Object.entries(presets).map(([k, v]) => [k, v.label]), s.preset)}</select>`)}${key('Settings', 'r4-cal', '', 'setkey')}<div class="calprev" data-preset-preview role="img" aria-label="Calibration target preview"></div></div>`);
    const task = stage('task', '<label for="f-params">Task parameters</label>', `<div class="pick"><select id="f-params" data-bind="paramSet" name="paramSet">${K.opts(proj.parameter_sets.map((p) => p.label), s.paramSet)}</select>${key('Settings', 'r4-params', '', 'setkey')}</div><p class="taskline" data-r4="taskline"></p>`, 'mode=run|test|simulate|demo|movie');
    const measure = stage('measure', 'Measurements', `<p class="taskline">Run in a fixed order into one report.</p><div class="mlist">${proj.measurements.map((m, i) => `<label class="check"><input type="checkbox" name="mx-${esc(m.key)}"${i < 2 ? ' checked' : ''}> <span>${esc(m.title)} <span class="muted">· ${esc(m.group)}</span></span></label>`).join('')}</div>`, 'mode=measure');
    return `<section class="panel cfg${cols === 2 ? ' two' : ''}" aria-labelledby="cfg-title"><div class="panel-head"><h2 id="cfg-title">Configure a run</h2><p class="lastline">Same as the last ${last.failure ? 'launch' : 'run'}: ${esc(last.modeLabel)} · sub-${esc(last.subject)} · ses ${last.ses} · ${whenShort(last.started)}</p>${head}</div>
      <form id="launch-form" class="cfg-cols"><div class="cfg-col">${mode}${who}${options}</div><div class="cfg-col">${rig}${task}${measure}</div></form>${end}</section>`;
  };

  /* ---- The launch row: estimate, summary, reason, Simulate first, Start/Stop ---- */
  S4.launch = (layout) => `<div class="launch ${layout}" data-launch="${layout}"></div>`;
  S4.stateChip = () => {
    const st = run.state, map = {ready: ['off', 'Ready'], running: ['live', 'Running'], done: ['live', 'Completed'], refused: ['bad', 'Refused'], stopped: ['warn', 'Stopped']}[st];
    const t = st === 'running' ? '<span class="num" data-r4-clock>00:00</span>' : st === 'done' ? `<span class="num">${mmss(K.recorded.seconds)}</span>` : st === 'stopped' ? `<span class="num">${mmss(run.at)}</span>` : '';
    return `<span class="display statechip" data-r4-state><span class="lamp ${map[0]}" aria-hidden="true"></span>${map[1]}${t}</span>`;
  };
  function launchInner(layout) {
    const st = run.state, active = st === 'running', blk = active ? '' : S4.blocker(), m = S().mode;
    const go = active
      ? (run.confirm ? `<span class="confirm go" role="group" aria-label="Stop this run?"><b>Stop this run?</b><button type="button" class="big stopkey" data-act="r4-stop-yes">${IC.stop}Stop run</button><button type="button" class="big" data-act="r4-stop-no">Keep running</button></span>` : `<button type="button" class="big stopkey go" data-act="r4-stop">${IC.stop}Stop run</button>`)
      : `<button type="button" class="primary big go" data-act="r4-start"${blk ? ' disabled aria-describedby="launch-note"' : ''}>${IC.play}${layout === 'head' && st !== 'ready' && st !== 'refused' ? 'Start run again' : 'Start run'}</button>`;
    if (layout === 'head') {
      if (active) return go;
      if (cfg.menu) return `<a class="key" href="${S4.href('/setup', {state: STATES.includes(st) ? st : null, at: st === 'stopped' ? run.at.toFixed(1) : null})}">Go to Session setup</a>`;
      const back = `<a class="key" href="${cfg.startSub ? S4.runHref({}, 'configure') : S4.runHref({wide: null})}">${st === 'done' || st === 'stopped' ? 'Change settings' : 'Configure a run'}</a>`;
      return st === 'done' || st === 'stopped' ? go + back : back;
    }
    const sim = !active && ['run', 'test'].includes(m) ? `<button type="button" class="simfirst${layout === 'row' ? ' big' : ''}" data-act="r4-simfirst" title="Run the whole session with a simulated subject first; its data stays out of the rig’s own">Simulate first</button>` : '';
    const est = `<button type="button" class="est" data-act="open" data-name="r4-estimate" title="How the estimate is made"><span class="k">Estimate</span><span class="num">${m === 'simulate' ? esc(fx.estimate.headline) : 'not estimated'}</span></button>`;
    const sum = `<p class="sum" aria-live="polite">${active ? 'Running' : 'Will start'}: ${esc(S4.summary())}</p>`;
    let note = '';
    if (blk) note = `<p class="note bad" id="launch-note"><span class="lamp bad" aria-hidden="true"></span><span><b>Cannot start.</b> ${esc(blk)}</span></p>`;
    else if (st === 'refused') note = `<p class="note bad" id="launch-note"><span class="lamp bad" aria-hidden="true"></span><span><b>The last launch was refused:</b> ${esc(REFUSED.failure.reason.split(' — ')[0])}. Fix it in stage ${stageOf('rig')}, Rig (Settings or Measure rig).</span></p>`;
    else if (!active && S().rig === 'laptop' && !['movie', 'preview'].includes(m)) note = `<p class="note" id="launch-note"><span class="lamp warn" aria-hidden="true"></span><span>PsychoPy has no monitor profile “rig-laptop”: luminance is not calibrated. <button type="button" data-act="open" data-name="r4-env">Details</button></span></p>`;
    if (layout === 'row') return `${go}${sim}${est}<div class="txt">${active ? '' : sum}${note}</div>${S4.stateChip()}`;
    return `<div class="line1">${sum}${est}</div>${note}${go}${sim}`;
  }
  function renderLaunch() { document.querySelectorAll('[data-launch]').forEach((n) => { n.innerHTML = launchInner(n.dataset.launch); }); tick(); }

  /* ---- Run output ---- */
  const cmdFold = (s) => `<details class="fold"><summary>Command &amp; working directory</summary><pre class="display log" style="margin:0" tabindex="0">${esc('run.py ' + s.command.slice(1).join(' '))}\n${esc(proj.path)}</pre></details>`;
  /* The monitor's own tab opens where the run is: same time, paused or not, or its end. */
  const monitorHref = () => (run.state === 'done' ? S4.href('/monitor', {state: 'done'}) : S4.href('/monitor', {at: Live.t.toFixed(1), paused: !Live.playing}));
  const LIVE_PANELS = ['trial', 'session', 'behaviour', 'gaze', 'conditions', 'reward', 'rig', 'tracker', 'camera', 'phases'];
  const liveView = (running) => `<div class="liverow"><div class="stack tight">${B.stage()}${B.liveProgress()}</div>${B.watch()}</div>${running ? `<div class="row">${B.pauseKey()}</div>` : ''}${B.livePanels(LIVE_PANELS)}${B.liveNote()}`;
  /* What the output shows: the replayed session while a run is active or over,
   * the refused launch, else the last run's record. */
  const uploadNow = (s) => `<div class="stack tight">${f('Server', `<select name="up-server">${K.opts(fx.servers.servers.map((x) => [x.id, `${x.name} · ${x.protocol === 'local' ? 'folder' : x.protocol}`]), '')}</select>`)}<div class="row">${say('Upload now', 'Upload started')}${say('Later', 'Kept for later; the run stays marked Not uploaded')}</div><p class="small muted">${K.illus()} The recorded session was uploaded afterwards; its receipt is in <a href="${rec(s)}">its record</a>.</p></div>`;
  const resultsBlock = (s, upload) => `<div class="resgrid"><div class="stack">${sub('Dials', B.sessionDials(s))}${sub('Saved figures', B.sessionFigures(s))}</div><div class="stack">${sub('', B.sessionNotes(s))}${sub('Upload', upload)}<div class="row"><a class="key" href="${rec(s)}">Open this run’s record</a></div></div></div>`;
  S4.output = ({lead = '', extra = '', chip = true, empty = false, first = '', last = K.last} = {}) => {
    const st = run.state, replay = ['running', 'done', 'stopped'].includes(st);
    const s = replay ? K.recorded : st === 'refused' ? REFUSED : last;
    const head = (line, more = '') => `<div class="out-head">${lead}<h2>Run output</h2>${chip ? S4.stateChip() : ''}<span class="spacer"></span>${extra}${replay ? `<a class="key" href="${monitorHref()}" data-act="r4-monitor" target="_blank" rel="noopener">Open in new tab</a>` : ''}</div>${line ? `<p class="runline">${line}${more ? ' · ' + more : ''}</p>` : ''}`;
    if (empty) return `${head('')}<div class="empty"><h3>No run yet</h3><p class="muted">The run shows here once it starts.</p><a class="key" href="${S4.runHref({empty: null}, cfg.startSub ? 'configure' : '')}">Configure a run</a></div>`;
    const line = `${st === 'ready' ? 'Last run: ' : ''}${esc(s.modeLabel)} · sub-${esc(s.subject)} · ses ${s.ses} · ${when(s.started)}${replay ? ' ' + K.illus('Replay') : ''}`;
    const trialn = st === 'running' ? '<span class="trialn num">trial <span data-live="trial">–</span> of <span data-live="of"></span></span>' : '';
    let top = '', tabs, panels = {};
    if (st === 'running') top = B.liveWarn();
    if (st === 'stopped') top = `<div class="banner warn"><span class="lamp warn" aria-hidden="true"></span><div><b>Stopped by the operator</b> in trial <span class="num" data-live="trial"></span> of <span class="num" data-live="of"></span>, after ${mmss(run.at)}. The finished trials are kept. ${K.illus()}</div></div>`;
    if (s.failure && !replay) top = `<div class="banner bad"><span class="lamp bad" aria-hidden="true"></span><div><b>${esc(s.failure.heading)} before the first trial.</b> ${esc(s.failure.reason[0].toUpperCase() + s.failure.reason.slice(1))}.${st === 'refused' ? ` Fix it in stage ${stageOf('rig')}, Rig.` : ''}</div></div>`;
    if (replay) {
      panels.live = liveView(st === 'running');
      panels.console = `<div class="display log" style="max-height:420px" data-live="console" tabindex="0" role="log" aria-label="Console"></div>${cmdFold(s)}`;
      panels.media = `<p class="muted">${st === 'done' ? 'No screenshots or movies: this mode saved none.' : 'No screenshots or movies yet: Simulate saves none.'}</p>`;
    } else {
      panels.live = s.hasData ? `<p class="muted">The live monitor of this run was saved with its figures.</p><div class="row">${say('Open saved live monitor', 'figures/live_monitor.html opens in a new tab')}</div>` : '<p class="muted">No live monitor: the launch ended before the first trial.</p>';
      panels.console = `<pre class="display log" style="margin:0;max-height:420px" tabindex="0">${esc(s.log.trim().split('\n').slice(-14).join('\n'))}</pre>${cmdFold(s)}`;
      panels.media = B.sessionMedia(s);
    }
    if (st === 'done' || (st === 'ready' && s.hasData)) {
      panels.results = resultsBlock(s, st === 'done' ? uploadNow(s) : B.sessionUpload(s));
      tabs = ['results', 'live', 'console', 'media'];
    } else tabs = replay ? ['live', 'console', 'media'] : ['console', 'media', 'live'];
    const names = {results: 'Results', live: st === 'running' ? 'Live monitor' : replay || s.hasData ? 'Saved live monitor' : 'Live monitor', console: 'Console', media: 'Media'};
    const cur = tabs.includes(ctx.q.get('out')) ? ctx.q.get('out') : tabs.includes(first) ? first : tabs[0];
    return `${head(line, trialn)}${top}<div class="ftabs" role="tablist" aria-label="Run output" data-otabs>${tabs.map((t) => `<button type="button" role="tab" id="ot-${t}" aria-controls="op-${t}" aria-selected="${t === cur}" data-act="r4-otab" data-arg="${t}">${names[t]}</button>`).join('')}</div>
      ${tabs.map((t) => `<div role="tabpanel" id="op-${t}" aria-labelledby="ot-${t}" class="stack"${t === cur ? '' : ' hidden'}>${panels[t]}</div>`).join('')}`;
  };
  S4.recent = () => `<section class="recent" aria-labelledby="recent-title"><div class="row"><h3 id="recent-title" style="margin-right:auto">Recent runs</h3><a class="key" href="#/${HP()}">All in ${HN()}</a></div>
    <div class="mini">${K.sessions.slice(0, 3).map((s) => `<a href="${rec(s)}"><b>${esc(s.name)}</b><span class="muted">${esc(s.modeLabel)} · ${when(s.started)}${s.hasData ? ` · ${s.trials} trials` : ''}</span>${runTag(s)}</a>`).join('')}</div></section>`;

  /* ---- Dialogs: the three Settings keys, and the ones the kit lacks ---- */
  const settingsDialog = (kitName, arg, text) => {
    const spec = K.dialogs[kitName](arg), t = document.createElement('template');
    t.innerHTML = spec.body;
    const rows = t.content.querySelectorAll('.row.end'); if (rows.length) rows[rows.length - 1].remove();
    t.content.querySelectorAll('details.fold').forEach((d) => { if (d.querySelector('summary').textContent.trim() === 'YAML') d.remove(); });
    return {title: spec.title, body: `<div class="ftabs" role="tablist" aria-label="Edit as"><button type="button" role="tab" aria-selected="true" data-act="r4-dtab" data-arg="fields">Fields</button><button type="button" role="tab" aria-selected="false" data-act="r4-dtab" data-arg="text">Text (YAML or JSON)</button></div>
      <div data-dpanel="fields" class="stack">${t.innerHTML}</div><div data-dpanel="text" hidden><label class="f"><span class="sr">Config as text</span><textarea class="code" name="config-text" spellcheck="false" autocomplete="off">${esc(text)}</textarea></label></div>
      <div class="row end">${say('Save as new', 'Saved as a new config')}${say('Update config', 'Config updated')}<button type="button" class="primary" data-act="r4-use">Use for this run</button></div>`};
  };
  K.dialogs['r4-rig'] = () => settingsDialog('rig-settings', S().rig, K.rig(S().rig).text);
  K.dialogs['r4-cal'] = () => settingsDialog('calibration', '', JSON.stringify(fx.session_rig.calibration_presets.presets[S().preset], null, 2));
  K.dialogs['r4-params'] = () => settingsDialog('params', '', Object.entries(fx.task_schema.properties).map(([k, v]) => `${k}: ${JSON.stringify(v.default ?? null)}`).join('\n'));
  K.dialogs['r4-estimate'] = () => ({title: 'Estimated duration', body: B.estimate()});
  K.dialogs['r4-env'] = () => ({title: 'Environment and PsychoPy', body: B.checks()});
  K.dialogs['r4-register'] = () => ({title: 'Register an experiment', body: B.register()});

  /* ---- Pages (the old dashboard's, from the shared blocks) ---- */
  const pages = {
    general: () => `<div class="g12"><div class="c7 stack">${panel('About this experiment', B.descNotes())}${panel('Subjects', B.subjects())}${panel('Experimenters', B.experimentersBlock())}</div>
      <div class="c5 stack">${panel('Project settings', B.projectSettings())}${panel('Archive', B.archive())}</div></div>`,
    data: () => { const up = K.sessions.find((s) => s.hasData && !s.upload);
      return `${panel('Data folders and runs', B.dataFolders(rec))}<div class="g12"><div class="c6">${panel(`Upload to a server · ${esc(up.name)}`, B.sessionUpload(up))}</div><div class="c6">${panel(`Receipts · ${esc(K.recorded.name)}`, B.sessionUpload(K.recorded))}</div></div>`; },
    history: () => panel(HN(), B.sessionFilters('hist').replace('Filter sessions', 'Filter runs').replace('<span>Sort</span>', '<span>Sort by</span>') + `<div class="tablewrap"><table class="tbl" id="hist"><caption class="sr">Runs</caption><thead><tr><th>Run</th><th>Started</th><th>Mode</th><th class="num">Trials</th><th>Status</th><th>Upload</th></tr></thead><tbody>${K.sessions.map((s) => `<tr ${B.rowData(s)}><td><a class="rowlink" href="${rec(s)}">${esc(s.name)}</a></td><td class="num">${K.date(s.started)} ${K.time(s.started)}</td><td>${esc(s.modeLabel)}</td><td class="num">${s.trials}</td><td>${runTag(s)}</td><td>${K.uploadTag(s)}</td></tr>`).join('')}</tbody></table></div><p class="muted" id="hist-empty" hidden>No run matches these filters.</p>`),
    record: (s) => `<div class="row"><a class="key" href="#/${HP()}">All in ${HN()}</a></div>${B.sessionHead(s).replace('<h1>', '<h2 style="font-size:22px">').replace('</h1>', '</h2>')}${B.sessionFailure(s)}
      <div class="g12"><div class="c7 stack">${panel('Dials', B.sessionDials(s))}${panel('Saved figures', B.sessionFigures(s))}${panel('Media and the saved live monitor', B.sessionMedia(s))}</div>
      <div class="c5 stack">${panel('The setup it ran with', B.sessionSetup(s))}${panel('Notes', B.sessionNotes(s))}${panel('Data files', B.sessionFiles(s) + B.sessionTables(s))}${panel('Upload', B.sessionUpload(s))}</div></div>`,
    /* The Session menu's Results: one session's results, with a select for the others. */
    results: (s) => { const all = K.sessions.filter((x) => x.hasData);
      return panel('Results', `${f('Session', `<select name="results-session" data-r4-goto>${all.map((x) => `<option value="#/results/${x.id}"${x === s ? ' selected' : ''}>${esc(x.name)} · ${esc(x.modeLabel)} · ${when(x.started)}</option>`).join('')}</select>`)}${resultsBlock(s, run.state === 'done' && s === K.recorded && !ctx.parts[1] ? uploadNow(s) : B.sessionUpload(s))}`, 'out results'); },
    monitor: () => panel('Live monitor', `${B.liveWarn()}<div class="out"><div class="liverow"><div class="stack tight">${B.stage()}${B.liveProgress()}</div>${B.watch()}</div></div>${B.liveNote()}`, 'stack', B.pauseKey()) + B.liveAllPanels(),
    settings: {
      experiments: ['Experiments', () => `<div class="g12"><div class="c7 stack">${panel('Registered here', B.experiments('#/' + RP()))}${panel('Library', B.library())}</div><div class="c5">${panel('Register an experiment', B.register())}</div></div>`],
      rigs: ['Rigs', () => panel('Rig configs', B.rigs())],
      servers: ['Servers', () => panel('Upload servers', B.servers())],
      account: ['Account', () => panel('Account', B.account())],
    },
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
    document.body.classList.add('r4');
    document.getElementById('app').innerHTML = `<aside class="side" id="side" aria-label="Workspace">
      <div class="side-head"><a class="brand" href="#/settings/experiments" aria-label="Alhazen home">${MARK}<span class="brand-name">Alhazen<small>Experiment workspace</small></span></a>
        <button type="button" class="icon flat" id="side-toggle" data-act="r4-side" aria-controls="side">${IC.side}</button></div>
      <a class="runchip display" id="runchip" hidden></a>
      <div class="nav-head"><span class="label lbl">Experiments</span><button type="button" class="icon flat" data-act="open" data-name="r4-register" aria-label="Register an experiment" title="Register an experiment">${IC.plus}</button></div>
      <nav class="tree" aria-label="Experiments" id="tree"></nav>
      <div class="side-bottom">${cfg.ui ? `<button type="button" class="key setbtn" data-menu="settings" aria-haspopup="menu" aria-expanded="false" title="Settings">${IC.gear}<span class="lbl">Settings</span></button><div id="menu-settings" hidden aria-label="Settings"></div>` : `<details class="menu" id="setmenu"><summary class="key" title="Settings">${IC.gear}<span class="lbl">Settings</span></summary><div class="pop" id="setpop"></div></details>`}
        <p class="conn" title="Connected to localhost"><span class="lamp live" aria-hidden="true"></span><span class="lbl" aria-hidden="true">Connected to localhost</span><span class="sr">Connected to localhost</span></p></div></aside>
      <div class="mainc"><header class="top"><nav class="crumb" aria-label="Breadcrumb" id="crumb"></nav>
        <a class="illus" href="../index.html" title="Back to the prototype gallery">Idea ${cfg.n}<span class="wideonly">&nbsp;· ${esc(cfg.name)}</span></a>${key('Ask AI', 'ai')}${key('Shut down', 'shutdown')}</header>
        <main id="main"></main></div>`;
  }
  function chrome(p0, parts) {
    const here = (id) => (id === p0 ? ' aria-current="page"' : '');
    const live = '<span class="lamp live" aria-hidden="true"></span><span class="sr">, a session is running</span>';
    const links = cfg.menu
      ? MENU.map((m) => (m ? `<a href="#/${m[0]}" title="${m[1]}"${here(m[0] === 'live' && p0 === 'monitor' ? 'monitor' : m[0])}>${IC[m[2]]}<span class="lbl">${m[1]}</span>${m[0] === 'live' && run.state === 'running' ? live : ''}</a>` : '<hr>')).join('')
      : NAV.map(([id, t]) => `<a href="#/${id}" title="${t}"${here(id === 'run' && p0 === 'monitor' ? 'monitor' : id)}>${IC[id]}<span class="lbl">${t}</span></a>`).join('');
    document.getElementById('tree').innerHTML = `<a class="exp" href="#/${RP()}" title="${esc(proj.title)}">${IC.exp}<span class="lbl">${esc(proj.title)}</span></a><div class="pages">${links}</div>`;
    document.getElementById(cfg.ui ? 'menu-settings' : 'setpop').innerHTML = `${Object.entries(pages.settings).map(([id, [t]]) => `<a href="#/settings/${id}"${p0 === 'settings' && parts[1] === id ? ' aria-current="page"' : ''}>${t}</a>`).join('')}<span class="label">Theme</span>
      <div class="themeseg" role="group" aria-label="Colour theme">${[['system', 'System'], ['light', 'Light'], ['dark', 'Dark']].map(([v, t]) => `<button type="button" data-act="r4-theme" data-arg="${v}" aria-pressed="${themeChoice === v}">${t}</button>`).join('')}</div>`;
    const chip = document.getElementById('runchip');
    chip.hidden = run.state !== 'running';
    chip.href = cfg.menu ? '#/live' + runQ() : run.href || '#/run';
    chip.innerHTML = `<span class="lamp live" aria-hidden="true"></span><span class="lbl" aria-hidden="true">Running · ${SHORT}</span><span class="sr">Running, ${SHORT}</span><span class="num" data-r4-clock>00:00</span>`;
  }
  const crumb = (items) => { document.getElementById('crumb').innerHTML = ['Workspace'].concat(items).map((it, i, a) => (i === a.length - 1 ? `<span aria-current="page">${Array.isArray(it) ? it[1] : it}</span>` : Array.isArray(it) ? `<a href="${it[0]}">${it[1]}</a>` : `<span>${it}</span>`)).join('<span class="sl">/</span>'); };
  const phead = () => `<div class="phead"><h1>${esc(proj.title)}</h1><p class="pslug mono">${esc(proj.slug)} · ${esc(proj.path)}</p></div>`;

  function syncRun(q) {
    const st = q.get('state');
    if (K.modes.some((m) => m.id === q.get('mode'))) K.setup.mode = q.get('mode');
    /* A link may name the rig; it is taken once, so the picker and Reset still decide afterwards. */
    if (cfg.ui && q.has('rig')) { if (K.rigs.some((r) => r.name === q.get('rig'))) K.setup.rig = q.get('rig'); q.delete('rig'); try { history.replaceState(null, '', location.hash.replace(/([?&])rig=[^&]*&?/, '$1').replace(/[?&]$/, '')); } catch { /* file:// in some browsers */ } }
    if (!STATES.includes(st)) {
      if (run.state !== 'ready' && run.href) { location.replace(cfg.menu ? '#' + ctx.path + runQ() : run.href); return false; }
      run.state = 'ready'; return true;
    }
    const k = [st, q.get('at') || '', q.get('paused') || ''].join('|');
    /* Back to the entry of a run that has since ended shows its results, not a new replay. */
    if (st === 'running' && run.state === 'done' && run.ended === k) { location.replace(S4.href(ctx.path, Object.assign(Object.fromEntries(q), {state: 'done', at: null, paused: null}))); return false; }
    if (run.state !== st || run.key !== k) {
      run.fresh = true; run.at = Math.max(0, Math.min(Live.duration - 0.05, Number(q.get('at')) || 0)); run.paused = q.get('paused') === '1';
      if (st === 'refused' && run.state !== 'refused' && !q.get('mode')) Object.assign(K.setup, {mode: REFUSED.mode, subject: REFUSED.subject, sessionNo: String(REFUSED.ses), experimenter: REFUSED.experimenter, rig: REFUSED.rig, paramSet: REFUSED.paramSet});
    }
    run.state = st; run.key = k; run.href = hashNow(); return true;
  }
  function onDone() {
    run.ended = run.key; run.state = 'done'; run.key = 'done||'; run.confirm = false;
    const p = parse();
    if (onRun(p.parts[0])) replaceHash(S4.runHref({state: 'done', at: null, paused: null, settings: null, out: null}));
    else { run.href = S4.href('/' + RP() + (cfg.startSub ? '/' + cfg.startSub : ''), {state: 'done'}); rerender(); }
  }
  function live() {
    if (ctx.p0 === 'monitor' && run.state !== 'running') { if (ctx.q.get('state') === 'done') Live.final(document.body); else Live.start(document.body, {restart: true, at: Number(ctx.q.get('at')) || 0, paused: ctx.q.get('paused') === '1', onDone: () => document.querySelectorAll('[data-act=livepause]').forEach((b) => { b.hidden = true; })}); return; }
    if (run.state === 'running') {
      Live.start(document.body, {restart: run.fresh, at: run.fresh ? run.at : Live.t, paused: run.fresh ? run.paused : !Live.playing, onDone});
      run.fresh = false;
    } else if (run.state === 'done') Live.final(document.body);
    else if (run.state === 'stopped') Live.start(document.body, {restart: true, at: run.at, paused: true});
    else Live.stop();
  }
  function tick() {
    const t = mmss(Live.t);
    document.querySelectorAll('[data-r4-clock]').forEach((n) => { if (n.textContent !== t) n.textContent = t; });
  }
  function route(path, parts, q) {
    /* No route: open Run in place, so the first Tab still reaches the skip link. */
    if (!parts.length) { try { history.replaceState(null, '', '#/' + RP()); } catch { /* file:// in some browsers */ } parts = [RP()]; path = '/' + RP(); }
    const p0 = parts[0], open = cfg.ui ? cfg.ui.take(q) : null;
    /* The Session menu has no Run or History: their old addresses go to the new pages. */
    if (cfg.menu && (p0 === 'run' || p0 === 'history')) { location.replace('#/' + [p0 === 'run' ? 'setup' : 'sessions'].concat(parts.slice(1)).join('/') + (q.toString() ? '?' + q : '')); return; }
    ctx = {path, parts, q, p0, state: run.state};
    if (onRun(p0) && !syncRun(q)) return;
    ctx.state = run.state; ctx.active = run.state === 'running'; ctx.sub = parts[1] || '';
    run.confirm = false; overlay = false; applySide(); document.body.classList.remove('fit');
    const main = document.getElementById('main'), exp = [S4.href('/' + RP()), esc(proj.title)];
    let html;
    if (p0 === 'settings') { const [t, fn] = pages.settings[parts[1]] || pages.settings.experiments; crumb([t]); html = `<h1>${t}</h1>${t === 'Rigs' ? B.machineIntro() : ''}${fn()}`; }
    else if (p0 === HP() && parts[1]) { const s = K.session(parts[1]); crumb([exp, ['#/' + HP(), HN()], esc(s.name)]); html = phead() + pages.record(s); }
    else if (p0 === 'monitor') { crumb([exp, cfg.menu ? ['#/live', 'Live session'] : ['#/run', 'Run'], 'Live monitor']); html = phead() + pages.monitor(); }
    else if (p0 === RP()) { crumb([exp, cfg.menu ? 'Session setup' : 'Run']); html = phead() + cfg.run(ctx); }
    else if (cfg.menu && p0 === 'live') { crumb([exp, 'Live session']); html = phead() + cfg.live(ctx); }
    else if (cfg.menu && p0 === 'sessions') { crumb([exp, 'Sessions']); html = phead() + pages.history(); }
    else if (cfg.menu && p0 === 'results') { const all = K.sessions.filter((x) => x.hasData), s = all.find((x) => x.id === parts[1]) || (run.state === 'done' ? K.recorded : all[0]); crumb(parts[1] ? [exp, ['#/results', 'Results'], esc(s.name)] : [exp, 'Results']); html = phead() + pages.results(s); }
    else { const id = ['general', 'data'].concat(cfg.menu ? [] : ['history']).includes(p0) ? p0 : 'general'; crumb([exp, NAV.find((n) => n[0] === id)[1]]); html = phead() + pages[id](); }
    chrome(p0, parts);
    main.innerHTML = html;
    document.body.classList.toggle('has-launch', !!main.querySelector('.launch.row, .launch.end'));
    document.title = `${document.getElementById('crumb').lastElementChild.textContent} · ${cfg.name} · alhazen dashboard`;
    live();
    if (open) setTimeout(() => cfg.ui.restore(open), 0);
    document.querySelectorAll('[data-act=livepause]').forEach((b) => { const paused = !Live.playing && !Live.done; b.hidden = Live.done; b.setAttribute('aria-pressed', String(paused)); b.textContent = paused ? 'Resume monitor' : 'Pause monitor'; });
  }
  (K.onRefresh = K.onRefresh || []).push(() => {
    const s = S(), et = (K.rig(s.rig).values.devices || {}).eyetracker;
    document.querySelectorAll('[data-r4-lamps]').forEach((n) => { n.innerHTML = K.lamps(s.rig).map((l) => `<div class="lrow"><span class="lamp ${l.state}" aria-hidden="true"></span><span><b>${esc(l.name)}</b> · ${esc(l.word)}</span><span class="reading">${esc(l.name === 'Eye tracker' && et ? `${et.backend === 'viewpixx' ? 'TRACKPixx3 (viewpixx)' : et.backend} · ${et.calibration_type}${et.backend === 'viewpixx' ? ` · species ${s.species || 'not set'}` : ''}` : l.reading)}</span></div>`).join(''); });
    document.querySelectorAll('[data-seed]').forEach((n) => { n.placeholder = ['run', 'test', 'simulate'].includes(s.mode) ? 'new each run…' : '0'; });
    const ps = proj.parameter_sets.find((p) => p.label === s.paramSet) || proj.parameter_sets[0];
    document.querySelectorAll('[data-r4=taskline]').forEach((n) => { n.innerHTML = `Runs the task <span class="mono">${esc(ps.task)}</span> with <span class="mono">${esc(ps.params)}</span>.`; });
    const who = K.subjects.find((x) => x.code === s.subject);
    document.querySelectorAll('[data-r4=facts]').forEach((n) => { n.hidden = !!s.usubject; n.textContent = who && who.age ? `sub-${who.code}’s record: ${who.age} years, ${who.sex}.` : `sub-${s.subject}’s record has no age or sex.`; });
    renderLaunch();
  });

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
    'r4-start': () => { if (S4.blocker()) return; run.state = 'ready'; replaceHash(S4.runHref({state: 'running', at: null, paused: null, settings: null, out: null, empty: null, wide: cfg.wide ? cfg.wide() : null}, cfg.startSub)); },
    'r4-simfirst': () => { if (S4.blocker('simulate')) return; run.state = 'ready'; K.toast('Simulate first: the same choices with a simulated subject'); replaceHash(S4.runHref({state: 'running', at: null, paused: null, settings: null, out: null, empty: null, wide: cfg.wide ? cfg.wide() : null}, cfg.startSub)); },
    'r4-stop': () => { run.confirm = true; renderLaunch(); const b = document.querySelector('[data-act="r4-stop-no"]'); if (b) b.focus(); },
    'r4-stop-no': () => { run.confirm = false; renderLaunch(); const b = document.querySelector('[data-act="r4-stop"]'); if (b) b.focus(); },
    'r4-stop-yes': () => { Live.stop(); run.confirm = false; replaceHash(S4.runHref({state: 'stopped', at: Live.t.toFixed(1), paused: null, out: null, settings: null})); },
    'r4-otab': (el) => { const box = el.parentNode; box.querySelectorAll('[role=tab]').forEach((t) => t.setAttribute('aria-selected', String(t === el))); box.parentNode.querySelectorAll(':scope > [role=tabpanel]').forEach((p) => { p.hidden = p.id !== 'op-' + el.dataset.arg; }); quiet(S4.runHref({out: el.dataset.arg})); },
    'r4-dtab': (el) => { const d = el.closest('.dbody'); d.querySelectorAll('[role=tab]').forEach((t) => t.setAttribute('aria-selected', String(t === el))); d.querySelectorAll('[data-dpanel]').forEach((p) => { p.hidden = p.dataset.dpanel !== el.dataset.arg; }); },
    'r4-monitor': () => { window.open(location.pathname + location.search + monitorHref(), '_blank', 'noopener'); },
    'r4-use': () => { K.close(); K.toast('Kept for this run'); },
  });
  document.addEventListener('change', (e) => { if (e.target.dataset && e.target.dataset.bind === 'mode' && ctx.p0 === RP()) quiet(S4.runHref({mode: e.target.value})); if (e.target.matches && e.target.matches('[data-r4-goto]')) location.hash = e.target.value; });

  /* The skip link moves focus; its #main is not a route. */
  document.addEventListener('click', (e) => { const a = e.target.closest('a.skip'); if (!a) return; e.preventDefault(); const m = document.getElementById('main'); m.setAttribute('tabindex', '-1'); m.focus(); m.scrollIntoView(); });
  Object.assign(S4, {pages, panel, rec, runTag});
  S4.mount = (c) => {
    cfg = c; shell(); applySide();
    setInterval(tick, 250);
    K.router(route);
  };
})();
