/* Shared kit for the dashboard concept prototypes: the data model built from
 * fixtures.js (window.FX, captured from the real dashboard), state, theme,
 * hash router, dialogs and small components. No framework, no network. */
(function () {
  'use strict';
  const fx = window.FX;
  const K = (window.K = {});
  const esc = (K.esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c])));
  const store = {
    get(k, d) { try { const v = sessionStorage.getItem('adc.' + k); return v == null ? d : JSON.parse(v); } catch { return d; } },
    set(k, v) { try { sessionStorage.setItem('adc.' + k, JSON.stringify(v)); } catch { /* file:// in some browsers */ } },
  };
  K.store = store;

  /* ---- Data model: built from FX, and built again (in place) by K.build()
   * whenever Boot.load() has read part of it anew ---- */
  const Boot = window.Boot;
  const NOPROJ = {id: '', name: '', title: 'No experiment', slug: '', path: '', measurements: [], parameter_sets: [], default_parameter_set: null, scripts: [], tasks: [], ladders: [], rigs: [], capabilities: [], calibration_targets: {images: [], defaults: {}}, meta: {}, available: false};
  /* The open experiment: one object for as long as the page lives, filled again (in place) when another
   * experiment is opened (K.reopen), because the page's modules keep a reference to it. */
  const proj = (K.proj = {});
  const fillProj = () => { for (const k of Object.keys(proj)) delete proj[k]; Object.assign(proj, fx.experiments.projects.find((p) => p.id === Boot.project) || NOPROJ); };
  fillProj();
  /* Every registered experiment, as last read. */
  Object.defineProperty(K, 'projects', {get: () => fx.experiments.projects || [], enumerable: true});
  /* This machine's name as last read: Name this machine changes it while the page is open. */
  Object.defineProperty(K, 'machine', {get: () => (fx.rig_configs.machine && fx.rig_configs.machine.label) || fx.system.machine || 'this computer', enumerable: true});
  /* The experiment's short name: the breadcrumb chip and the launch summary. */
  K.short = proj.title;
  /* What other modules put back to its start when another experiment is opened (K.reopen). */
  K.onOpen = [];
  /* Experiments that share a title are told apart by their folder (and its parent when the folders share a name too). */
  const segs = (x) => String(x.path || '').split(/[\\/]/).filter(Boolean);
  K.expFolder = (x) => { const twins = K.projects.filter((y) => y.id !== x.id && y.title === x.title), mine = segs(x), last = mine[mine.length - 1] || x.slug || x.name || '';
    return twins.some((y) => { const s = segs(y); return s[s.length - 1] === last; }) && mine.length > 1 ? mine.slice(-2).join('/') : last; };
  K.expTwin = (x) => K.projects.some((y) => y.id !== x.id && y.title === x.title);
  K.expTip = (x) => `${x.title} · ${x.path || K.expFolder(x)}`;
  /* The title as a label: with the folder as a second line when another experiment has the same title. */
  K.expLabel = (x) => { const ver = x.version ? `<span class="expver mono">v${esc(x.version)}</span>` : '', dir = K.expTwin(x) ? `<span class="expsub mono">${esc(K.expFolder(x))}</span>` : ''; return `${esc(x.title)}${ver || dir ? `<span class="expline">${ver}${dir}</span>` : ''}`; };
  const MODES = [
    {id: 'run', label: 'Run experiment', desc: 'Collect a real session using the selected rig and its data directory.', real: true},
    {id: 'test', label: 'Test session', desc: 'Rehearse with a person, using fewer trials and rehearsal data.'},
    {id: 'simulate', label: 'Simulate', desc: 'Run the complete session with a simulated participant.'},
    {id: 'demo', label: 'Demo', desc: 'View the stimulus on the rig’s display. Screenshots you save appear here.'},
    {id: 'movie', label: 'Record movies', desc: 'Render stimulus clips without opening a display.'},
  ];
  K.modes = [];
  /* The experiment's own scripts (its preview script and any other) are modes too. */
  const fillModes = () => {
    K.modes.length = 0; K.modes.push(...MODES);
    for (const sc of proj.scripts || []) K.modes.push({id: sc.id, label: sc.label || sc.id, desc: sc.description || 'The project’s own script, without a session.', script: true});
    if ((proj.ladders || []).length && proj.trains) K.modes.push({id: 'training', label: 'Training', desc: 'Run one stage of a training ladder; the stage names its task and parameters.'});    if ((proj.measurements || []).length) K.modes.push({id: 'measure', label: 'Measure rig', desc: 'Check the physical display, response keys and eye tracker.'});
  };
  fillModes();
  K.mode = (id) => K.modes.find((m) => m.id === id) || {id, label: id, desc: ''};
  K.details = {}; /* launch id -> GET /api/runs/<id>, read when a record opens */
  K.sessions = []; K.subjects = []; K.experimenters = []; K.rigs = [];
  const fill = (arr, items) => { arr.length = 0; arr.push(...items); return arr; };
  /* The calibration presets of the open experiment: one object, filled again by build(). */
  K.presets = {};
  /* A session's name is who and which session; its mode is shown beside it, once. A simulated
   * session with no subject is the simulated one's (the data folder is sub-sim). */
  K.sessionName = (l, d) => { const who = l.subject || (d && d.subject) || '', ses = l.session || (d && d.session);
    return `${who ? `sub-${String(who).replace(/^sub-/, '')}` : l.mode === 'simulate' ? 'sub-sim' : 'No subject'}${ses ? ` · ses ${ses}` : ''}`; };
  /* A short name for a session folder no launch of this dashboard made, from its whole path: two folders that end alike (same task, same run) are still two sessions. */
  const hash53 = (text) => { let a = 0xdeadbeef, b = 0x41c6ce57; for (let i = 0; i < text.length; i++) { const c = text.charCodeAt(i); a = Math.imul(a ^ c, 2654435761); b = Math.imul(b ^ c, 1597334677); }
    a = Math.imul(a ^ (a >>> 16), 2246822507) ^ Math.imul(b ^ (b >>> 13), 3266489909); b = Math.imul(b ^ (b >>> 16), 2246822507) ^ Math.imul(a ^ (a >>> 13), 3266489909);
    return (4294967296 * (2097151 & b) + (a >>> 0)).toString(36); };
  /* session.json's status (session/identity.py RUN_STATUSES) as the page's: a card still "running" with no launch here is a session elsewhere, or one that died. */
  const FROM_CARD = {complete: 'completed', recovered: 'completed', stopped: 'stopped', cancelled: 'cancelled', failed: 'failed', running: 'running'};
  K.build = () => {
    /* The experiment as last read: pages hold this one object, so what was saved is what they draw next. */
    const fresh = proj.id ? fx.experiments.projects.find((p) => p.id === proj.id) : null; if (fresh) Object.assign(proj, fresh);
    const dataRows = Object.fromEntries((fx.sessions.sessions || []).filter((s) => s.launch).map((s) => [s.launch, s]));
    const row = (l, d) => {
      const det = K.details[l.id] || (l.status === 'failed' && K.need ? K.need(`/api/runs/${l.id}`) : null) || {};
      const a = new Date(l.started), b = l.finished ? new Date(l.finished) : new Date();
      return {
        id: l.id.slice(0, 8), launch: l.id, subject: l.subject || '', initials: l.initials || '', ses: l.session, mode: l.mode,
        modeLabel: K.mode(l.mode).label, status: l.status, started: l.started, finished: l.finished,
        seconds: Math.max(0, Math.round((b - a) / 1000)), trials: d && d.trials != null ? d.trials : 0, noTable: !!d && d.trials == null, upload: d && d.upload && d.upload.status === 'verified' ? d.upload : null, uploadState: d ? d.upload : null, hasData: !!d,
        rig: l.rig_name || l.rig || '', experimenter: l.experimenter ? l.experimenter.name || String(l.experimenter) : (d && d.experimenter && d.experimenter.name) || '', seed: l.seed, paramSet: l.parameter_set,
        failure: det.failure || l.failure || (l.status === 'failed' ? {kind: 'failed', heading: 'The session failed', reason: ''} : null), log: det.log || '', command: det.command || l.command || [], dataId: d ? d.id : null,
        site: (d && d.site) || l.site || null, root: d ? d.root : null, page: d ? d.page : null, rootKind: d ? d.root_kind : null, rootPath: d ? d.root_path : null, age: l.identity?.subject?.age, sex: l.identity?.subject?.sex,
        name: K.sessionName(l, d), data: d || null, raw: l,
      };
    };
    const rows = (fx.sessions.launches || []).map((l) => row(l, dataRows[l.id] || null));
    /* Sessions on disk that no launch here started (run from a terminal, or copied in). */
    for (const d of (fx.sessions.sessions || []).filter((x) => !x.launch || !rows.some((r) => r.launch === x.launch))) {
      /* How it ended and when are the card's (session.json): a run stopped or failed elsewhere is not "Completed", and its time is not midnight. A card from before it kept them has the day only. */
      const began = d.started || d.date || '';
      rows.push(Object.assign(row({id: 'data-' + d.id, subject: d.subject, initials: d.initials, session: d.session, mode: d.mode, status: FROM_CARD[d.status] || 'completed', started: began, finished: d.ended || began, rig: d.rig}, d), {id: 'd' + hash53(d.root + '/' + d.id), launch: null}));
    }
    fill(K.sessions, rows.sort((x, y) => (x.started < y.started ? 1 : -1)));
    K.last = K.sessions[0] || null;
    const live = fx.experiments.active && K.sessions.find((x) => x.launch === fx.experiments.active);
    K.recorded = live || K.sessions.find((x) => x.hasData) || null;
    fill(K.subjects, (fx.subjects.subjects || []).slice().sort((a, b) => String(a.code).localeCompare(String(b.code))));
    fill(K.experimenters, fx.subjects.experimenters || []);
    fill(K.rigs, fx.rig_configs.configs || []);
    for (const k of Object.keys(K.presets)) delete K.presets[k];
    Object.assign(K.presets, (fx.session_rig.calibration_presets || {}).presets || {});    if (K.fitSetup) K.fitSetup();
  };
  K.build();
  K.session = (id) => K.sessions.find((s) => s.id === id) || K.sessions.find((s) => s.launch === id) || null;
  /* A session folder's own record (GET /api/data/run), kept once read. */
  K.runQuery = (s) => `project=${encodeURIComponent(proj.id)}&root=${encodeURIComponent(s.root)}&run=${encodeURIComponent(s.dataId)}`;
  K.dataDetail = (s) => (s && s.hasData ? K.need(`/api/data/run?${K.runQuery(s)}`) || null : null);
  /* A file of a session folder, for an <img> or a download link: these two
   * routes take the token in the address, as the page cannot set a header. */
  K.fileUrl = (s, name, download) => `/data/${download ? 'download' : 'file'}?${K.runQuery(s)}&name=${encodeURIComponent(name)}&token=${encodeURIComponent(Boot.token())}`;

  /* ---- Reads on demand: K.need(path) answers at once with what is known
   * (undefined while it is being read) and draws the page again when the
   * answer arrives; K.drop(prefix) forgets answers a change made stale. ---- */
  const known = new Map();
  K.need = (path, body) => {
    /* A read the server takes as a POST (a task's defaults) is kept under its path and what was asked. */
    const call = path; if (body) path = `${path} ${JSON.stringify(body)}`;
    if (known.has(path)) return known.get(path);
    known.set(path, undefined);
    Boot.api(call, body).then((v) => window.Safe.answer(path, v), (e) => ({error: e.message})).then((v) => { if (!known.has(path)) return; known.set(path, v); if (path.startsWith('/api/runs/') && v && v.status === 'failed') K.build(); if (K.rerender) K.rerender(true); if (K.arrived) K.arrived(); });
    return undefined;
  };
  K.drop = (prefix = '') => { for (const k of [...known.keys()]) if (k.startsWith(prefix)) known.delete(k); };
  K.loading = (what = 'Reading…') => `<p class="muted" role="status">${esc(what)}</p>`;
  const NORIG = {id: '', name: '', values: {monitor: {}, devices: {}, real_data: false, data_root: ''}, text: '', saves: []};
  K.rig = (name) => K.rigs.find((r) => r.name === name) || K.rigs.find((r) => r.default) || K.rigs[0] || NORIG;
  /* The event choices in rig settings (devices.sync.event_lines, display.photodiode.events): each session's, not the config's. */
  K.EVENT_PATHS = [['devices', 'sync', 'event_lines'], ['display', 'photodiode', 'events']];
  K.getPath = (o, p) => p.reduce((x, k) => (x == null ? undefined : x[k]), o);
  K.eventChoices = (v) => { const lines = K.getPath(v, K.EVENT_PATHS[0]), diode = K.getPath(v, K.EVENT_PATHS[1]);
    return {lines: lines && typeof lines === 'object' ? Object.keys(lines) : [], diode: Array.isArray(diode) ? diode.slice() : []}; };
  /* What a rig's editor starts from: the saved config, with the session's event choices laid over it when it is the
     session's rig (the one kept for this run first, else the one the session carries from the last). */
  K.rigStart = (r) => { const v = JSON.parse(JSON.stringify(r.values || {}));
    if (!r.id || r.name !== (K.setup || {}).rig) return v;
    const sr = fx.session_rig || {}, own = K.tempRig && K.tempRig.name === r.name ? K.tempRig.values : (sr.config && sr.config.name === r.name ? sr.values : null);
    if (!own) return v;
    for (const p of K.EVENT_PATHS) { const x = K.getPath(own, p), parent = K.getPath(v, p.slice(0, -1)); if (x !== undefined && parent && typeof parent === 'object') parent[p[p.length - 1]] = JSON.parse(JSON.stringify(x)); }
    return v; };

  /* The rig's lamps: each a state, a word and the reading it comes from. */
  /* A validation error as the page shows it (workspace_problem.js). For a rig config each
   * line names the field as its editor does and has a key that opens the editor on it. */
  const rigFields = () => { const m = new Map(); for (const sec of window.O5 && window.O5.rig ? window.O5.rig() : []) for (const d of sec.fields || []) if (d.path) m.set(d.path, `${sec.title} > ${d.label}`); return m; };
  K.rigProblem = (name) => { const r = K.rig(name); return r.problem ? window.Problem.line(r.problem, `Rig config ${r.name}`) : ''; };
  K.rigProblemHtml = (name) => { const r = K.rig(name), known = rigFields(), at = (p) => (known.has(p) ? p : [...known.keys()].find((k) => k.startsWith(p + '.')) || '');
    return window.Problem.html(r.problem, {subject: `Rig config ${r.name}`, label: (p) => known.get(p) || '',
      key: (p) => (r.values && at(p) ? `<button type="button" class="key small" data-act="rig-field" data-rig="${K.esc(r.name)}" data-path="${K.esc(at(p))}" aria-label="Edit ${K.esc(known.get(at(p)))} in the rig config">Edit</button>` : '')}); };
  K.err = (text) => window.Problem.html(text);
  K.errLine = (text) => window.Problem.line(text);
  /* A run's console as lines (GET /api/runs/<id>: log, stop). After a stop asked for here, the interrupt's traceback is
   * folded under Details and the console ends with the one line that says so; every line of the log is still there. */
  K.consoleHtml = (d, last = 0) => {
    const lines = String((d && d.log) || '').replace(/\s+$/, '').split('\n'), stop = (d && d.stop) || {}, items = [];
    const folds = (stop.folds || []).filter((f) => f[0] >= 0 && f[1] >= f[0] && f[1] < lines.length);
    for (let i = 0; i < lines.length; i++) {
      const f = folds.find((x) => x[0] === i);
      if (!f) { items.push(`<div>${esc(lines[i])}</div>`); continue; }
      const n = f[1] - f[0] + 1;
      items.push(`<details class="stopfold"><summary>Details <span class="muted">the interrupt’s traceback, ${n} line${n === 1 ? '' : 's'}</span></summary>${lines.slice(f[0], f[1] + 1).map((l) => `<div>${esc(l)}</div>`).join('')}</details>`);
      i = f[1];
    }
    if (stop.line) items.push(`<div data-stop-line>${esc(stop.line)}</div>`);
    return (last ? items.slice(-last) : items).join(''); };
  /* The saved config's problem; with `forRun`, as the values used for this run only change it. */
  K.displayProblem = (name, forRun = false) => { const r = K.rig(name), d = r.display || {};
    const m = forRun && K.tempRig && K.tempRig.name === r.name ? (K.tempRig.values || {}).monitor || {} : null;
    if (!m) return d.problem || '';
    /* Another screen's size is not known here, so nothing is claimed about it; the run itself still checks. */
    if ((m.screen_index || 0) !== (((r.values || {}).monitor || {}).screen_index || 0)) return '';
    if (d.surface && (m.fullscreen === false || (Number(m.width_px) === d.surface[0] && Number(m.height_px) === d.surface[1]))) return '';
    return d.problem || ''; };
  K.lamps = (name) => {
    const r = K.rig(name), v = r.values || {}, m = v.monitor || {}, dv = v.devices || {};
    /* The device rows are drawn as the device view (K.deviceUnits); the rest stay lines. */
    const DEVICES = ['Display', 'Eye tracker', 'Reward', 'Event lines'];
    const lamp = (n, state, word, reading) => ({name: n, state, word, reading, device: DEVICES.includes(n)});
    const disk = fx.system.disk, free = disk ? ` · ${Math.round(disk.free / 1e9)} of ${Math.round(disk.total / 1e9)} GB free` : '';
    /* A setting the file does not hold reads "not set", never an empty value. */
    const has = (...xs) => xs.every((x) => x != null && x !== '');
    const parts = [has(m.width_px, m.height_px) ? `${m.width_px} × ${m.height_px} px` : 'size in pixels not set', has(m.refresh_rate_hz) ? `${m.refresh_rate_hz} Hz` : 'refresh rate not set', has(m.width_cm, m.distance_cm) ? `${m.width_cm} cm at ${m.distance_cm} cm` : 'width and distance not set'];
    const whole = has(m.width_px, m.height_px, m.refresh_rate_hz, m.width_cm, m.distance_cm), none = !Object.keys(m).length;
    const name5 = (x) => (x == null || x === '' ? 'not set' : x);
    return [
      ...(r.problem ? [lamp('Rig config', 'bad', 'Does not load', K.rigProblem(name))] : []),
      /* Where the system tells the screen's drawing size and it is not the config's: the run's own refusal, before the run. */
      K.displayProblem(name) && whole && !r.problem ? lamp('Display', 'warn', 'Wrong size', K.displayProblem(name))
        : lamp('Display', whole && !r.problem ? 'live' : whole ? 'off' : 'bad', whole ? (r.problem ? 'As written' : 'Ready') : 'Not set', none ? 'Not set' : parts.join(' · ').replace(/^./, (c) => c.toUpperCase())),
      dv.eyetracker ? lamp('Eye tracker', 'live', 'Configured', [dv.eyetracker.backend, dv.eyetracker.calibration_type].filter(Boolean).join(' · ') || 'Not set') : lamp('Eye tracker', 'off', 'None', 'No eye tracker in this rig config; Simulate brings its own'),
      dv.reward ? lamp('Reward', 'live', 'Configured', `${name5(dv.reward.backend)} · ${name5(dv.reward.channel)}`) : lamp('Reward', 'off', 'None', 'No dispenser; deliveries are logged, not pumped'),
      dv.sync ? lamp('Event lines', 'live', 'Configured', `${name5(dv.sync.backend)} · ${has(dv.sync.pulse_ms) ? `${dv.sync.pulse_ms} ms pulses` : 'pulse length not set'}`) : lamp('Event lines', 'off', 'None', 'No event goes out on a line'),
      has(v.data_root) ? lamp('Data folder', v.real_data ? 'live' : 'warn', v.real_data ? 'Real data' : 'Rehearsal only', `${v.data_root}/${free}`) : lamp('Data folder', 'bad', 'Not set', 'Not set'),
    ];
  };

  /* ---- Setup state (defaults from the last session) ---- */
  const presets = () => Object.keys((fx.session_rig.calibration_presets || {}).presets || {});
  /* Who the form may choose: archived records, and experimenters taken off this experiment, are kept but not offered. */
  K.activeSubjects = () => K.subjects.filter((x) => x.status !== 'archived');
  K.assigned = (id) => (fx.subjects.assigned || []).some((x) => (x && x.id ? x.id === id && x.assignment_status !== 'archived' : x === id));
  K.activeExperimenters = () => K.experimenters.filter((x) => x.status !== 'archived' && K.assigned(x.id));
  /* The number the next session gets: one more than the last session that wrote a session folder. A launch that
   * failed or was refused before it wrote one does not use up a number. */
  K.nextSessionNo = () => { const w = K.sessions.find((x) => x.hasData && Number(x.ses)); return String(w ? Number(w.ses) + 1 : 1); };
  const defaults = () => { const subs = K.activeSubjects(), exps = K.activeExperimenters(), L = K.last || {}, sets = proj.parameter_sets || []; return {
    experiment: proj.id, rig: L.rig && K.rigs.some((r) => r.name === L.rig) ? L.rig : K.rig().name, subject: (subs.some((x) => x.code === L.subject) ? L.subject : (subs[0] || {}).code) || '',
    experimenter: (exps.some((x) => x.name === L.experimenter) ? L.experimenter : (exps[0] || {}).name) || '', mode: K.modes.some((m) => m.id === L.mode) ? L.mode : 'simulate',
    paramSet: (sets.some((p) => p.label === L.paramSet) ? L.paramSet : proj.default_parameter_set) || (sets[0] || {}).label || '', trials: '2', seed: '', preset: presets()[0] || '', autoCal: false, rewardCal: false,
    sessionNo: K.nextSessionNo(), headless: true, mouseGaze: false, windowed: false,
    gazeTraces: (fx.session_rig.live_streams || {}).gaze_traces !== false, camera: (fx.session_rig.live_streams || {}).camera !== false,
    extra: '', species: '', usubject: K.last && K.last.subject && !K.subjects.some((x) => x.code === K.last.subject) ? String(K.last.subject) : '', uinitials: '', uage: '', usex: '',
    /* Not in the prototype's form: Record movies' own options, Training's ladder and stage. */
    scale: '0.5', sheet: false, columns: '', clips: '', ladder: ((proj.ladders || [])[0] || {}).label || '', stage: '', rehearse: false, measurements: (proj.measurements || []).slice(0, 2).map((m) => m.key),
  }; };
  K.setupDefaults = defaults;
  K.setup = Object.assign({}, defaults(), store.get('setup.' + proj.id, {}));
  /* A saved choice of someone since archived or taken off the experiment goes back to the default, so the form never holds who it does not show. */
  K.fitSetup = () => { const s = K.setup, d = defaults(); let moved = false;
    if (s.subject && !K.activeSubjects().some((x) => x.code === s.subject)) { s.subject = d.subject; moved = true; }
    if (s.experimenter && !K.activeExperimenters().some((x) => x.name === s.experimenter)) { s.experimenter = d.experimenter; moved = true; }
    if (moved) store.set('setup.' + proj.id, s); };
  K.fitSetup();
  /* Another experiment was opened in place (Boot.switch): everything here that was the old one's is put back to
   * its start and built from the new one's parts, then each module's own (K.onOpen). The choices of Session setup
   * are kept per experiment for the tab, as they are over a reload. */
  K.reopen = () => {
    fillProj(); K.short = proj.title; fillModes();
    for (const k of Object.keys(K.details)) delete K.details[k];
    known.clear();
    K.tempRig = K.tempTarget = K.tempTargetOf = K.tempParams = K.tempParamsOf = null;
    if (K.noteDrafts) for (const k of Object.keys(K.noteDrafts)) delete K.noteDrafts[k];
    /* The model is built before the form's choices are read: the old experiment's are not fitted to the new one. */
    const fit = K.fitSetup; K.fitSetup = null; K.build();
    K.setup = Object.assign({}, defaults(), store.get('setup.' + proj.id, {}));
    K.fitSetup = fit; fit();
    for (const fn of K.onOpen) fn();
  };
  Boot.onOpen.push(K.reopen);
  /* The recording site of the next session (Run page). Never stored and never filled from an earlier session
   * on its own: the last site of the subject is shown beside the fields and applied only by its Use key. */
  const noSite = () => ({x: '', y: '', size: '', area: '', note: ''});
  K.site = noSite();
  /* Which site fields the operator has been in, and whether a start was asked with a site that is not one: a field's
   * error is drawn only then. The Start key and its reason follow every keystroke. */
  K.siteTouched = new Set(); K.siteTried = false;
  /* A site field was left (change, focusout). Its value is already in from typing, so only its error is drawn: a
   * whole refresh here redraws the launch row between the press and the release of a click on Start run, and the
   * click is lost. A value not seen yet (set without typing) is taken in with a whole refresh. */
  K.siteLeft = (el) => { const name = el.dataset.site, fresh = K.site[name] !== el.value;
    K.site[name] = el.value; K.siteTouched.add(name);
    if (fresh || !K.drawSiteErrors) K.refresh(); else K.drawSiteErrors(); };
  K.clearSite = () => { Object.assign(K.site, noSite()); K.siteTouched.clear(); K.siteTried = false; };
  K.onOpen.push(K.clearSite);
  K.siteLine = (v) => (v ? `(${v.rf_center_dva[0]}, ${v.rf_center_dva[1]}) dva, diameter ${v.rf_size_dva} dva${v.area ? `, ${v.area}` : ''}` : '');
  /* The newest session of this subject that recorded a site (K.sessions is newest first). */
  K.lastSite = (subject) => (subject ? K.sessions.find((x) => x.site && String(x.subject).replace(/^sub-/, '') === String(subject)) || null : null);
  K.setSetup = (k, v) => { K.setup[k] = v; store.set('setup.' + proj.id, K.setup); K.refresh(); };
  K.resetSetup = () => { K.setup = Object.assign({}, defaults()); store.set('setup.' + proj.id, K.setup); };
  K.summary = () => {
    const s = K.setup, sub = K.subjects.find((x) => x.code === s.subject);
    return {
      subject: s.subject === '_new' ? (s.usubject ? 'sub-' + s.usubject : 'Unregistered subject') : 'sub-' + s.subject + (sub ? ' · ' + sub.initials : ''),
      experiment: proj.title, short: K.short, mode: K.mode(s.mode).label, rig: s.rig, experimenter: s.experimenter,
      session: 'ses ' + s.sessionNo, line: '',
    };
  };
  /* Bring what the page shows up to date. Each step runs on its own (workspace_safe.js): one that
   * fails is reported and the others, the launch row among them, are still done. */
  const refreshOwn = () => {
    document.querySelectorAll('table.tbl:not(.data)').forEach((t) => {
      const heads = [...t.querySelectorAll('thead th')].map((h) => h.textContent.trim());
      t.querySelectorAll('tbody tr').forEach((r) => [...r.children].forEach((c, i) => { if (i && heads[i] && c.textContent.trim()) c.dataset.l = heads[i]; }));
    });
    const sm = K.summary();
    sm.line = `${sm.subject} · ${sm.short} · ${sm.mode} on ${sm.rig}`;
    document.querySelectorAll('[data-sum]').forEach((n) => { n.textContent = sm[n.dataset.sum] ?? ''; });
    document.querySelectorAll('[data-when]').forEach((n) => { const [k, v] = n.dataset.when.split('='); n.hidden = !v.split('|').includes(String(K.setup[k])); });
    document.querySelectorAll('[data-rig-lamps]').forEach((n) => { n.innerHTML = K.lampList(K.setup.rig); });
    K.drawDevices();
  };
  K.refresh = () => {
    const failed = window.Safe.each('The page', [refreshOwn].concat(K.onRefresh || []));
    const main = document.getElementById('main'), old = main && main.querySelector(':scope > [data-broke="refresh"]');
    if (old) old.remove();
    if (failed && main) { const last = window.Safe.failures[window.Safe.failures.length - 1]; main.insertAdjacentHTML('afterbegin', window.Safe.html('refresh', new Error(last.message))); }
  };

  /* Run state: a "running" session in these prototypes replays the recording. */
  K.runState = () => store.get('run', 'ready');
  K.setRun = (v) => store.set('run', v);

  /* ---- Formatting ---- */
  const MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  /* Times are shown in this machine's own zone, as the launcher's logs are. */
  const at = (iso) => { const d = new Date(iso); return isNaN(d) ? null : d; };
  const two = (n) => String(n).padStart(2, '0');
  K.time = (iso) => { const d = at(iso); return d ? `${two(d.getHours())}:${two(d.getMinutes())}` : ''; };
  K.date = (iso) => { const d = at(iso); return d ? `${d.getDate()} ${MON[d.getMonth()]} ${d.getFullYear()}` : ''; };
  K.dur = (s) => (s >= 60 ? `${Math.floor(s / 60)} min ${s % 60} s` : `${s} s`);
  K.size = (n) => (n >= 1e6 ? (n / 1e6).toFixed(1) + ' MB' : n >= 1e3 ? (n / 1e3).toFixed(1) + ' kB' : n + ' B');

  /* ---- Components ---- */
  K.lamp = (state, word) => `<span class="status"><span class="lamp ${state}" aria-hidden="true"></span>${esc(word)}</span>`;
  /* The rig's devices as the chosen mode would use them, for the device view (device_view.js). Nothing is opened
   * or asked: a real device reads "Configured", a stand-in "Simulated", and the display's size check keeps its words. */
  K.deviceUnits = (rig) => {
    const r = K.rig(rig), v = r.values || {}, s = K.setup || {}, et = (v.devices || {}).eyetracker;
    if (r.problem || !window.DeviceView) return [];
    return window.DeviceView.planned(v, s.mode, {mouse: !!s.mouseGaze && s.mode === 'test', headless: !!s.headless, problem: K.displayProblem(rig) || '',
      eyetracker: et ? `${et.calibration_type || ''}${et.backend === 'viewpixx' ? ` · species ${s.species || 'not set'}` : ''}` : ''});
  };
  K.drawDevices = (root) => (root || document).querySelectorAll('[data-rig-devices]').forEach((n) => { if (!n.dataset.live && window.DeviceView) window.DeviceView.render(n, K.deviceUnits(K.setup.rig), {compact: n.dataset.rigDevices === 'compact', label: 'Devices this rig config names'}); });
  K.lampList = (rig) => K.lamps(rig).filter((l) => !l.device || !window.DeviceView || K.rig(rig).problem).map((l) => `<div class="lampline"><span class="lamp ${l.state}" aria-hidden="true"></span><span><b>${esc(l.name)}</b> · ${esc(l.word)}</span><span class="reading">${esc(l.reading)}</span></div>`).join('');
  K.statusTag = (s) => ['cancelled', 'killed', 'stopped'].includes(s.status) ? '<span class="tag">Stopped</span>' : s.status === 'completed' ? '<span class="tag ok">Completed</span>' : s.status === 'running' ? '<span class="tag run">Running</span>' : s.status === 'stopping' ? '<span class="tag run">Stopping</span>' : '<span class="tag bad">Failed</span>';
  K.uploadTag = (s) => !s.hasData ? '<span class="tag">Nothing recorded</span>' : s.upload ? `<span class="tag ok">Uploaded · ${esc(s.upload.server)}</span>` : '<span class="tag run">Not uploaded</span>';
  K.illus = (t) => `<span class="illus">${esc(t || 'Illustrative')}</span>`;
  K.dial = ({fraction, value, label, size = 104}) => {
    const r = size / 2 - 10, c = size / 2, a0 = Math.PI * 0.75, sweep = Math.PI * 1.5, f = Math.max(0, Math.min(1, fraction));
    const pt = (a) => [c + r * Math.cos(a), c + r * Math.sin(a)];
    const arc = (a, b, cls) => { const [x0, y0] = pt(a), [x1, y1] = pt(b); return `<path class="${cls}" d="M${x0.toFixed(1)} ${y0.toFixed(1)} A${r} ${r} 0 ${b - a > Math.PI ? 1 : 0} 1 ${x1.toFixed(1)} ${y1.toFixed(1)}"/>`; };
    const [dx, dy] = pt(a0 + sweep * f);
    return `<figure class="dial"><svg width="${size}" height="${size}" viewBox="0 0 ${size} ${size}" role="img" aria-label="${esc(label)}: ${esc(value)}">${arc(a0, a0 + sweep, 'dial-track')}${f > 0 ? arc(a0, a0 + sweep * f, 'dial-fill') : ''}<circle class="dial-dot" cx="${dx.toFixed(1)}" cy="${dy.toFixed(1)}" r="4"/><text class="dial-value" x="${c}" y="${c + 6}" text-anchor="middle">${esc(value)}</text></svg><figcaption>${esc(label)}</figcaption></figure>`;
  };
  K.scope = (level, name) => {
    const lv = ['Machine', 'Experiment', 'Session'], names = {Machine: K.machine, Experiment: K.short, Session: name || ''};
    const i = lv.indexOf(level);
    return `<ol class="scope" aria-label="Scope">${lv.slice(0, i + 1).map((l, j) => `<li ${j === i ? 'aria-current="true"' : ''}><span class="lvl">${l}</span>${names[l] ? ` <span>${esc(names[l])}</span>` : ''}</li>`).join('')}</ol>`;
  };
  K.opts = (items, cur) => items.map((o) => { const [v, t] = Array.isArray(o) ? o : [o, o]; return `<option value="${esc(v)}"${String(v) === String(cur) ? ' selected' : ''}>${esc(t)}</option>`; }).join('');

  /* ---- Theme ---- */
  K.theme = () => document.documentElement.dataset.theme || 'light';
  K.setTheme = (t) => {
    document.documentElement.dataset.theme = t;
    try { localStorage.setItem('adc.theme', t); } catch { /* ignore */ }
    document.querySelectorAll('[data-act=theme]').forEach((b) => { b.setAttribute('aria-pressed', String(t === 'dark')); const l = b.querySelector('[data-theme-label]'); if (l) l.textContent = t === 'dark' ? 'Dark' : 'Light'; });
    let m = document.querySelector('meta[name=theme-color]');
    if (m) m.content = t === 'dark' ? '#0c0c0e' : '#e6e4df';
    document.dispatchEvent(new CustomEvent('adc-theme', {detail: t}));
  };
  K.themeKey = (cls = '') => `<button type="button" class="${cls}" data-act="theme" aria-pressed="false">Theme: <span data-theme-label>Light</span></button>`;
  (function () {
    let t = new URLSearchParams(location.search).get('theme');
    if (!t) { try { t = localStorage.getItem('adc.theme'); } catch { /* ignore */ } }
    if (!t) t = matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
    document.documentElement.dataset.theme = t === 'dark' ? 'dark' : 'light';
  })();

  /* ---- Dialogs: K.dialogs[name](arg) -> {title, body, sheet} ---- */
  K.dialogs = {};
  let opener = null;
  K.open = (name, arg) => {
    const spec = K.dialogs[name] && K.dialogs[name](arg);
    if (!spec) return;
    let d = document.getElementById('kdialog');
    if (!d) { d = document.createElement('dialog'); d.id = 'kdialog'; document.body.append(d); d.addEventListener('click', (e) => { if (e.target === d) d.close(); }); d.addEventListener('close', () => { const t = opener && opener.isConnected ? (opener.closest('details.menu:not([open])')?.querySelector('summary') || opener) : null; if (t) t.focus(); }); }
    d.className = spec.sheet ? 'sheet' : '';
    d.setAttribute('aria-labelledby', 'kdialog-title');
    d.innerHTML = `<div class="dhead"><h2 id="kdialog-title">${esc(spec.title)}</h2>${spec.scope ? `<span class="tag">${esc(spec.scope)}</span>` : ''}<button type="button" data-act="close">Close</button></div><div class="dbody">${spec.body}</div>`;
    if (!d.open) { opener = document.activeElement; d.showModal(); }
    K.refresh(); if (K.afterRender) K.afterRender(d);
  };
  K.close = () => { const d = document.getElementById('kdialog'); if (d && d.open) d.close(); };

  /* ---- Actions and bindings (event delegation) ---- */
  K.acts = {
    theme: () => K.setTheme(K.theme() === 'dark' ? 'light' : 'dark'),
    close: () => K.close(),
    open: (el) => K.open(el.dataset.name, el.dataset.arg),
    toast: (el) => K.toast(el.dataset.msg),
    'copy-from': async (el) => { const n = document.getElementById(el.dataset.from); if (!n) return; await navigator.clipboard.writeText(n.textContent); K.toast('Copied'); },
    'rig-field': (el) => { K.open('r4-rig', el.dataset.rig); const box = (document.querySelector('dialog[open]') || document).querySelector(`[data-fld="${CSS.escape(el.dataset.path)}"]`); if (!box) return; for (let d = box.closest('details:not([open])'); d; d = d.parentElement.closest('details:not([open])')) d.open = true; const c = [...box.querySelectorAll('input:not([type=hidden]), select, textarea, button')].find((x) => !x.closest('.chg5') && x.offsetWidth); /* after the dialog has taken focus for itself */ setTimeout(() => { box.scrollIntoView({block: 'center'}); if (c) c.focus(); }, 60); },
    toggle: (el) => { const t = document.getElementById(el.dataset.target); if (t) { t.hidden = !t.hidden; el.setAttribute('aria-expanded', String(!t.hidden)); } },
  };
  /* The page's policy forbids style attributes in markup, so the few computed styles
   * (a preset's dot, a colour swatch) are written as data-css and applied here. */
  const css = (n) => { if (n.nodeType !== 1) return; if (n.dataset.css != null) n.style.cssText = n.dataset.css; n.querySelectorAll('[data-css]').forEach((x) => { x.style.cssText = x.dataset.css; }); };
  new MutationObserver((ms) => { for (const m of ms) { if (m.type === 'attributes') css(m.target); else m.addedNodes.forEach(css); } }).observe(document.documentElement, {childList: true, subtree: true, attributes: true, attributeFilter: ['data-css']});
  K.toast = (msg) => {
    let t = document.getElementById('ktoast');
    if (!t) { t = document.createElement('div'); t.id = 'ktoast'; t.setAttribute('role', 'status'); t.setAttribute('aria-live', 'polite'); t.style.cssText = 'position:fixed;left:50%;bottom:20px;transform:translateX(-50%);z-index:200;max-width:calc(100vw - 24px);padding:10px 16px;border-radius:12px;background:var(--display);color:var(--display-ink);box-shadow:var(--sh-pop);font-size:14.5px'; (document.querySelector('dialog[open]') || document.body).append(t); }
    else (document.querySelector('dialog[open]') || document.body).append(t);
    t.textContent = msg; t.hidden = false;
    clearTimeout(K._tt); K._tt = setTimeout(() => { t.hidden = true; }, 3200);
  };
  const act = (el, e) => { if (el && K.acts[el.dataset.act]) { if (el.tagName === 'A') e.preventDefault(); K.acts[el.dataset.act](el, e); } };
  /* A press whose control a redraw replaced between the button going down and coming up gets no click from the
   * browser: a field typed in redraws the page as it loses focus, which is the moment Start is pressed. The press
   * then acts on the same control as it is drawn now, and only on that one. */
  let pressed = null;
  const same = (a, b) => a.tagName === b.tagName && JSON.stringify(Object.entries(a.dataset).sort()) === JSON.stringify(Object.entries(b.dataset).sort());
  document.addEventListener('mousedown', (e) => { pressed = e.button ? null : e.target.closest('[data-act]'); }, true);
  document.addEventListener('mouseup', (e) => {
    const was = pressed, el = e.target.closest('[data-act]'); pressed = null;
    if (was && el && !was.isConnected && !el.disabled && same(was, el)) act(el, e);
  }, true);
  document.addEventListener('click', (e) => {
    act(e.target.closest('[data-act]'), e);
    document.querySelectorAll('details.menu[open]').forEach((m) => { if (!m.contains(e.target) || e.target.closest('.pop a, .pop button')) m.open = false; });
  });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') document.querySelectorAll('details.menu[open]').forEach((m) => { m.open = false; m.querySelector('summary').focus(); }); });
  document.addEventListener('change', (e) => {
    const el = e.target;
    if (el.dataset.bind) K.setSetup(el.dataset.bind, el.type === 'checkbox' ? el.checked : el.value);
    if (el.dataset.site) K.siteLeft(el);
    if (el.closest('[data-filters]')) K.applyFilters(el.closest('[data-filters]'));
  });
  document.addEventListener('input', (e) => { const el = e.target;
    if (el.dataset && el.dataset.site) { K.site[el.dataset.site] = el.value; K.refresh(); }
    if (el.closest('[data-filters]')) K.applyFilters(el.closest('[data-filters]')); });
  document.addEventListener('focusout', (e) => { const el = e.target; if (el && el.dataset && el.dataset.site) K.siteLeft(el); });
  document.addEventListener('submit', (e) => { e.preventDefault(); });

  /* Filterable lists: controls in [data-filters="listId"], rows carry data-* */
  K.applyFilters = (box) => {
    const list = document.getElementById(box.dataset.filters); if (!list) return;
    const f = {}; box.querySelectorAll('[data-f]').forEach((c) => { f[c.dataset.f] = c.type === 'checkbox' ? c.checked : c.value; });
    const rows = [...list.querySelectorAll('[data-row]')]; let shown = 0;
    for (const r of rows) {
      const d = r.dataset;
      const ok = (!f.mode || d.mode === f.mode) && (!f.subject || d.subject === f.subject) && (!f.failed || d.status === 'failed') && (!f.notup || d.upload === 'no')
        && (!f.root || d.root === f.root) && (!f.version || d.version === f.version) && (!f.task || d.task === f.task) && (!f.kind || d.kind === f.kind) && (!f.archived ? d.archived !== 'yes' : true) && (!f.q || r.textContent.toLowerCase().includes(String(f.q).toLowerCase()));
      r.hidden = !ok; if (ok) shown++;
    }
    if (f.sort) { const [key, dir] = f.sort.split(':'); const parent = rows[0] && rows[0].parentNode; rows.sort((a, b) => (key === 'trials' ? a.dataset.trials - b.dataset.trials : a.dataset[key].localeCompare(b.dataset[key])) * (dir === 'desc' ? -1 : 1)).forEach((r) => parent.append(r)); }
    const n = box.querySelector('[data-count]'); if (n) n.textContent = `${shown} of ${rows.length}`;
    list.querySelectorAll('[data-group]').forEach((g) => { g.hidden = !g.querySelector('[data-row]:not([hidden])'); });
    const empty = document.getElementById(box.dataset.filters + '-empty'); if (empty) empty.hidden = shown > 0;
  };

  /* ---- Hash router: K.router((path, parts, query) => void) ---- */
  K.router = (fn) => {
    const go = () => {
      const raw = (location.hash || '#/').slice(1) || '/'; const [path, qs] = raw.split('?');
      const parts = path.split('/').filter(Boolean); K.close(true);
      fn('/' + parts.join('/'), parts, new URLSearchParams(qs || ''));
      K.setTheme(K.theme()); K.refresh(); if (K.afterRender) K.afterRender(document);
      document.querySelectorAll('[data-filters]').forEach(K.applyFilters);
      if (K._nav) { const m = document.querySelector('main'); if (m) { m.setAttribute('tabindex', '-1'); m.focus({preventScroll: true}); window.scrollTo(0, 0); } }
      K._nav = true;
    };
    window.addEventListener('hashchange', go); go();
  };
  K.cur = (href, path, exact) => ((exact ? path === href.slice(1) : path === href.slice(1) || path.startsWith(href.slice(1) + '/')) ? ' aria-current="page"' : '');
})();
