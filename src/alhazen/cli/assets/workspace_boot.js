/* Alhazen dashboard: the data layer. It takes the place of the prototype's
 * fixtures.js: window.FX holds the same shapes, read from the launcher's own
 * API (alhazen.cli.dashboard), and the page's scripts load once it is filled.
 *
 *   Boot.api(path[, body])   one request: GET, or POST with a JSON body
 *   Boot.load(...keys)       read those parts of FX again, in place
 *   Boot.project             the open experiment's id
 *   Boot.open(id)            open another experiment (reloads the page)
 *
 * FX's objects are refreshed in place (same object, new contents), because
 * the page's modules keep references to them. */
(function () {
  'use strict';
  const TOKEN_KEY = 'alhazen-workspace-token', PROJECT_KEY = 'alhazen-workspace-project';
  const Boot = (window.Boot = {project: '', problems: {}});
  const FX = (window.FX = {});

  /* The API token. The opening URL carries it in the fragment (#token=…),
   * which never reaches a server log; it is kept for the tab (sessionStorage)
   * and the fragment is handed to the page's router. */
  const frag = new URLSearchParams(location.hash.slice(1));
  let token = frag.get('token') || '';
  if (token) {
    sessionStorage.setItem(TOKEN_KEY, token);
    try { history.replaceState(null, '', location.pathname + location.search + '#/setup'); } catch { location.hash = '#/setup'; }
  } else token = sessionStorage.getItem(TOKEN_KEY) || '';
  /* The old page's address for the Rigs screen (/?view=rigs) opens Settings, Rigs. */
  if (new URLSearchParams(location.search).get('view') === 'rigs') { try { history.replaceState(null, '', location.pathname + '#/settings/rigs'); } catch { location.hash = '#/settings/rigs'; } }
  Boot.token = () => token;
  /* A restarted launcher reopens the same tab with a new token. */
  window.addEventListener('hashchange', () => {
    const fresh = new URLSearchParams(location.hash.slice(1)).get('token');
    if (!fresh) return;
    sessionStorage.setItem(TOKEN_KEY, fresh);
    location.hash = '#/setup';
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
  const pq = () => `project=${enc(Boot.project)}`;
  /* Each part of FX: where it is read, and what stands in when it cannot be. */
  const SOURCES = {
    experiments: [() => '/api/state'],
    system: [() => `/api/system${Boot.project ? '?' + pq() : ''}`],
    ai: [() => '/api/ai'],
    account: [() => '/api/account'],
    library: [() => '/api/library'],
    servers: [() => '/api/upload/servers'],
    rig_configs: [() => '/api/machine-rigs'],
    rig_templates: [() => '/api/machine-rigs/templates'],
    rig_schema: [() => '/api/machine-rig/schema'],
    subjects: [() => `/api/manage/people?${pq()}`, true],
    sessions: [() => `/api/manage/history?${pq()}`, true],
    data_roots: [() => `/api/data/roots?${pq()}`, true],
    session_rig: [() => `/api/session-rig?${pq()}`, true],
    task_schema: [() => `/api/schema?${pq()}`, true],
    training: [() => `/api/training?${pq()}`, true],
  };
  Boot.sources = SOURCES;
  async function one(key) {
    /* What stands in when a part cannot be read, and what a null inside an answer becomes: workspace_safe.js. */
    const [path, needsProject] = SOURCES[key], Safe = window.Safe;
    if (needsProject && !Boot.project) { put(key, Safe.empty(key)); return; }
    try { put(key, Safe.source(key, await Boot.api(path()))); delete Boot.problems[key]; }
    catch (e) { Boot.problems[key] = e.message; put(key, Object.assign(Safe.empty(key), {error: e.message})); }
  }
  Boot.load = (...keys) => { keys = keys.flat(); return Promise.all((keys.length ? keys : Object.keys(SOURCES)).map(one)); };
  Boot.open = (id) => { localStorage.setItem(PROJECT_KEY, id); location.hash = '#/setup'; location.reload(); };

  /* measure and rig_measure are the rig's measurement section, shown in the Measure rig dialog. */
  const SCRIPTS = ['problem', 'gate', 'forms', 'measure', 'rig_measure', 'upload', 'juice', 'compare', 'training', 'kit', 'feed', 'blocks', 'shell', 'actions', 'ui', 'options', 'dialogs', 'page'];
  /* device_view is the live monitor's own device status view, served from its assets: one drawing for both pages. */
  const script = (name) => new Promise((done, fail) => {
    const s = document.createElement('script'), file = name === 'device_view' ? 'device_view.js' : `workspace_${name}.js`;
    s.src = file; s.onload = done; s.onerror = () => fail(new Error(`${file} did not load`));
    document.body.append(s);
  });
  async function start() {
    const note = document.getElementById('boot');
    try {
      await script('safe');
      await one('experiments');
      if (Boot.problems.experiments) throw new Error(Boot.problems.experiments);
      const open = FX.experiments.projects.filter((p) => !p.archived), kept = localStorage.getItem(PROJECT_KEY);
      const active = FX.experiments.active && FX.experiments.runs.find((r) => r.id === FX.experiments.active);
      Boot.project = (active && active.project) || (open.find((p) => p.id === kept) || open[0] || FX.experiments.projects[0] || {}).id || '';
      await Boot.load(...Object.keys(SOURCES).filter((k) => k !== 'experiments'));
      await script('device_view');
      for (const name of SCRIPTS) await script(name);
    } catch (e) {
      note.textContent = token
        ? `The workspace could not be read: ${e.message}`
        : 'This tab has no access token. Open the address the launcher printed (it ends in #token=…).';
      note.classList.add('bad');
    }
  }
  start();
})();
