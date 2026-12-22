/* Alhazen dashboard: the data layer. It takes the place of the prototype's
 * fixtures.js: window.FX holds the same shapes, read from the launcher's own
 * API (alhazen.cli.dashboard), and the page's scripts load once it is filled.
 *
 *   Boot.api(path[, body])   one request: GET, or POST with a JSON body
 *   Boot.load(...keys)       read those parts of FX again, in place
 *   Boot.project             the open experiment's id ('' when none is open)
 *   Boot.open(id[, page])    go to another experiment's page ('' is Overview)
 *   Boot.target([hash])      the experiment and the address a hash stands for
 *   Boot.switch(id)          read another experiment's parts and open it, in place
 *
 * Another experiment is opened without loading the page again: only the
 * parts of FX that belong to an experiment are read, they land together once
 * all have arrived, and the answers of an opening that was overtaken by a
 * later one are dropped. While something is read the ring round the brand
 * mark turns (body.is-loading), and while an experiment opens the page's
 * main area is marked busy (body.is-opening, aria-busy).
 *
 * FX's objects are refreshed in place (same object, new contents), because
 * the page's modules keep references to them. */
(function () {
  'use strict';
  const TOKEN_KEY = 'alhazen-workspace-token', PROJECT_KEY = 'alhazen-workspace-project';
  const Boot = (window.Boot = {project: '', problems: {}, opening: null, onOpen: [], pages: {home: 'setup', live: 'live'}});
  const FX = (window.FX = {});
  /* Shown away from its machine (Mana's Open dashboard), this page is a frame with no address of its own, whose
   * requests are passed on through the terminal link (cli/terminal_link.py). The page around it sets
   * window.ALHAZEN_HOST before this script: {part(file) the text of one of this page's files, frame(element, path)
   * fills a frame with a page of the dashboard}. Boot.href and Boot.frame are how the page's modules reach both. */
  const host = window.ALHAZEN_HOST || null;
  Boot.host = host;
  Boot.href = (path) => (host ? path : new URL(path, location.href).href);
  Boot.frame = (element, path) => { if (host) host.frame(element, path); else element.src = path; };
  /* The theme, before anything is drawn: the first frame is not a light page in the dark theme. */
  try {
    let t = new URLSearchParams(location.search).get('theme') || localStorage.getItem('adc.theme');
    if (!t) t = matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
    document.documentElement.dataset.theme = t === 'dark' ? 'dark' : 'light';
  } catch { /* the stylesheet's own default */ }

  /* The API token. The opening URL carries it in the fragment (#token=…),
   * which never reaches a server log; it is kept for the tab (sessionStorage)
   * and the fragment is handed to the page's router. */
  const frag = new URLSearchParams(location.hash.slice(1));
  let token = frag.get('token') || '';
  if (token) {
    sessionStorage.setItem(TOKEN_KEY, token);
    try { history.replaceState(null, '', location.pathname + location.search + '#/'); } catch { location.hash = '#/'; }
  } else token = sessionStorage.getItem(TOKEN_KEY) || '';
  /* The old page's address for the Rigs screen (/?view=rigs) opens Settings, Rigs. */
  if (new URLSearchParams(location.search).get('view') === 'rigs') { try { history.replaceState(null, '', location.pathname + '#/settings/rigs'); } catch { location.hash = '#/settings/rigs'; } }
  Boot.token = () => token;
  /* A restarted launcher reopens the same tab with a new token. */
  window.addEventListener('hashchange', () => {
    const fresh = new URLSearchParams(location.hash.slice(1)).get('token');
    if (!fresh) return;
    sessionStorage.setItem(TOKEN_KEY, fresh);
    location.hash = '#/';
    location.reload();
  });

  /** One request to the launcher's JSON API. The token travels in a header,
   *  never in a URL. A non-2xx answer becomes an Error with the server's own
   *  message and its status. */
  Boot.api = async (path, body) => {
    const headers = {'X-Alhazen-Token': token};
    const init = {method: 'GET', headers};
    if (body !== undefined) { init.method = 'POST'; headers['Content-Type'] = 'application/json'; init.body = JSON.stringify(body); }
    const response = await fetch(path, init);
    let data;
    try { data = await response.json(); } catch { data = {error: `Request failed (${response.status})`}; }
    if (!response.ok) { const failure = new Error(data.error || `Request failed (${response.status})`); failure.status = response.status; throw failure; }
    return data;
  };

  /* Same object, new contents: modules hold on to FX's objects. */
  const put = (key, value) => {
    const old = FX[key];
    if (old && typeof old === 'object' && !Array.isArray(old) && value && typeof value === 'object' && !Array.isArray(value)) {
      for (const k of Object.keys(old)) delete old[k];
      Object.assign(old, value);
    } else FX[key] = value;
  };
  const enc = encodeURIComponent;
  const pq = (id) => `project=${enc(id)}`;
  /* Each part of FX: where it is read (for the experiment `id`), whether it
   * needs an experiment, and whether it is that experiment's own. */
  const SOURCES = {
    experiments: [() => '/api/state'],
    system: [(id) => `/api/system${id ? '?' + pq(id) : ''}`, false, true],
    ai: [() => '/api/ai'],
    account: [() => '/api/account'],
    library: [() => '/api/library'],
    servers: [() => '/api/upload/servers'],
    rig_configs: [() => '/api/machine-rigs'],
    rig_templates: [() => '/api/machine-rigs/templates'],
    rig_schema: [() => '/api/machine-rig/schema'],
    subjects: [(id) => `/api/manage/people?${pq(id)}`, true, true],
    sessions: [(id) => `/api/manage/history?${pq(id)}`, true, true],
    data_roots: [(id) => `/api/data/roots?${pq(id)}`, true, true],
    session_rig: [(id) => `/api/session-rig?${pq(id)}`, true, true],
    task_schema: [(id) => `/api/schema?${pq(id)}`, true, true],
    training: [(id) => `/api/training?${pq(id)}`, true, true],
  };
  Boot.sources = SOURCES;
  /* The parts that are one experiment's own: read again when another is opened. */
  Boot.projectKeys = Object.keys(SOURCES).filter((k) => SOURCES[k][2]);

  /* ---- Reading shows: the ring round the brand mark, and the main area while an experiment opens ---- */
  let reading = 1; /* the page itself is being read */
  const busy = (d) => { reading = Math.max(0, reading + d); document.body.classList.toggle('is-loading', reading > 0); };
  const opening = (on) => {
    document.body.classList.toggle('is-opening', on);
    const m = document.getElementById('main'); if (!m) return;
    if (on) m.setAttribute('aria-busy', 'true'); else m.removeAttribute('aria-busy');
  };
  /* A read that takes longer than this shows the ring; a quick one does not flicker it. */
  const SLOW_MS = 150;

  /* One part, read for the experiment `id`: its value, and why it could not be read. */
  async function read(key, id) {
    /* What stands in when a part cannot be read, and what a null inside an answer becomes: workspace_safe.js. */
    const [path, needsProject] = SOURCES[key], Safe = window.Safe;
    if (needsProject && !id) return {value: Safe.empty(key)};
    try { return {value: Safe.source(key, await Boot.api(path(id)))}; }
    catch (e) { return {value: Object.assign(Safe.empty(key), {error: e.message}), problem: e.message}; }
  }
  const land = (key, got) => { put(key, got.value); if (got.problem) Boot.problems[key] = got.problem; else delete Boot.problems[key]; };
  async function one(key) {
    const id = Boot.project, got = await read(key, id);
    /* Another experiment was opened meanwhile: this answer is the old one's. */
    if (SOURCES[key][2] && id !== Boot.project) return;
    land(key, got);
  }
  Boot.load = (...keys) => {
    keys = keys.flat();
    let shown = false;
    const timer = setTimeout(() => { shown = true; busy(1); }, SLOW_MS);
    const done = () => { clearTimeout(timer); if (shown) busy(-1); };
    const all = Promise.all((keys.length ? keys : Object.keys(SOURCES)).map(one));
    all.then(done, done);
    return all;
  };

  /* ---- Which experiment an address means ----
   * The open experiment is in the address (#/setup?project=<id>), so Back,
   * Forward and a reload come back to the same experiment and page. An
   * address without one (an old link, a link inside the page) means the
   * experiment that is open; when none is, the one a session is running in,
   * else the one opened last here, else the first. No address at all is
   * Overview, or Live session of the experiment a session is running in.
   * The experiment a session is running in is not left for another one. */
  const remembered = () => { try { return localStorage.getItem(PROJECT_KEY) || ''; } catch { return ''; } };
  const remember = (id) => { try { if (id) localStorage.setItem(PROJECT_KEY, id); } catch { /* not kept */ } };
  Boot.running = () => {
    const x = FX.experiments || {}, act = x.active && (x.runs || []).find((r) => r.id === x.active);
    return (act && act.project) || '';
  };
  const OPEN_KEYS = Boot.OPEN_KEYS = ['dlg', 'dlgArg', 'dlgView', 'menu'];
  Boot.target = (hash = location.hash) => {
    const raw = (hash || '#/').slice(1) || '/', i = raw.indexOf('?');
    let path = i < 0 ? raw : raw.slice(0, i), query = i < 0 ? '' : raw.slice(i + 1);
    const p0 = path.split('/').filter(Boolean)[0] || '', named = new URLSearchParams(query).get('project');
    const all = (FX.experiments && FX.experiments.projects) || [], known = (id) => !!id && all.some((p) => p.id === id);
    const act = known(Boot.running()) ? Boot.running() : '', here = known(Boot.project) ? Boot.project : '';
    /* The experiment a session is running in (or being started in) is the open one, whatever the address names. */
    const pinned = act || (here && Boot.hold && Boot.hold() ? here : '');
    query = query.split('&').filter((kv) => kv && kv.split('=')[0] !== 'project').join('&');
    let project;
    /* Overview takes nothing from the query but what is open on it (a dialog, a menu: workspace_ui.js keeps those
     * there). Dropping them made the first redraw after the page loaded close a dialog opened on Overview. */
    const openOnly = () => query.split('&').filter((kv) => OPEN_KEYS.includes(kv.split('=')[0])).join('&');
    if (!p0) { project = act; path = act ? `/${Boot.pages.live}` : '/overview'; query = ''; }
    else if (p0 === 'overview') { project = ''; path = '/overview'; query = openOnly(); }
    else if (named && !known(named)) { project = ''; path = '/overview'; query = ''; }
    else if (named) project = named;
    else if (p0 === 'settings') project = here;
    else { const open = all.filter((p) => !p.archived); project = here || act || (open.find((p) => p.id === remembered()) || open[0] || all[0] || {}).id || ''; }
    const blocked = !!pinned && !!project && project !== pinned;
    if (pinned) project = pinned;
    if (project && path !== '/overview') query += (query ? '&' : '') + pq(project);
    return {project, hash: '#' + path + (query ? '?' + query : ''), blocked, overview: path === '/overview'};
  };
  Boot.open = (id, page) => {
    const hash = id ? `#/${page || Boot.pages.home}?${pq(id)}` : '#/overview';
    if (location.hash !== hash) location.hash = hash;
    else if (window.K && window.K.rerender) window.K.rerender();
  };
  /* Open the experiment `id` in place ('' closes the open one). True when it
   * was opened; false when a later opening overtook this one. */
  let turn = 0;
  Boot.switch = async (id) => {
    const mine = ++turn;
    if (id === Boot.project) { Boot.opening = null; opening(false); return true; }
    Boot.opening = id; busy(1); opening(true);
    try {
      const got = await Promise.all(Boot.projectKeys.map((k) => read(k, id)));
      if (mine !== turn) return false;
      Boot.project = id; remember(id);
      Boot.projectKeys.forEach((k, i) => land(k, got[i]));
      for (const fn of Boot.onOpen) fn();
      return true;
    } finally {
      busy(-1);
      if (mine === turn) { Boot.opening = null; opening(false); }
    }
  };

  /* measure and rig_measure are the rig's measurement section, shown in the Measure rig dialog. */
  const SCRIPTS = ['problem', 'gate', 'forms', 'measure', 'rig_measure', 'upload', 'juice', 'compare', 'training', 'kit', 'feed', 'blocks', 'shell', 'actions', 'ui', 'options', 'dialogs', 'page'];
  /* device_view is the live monitor's own device status view, served from its assets: one drawing for both pages. */
  const script = (name) => new Promise((done, fail) => {
    const s = document.createElement('script'), file = name === 'device_view' ? 'device_view.js' : `workspace_${name}.js`;
    if (host) { s.textContent = `${host.part(file)}\n//# sourceURL=${file}`; document.body.append(s); done(); return; }
    s.src = file; s.onload = done; s.onerror = () => fail(new Error(`${file} did not load`));
    document.body.append(s);
  });
  async function start() {
    const note = document.getElementById('boot');
    try {
      await script('safe');
      await one('experiments');
      if (Boot.problems.experiments) throw new Error(Boot.problems.experiments);
      /* The address names the experiment; none is opened for Overview, and none of its parts is read. */
      const to = Boot.target();
      Boot.project = to.project; remember(to.project);
      if (to.hash !== location.hash) { try { history.replaceState(null, '', location.pathname + location.search + to.hash); } catch { /* the router does it */ } }
      await Promise.all(Object.keys(SOURCES).filter((k) => k !== 'experiments').map(one));
      await script('device_view');
      for (const name of SCRIPTS) await script(name);
    } catch (e) {
      note.textContent = token
        ? `The workspace could not be read: ${e.message}`
        : 'This tab has no access token. Open the address the launcher printed (it ends in #token=…).';
      note.classList.remove('sr'); note.classList.add('bad');
    }
    busy(-1);
  }
  start();
})();
