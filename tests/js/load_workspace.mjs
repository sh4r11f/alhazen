/* The workspace dashboard, run in Node as the browser runs it.
 *
 * workspace_boot.js is started on a small page (soft_dom.mjs) with a fetch
 * that answers from a test's own table, so the real boot reads every FX
 * source, loads every script in its order and draws the route. A test then
 * moves between routes, opens dialogs, and reads what was drawn and what was
 * caught (window.Safe.failures) or thrown.
 *
 *   const page = await loadWorkspace({answer: (path, body) => value, hash: '#/setup'});
 *   (hash: null opens the launcher's own address, #token=…, which names no page)
 *   await page.go('#/results');  await page.open('rig-settings');
 *   page.main()  page.launch()  page.dialog()  page.problems()
 */
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import { Document } from './soft_dom.mjs';

const ASSETS = new URL('../../src/alhazen/cli/assets/', import.meta.url);
const sources = new Map();
/* device_view.js is the live monitor's own, which the server serves to this page from the monitor's assets. */
const MONITOR_ASSETS = new URL('../../src/alhazen/live_monitor/assets/', import.meta.url);
const read = (name) => { if (!sources.has(name)) sources.set(name, readFileSync(new URL(name, name === 'device_view.js' ? MONITOR_ASSETS : ASSETS), 'utf8')); return sources.get(name); };

/* Each FX source and the address the page reads it from. */
export const SOURCE_PATHS = {
  experiments: '/api/state', system: '/api/system', ai: '/api/ai', account: '/api/account', library: '/api/library', servers: '/api/upload/servers',
  rig_configs: '/api/machine-rigs', rig_templates: '/api/machine-rigs/templates', rig_schema: '/api/machine-rig/schema', subjects: '/api/manage/people',
  sessions: '/api/manage/history', data_roots: '/api/data/roots', session_rig: '/api/session-rig', task_schema: '/api/schema', training: '/api/training',
};
const BY_PATH = Object.fromEntries(Object.entries(SOURCE_PATHS).map(([k, p]) => [p, k]));
export const fixture = (version) => JSON.parse(readFileSync(new URL(`fixtures/workspace_fx/${version}.json`, import.meta.url), 'utf8'));
/* Answers from a table of FX sources; any other address gets `other(path)` (by default: nothing there). */
export const answersFrom = (fx, other = () => { throw Object.assign(new Error('Not found'), {status: 404}); }) => (path, body) => {
  const key = BY_PATH[path.split('?')[0]];
  /* The library and the servers are asked again by the page itself while a transfer, a read or a sync is under way: a copy, as an
   * answer read over HTTP is (the page empties its own object before it fills it again). */
  return key && body === undefined ? (key === 'library' || key === 'servers' ? JSON.parse(JSON.stringify(fx[key])) : fx[key]) : other(path, body);
};

/* What a page's own promise chain throws belongs to the page that was loaded last. */
let current = null;
process.on('unhandledRejection', (e) => { if (current) current.push(e); else throw e; });

class Storage { constructor() { this.m = new Map(); } getItem(k) { return this.m.has(k) ? this.m.get(k) : null; } setItem(k, v) { this.m.set(k, String(v)); } removeItem(k) { this.m.delete(k); } clear() { this.m.clear(); } key(i) { return [...this.m.keys()][i] ?? null; } get length() { return this.m.size; } }

export async function loadWorkspace({answer, hash = '#/setup', project = '', host = null} = {}) {
  /* The page's own body (workspace.html), without its script tag: the frame the page opens in. */
  const document = new Document(/<body[^>]*>([\s\S]*?)<script /.exec(read('workspace.html'))[1].replace(/<!--[\s\S]*?-->/g, ''));
  const thrown = [], consoleErrors = [], refused = [], asked = [], listeners = {}, timers = new Map(); let timerId = 0, pending = 0, reloads = 0;
  const location = {pathname: '/', search: '', origin: 'http://127.0.0.1', host: '127.0.0.1', protocol: 'http:',
    _hash: hash === null ? '#token=test-token' : hash,
    get hash() { return this._hash; }, set hash(v) { const old = this.href; this._hash = v ? (v[0] === '#' ? v : '#' + v) : ''; fire('hashchange', {oldURL: old, newURL: this.href}); },
    get href() { return `${this.origin}${this.pathname}${this.search}${this._hash}`; },
    replace(u) { this.hash = u.slice(u.indexOf('#')); }, reload() { reloads++; }, assign(u) { this.hash = u.slice(u.indexOf('#')); }, toString() { return this.href; }};
  const setUrl = (u) => { if (u == null) return; const s = String(u), i = s.indexOf('#'); location._hash = i < 0 ? '' : s.slice(i); const q = s.indexOf('?'); if (q >= 0 && (i < 0 || q < i)) location.search = s.slice(q, i < 0 ? undefined : i); };
  const history = {state: null, length: 1, pushState: (s, t, u) => setUrl(u), replaceState: (s, t, u) => setUrl(u), back() {}, forward() {}, go() {}};
  function fire(type, ev = {}) { const e = Object.assign({type, preventDefault() {}, stopPropagation() {}, stopImmediatePropagation() { e.stopped = true; }}, ev); for (const f of [...(listeners[type] || [])]) { if (e.stopped) break; guard(() => f(e)); } }
  function guard(fn) { try { return fn(); } catch (e) { thrown.push(e); return undefined; } }
  const track = (p) => { pending++; const done = () => { pending--; }; p.then(done, done); return p; };
  const fetch = (path, init = {}) => track(Promise.resolve().then(() => {
    const body = init.body === undefined ? undefined : JSON.parse(init.body);
    asked.push(path);
    try { const data = answer(path, body); return {ok: true, status: 200, json: async () => data, text: async () => JSON.stringify(data), blob: async () => ({})}; }
    catch (e) { refused.push(path); return {ok: false, status: e.status || 400, json: async () => ({error: e.message}), text: async () => e.message}; }
  }));
  const window = {
    document, location, history, fetch, localStorage: new Storage(), sessionStorage: new Storage(), navigator: {clipboard: {writeText: async () => {}}, userAgent: 'node', platform: 'node'},
    innerWidth: 1440, innerHeight: 900, devicePixelRatio: 1, scrollX: 0, scrollY: 0,
    console: {log() {}, info() {}, debug() {}, warn() {}, error: (...a) => { consoleErrors.push(a.map((x) => (x && x.stack) || String(x)).join(' ')); }},
    setTimeout: (fn, ms = 0) => { const id = ++timerId; timers.set(id, {fn, ms}); return id; }, clearTimeout: (id) => { timers.delete(id); },
    performance: {now: () => Date.now()}, setInterval: () => ++timerId, clearInterval() {}, requestAnimationFrame: (fn) => { const id = ++timerId; timers.set(id, {fn, ms: 0}); return id; }, cancelAnimationFrame: (id) => { timers.delete(id); },
    queueMicrotask, structuredClone, URL, URLSearchParams, Blob, TextEncoder, TextDecoder, btoa, atob, AbortController, Promise, JSON, Math, Date, Intl,
    matchMedia: (q) => ({matches: false, media: q, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {}}),
    MutationObserver: class { observe() {} disconnect() {} takeRecords() { return []; } }, ResizeObserver: class { observe() {} unobserve() {} disconnect() {} }, IntersectionObserver: class { observe() {} unobserve() {} disconnect() {} },
    CSS: {escape: (s) => String(s).replace(/["\\\]\[]/g, '\\$&'), supports: () => false},
    getComputedStyle: () => new Proxy({}, {get: (t, k) => (k === 'getPropertyValue' ? () => '' : '')}),
    addEventListener: (t, f) => { (listeners[t] = listeners[t] || []).push(f); }, removeEventListener: (t, f) => { listeners[t] = (listeners[t] || []).filter((x) => x !== f); }, dispatchEvent: (e) => { fire(e.type, e); return true; },
    scrollTo() {}, open: () => null, confirm: () => true, alert() {}, getSelection: () => ({removeAllRanges() {}, addRange() {}}),
    Event: class { constructor(type, init) { Object.assign(this, {type}, init); } }, HashChangeEvent: class { constructor(type, init) { Object.assign(this, {type, oldURL: '', newURL: ''}, init); } }, CustomEvent: class { constructor(type, init) { Object.assign(this, {type}, init); } },
    EventSource: class { close() {} addEventListener() {} }, FileReader: class { readAsText() {} }, Image: class {}, HTMLElement: class {}, Node: {ELEMENT_NODE: 1, TEXT_NODE: 3},
  };
  if (host) window.ALHAZEN_HOST = host(read);
  window.window = window; window.self = window; window.globalThis = window; window.top = window;
  if (project) window.localStorage.setItem('alhazen-workspace-project', project);
  /* An address of the page's own is opened in a tab that already holds the token; `hash: null` opens the launcher's address (#token=…). */
  if (hash !== null) window.sessionStorage.setItem('alhazen-workspace-token', 'test-token');
  current = thrown;
  const context = vm.createContext(window);
  const run = (name) => vm.runInContext(read(name), context, {filename: name});
  document.onScript = (el) => { if (!el.src) { guard(() => vm.runInContext(el.textContent, context)); return; } const name = el.src.split('/').pop(); const ok = guard(() => { run(name); return true; }); queueMicrotask(() => { if (ok && el.onload) el.onload(); else if (!ok && el.onerror) el.onerror(); }); };

  /* Let what was started finish: answers, then the timers they set (a search box's delay, the dialog's own setTimeout). */
  async function settle(rounds = 40) {
    for (let i = 0; i < rounds; i++) {
      await new Promise((r) => setImmediate(r));
      if (pending) continue;
      if (!timers.size) { await new Promise((r) => setImmediate(r)); if (!pending && !timers.size) return; continue; }
      const due = [...timers]; timers.clear();
      for (const [, t] of due) guard(t.fn);
    }
  }
  guard(() => run('workspace_boot.js'));
  await settle();
  const page = {
    window, document, thrown, consoleErrors, settle,
    /* The addresses that were answered with an error: a browser logs each as a console error. */
    refused,
    /* Every address the page asked for, in order, and how often it loaded itself again. */
    asked, get reloads() { return reloads; }, get hash() { return location.hash; }, get Boot() { return window.Boot; },
    get K() { return window.K; }, get S4() { return window.S4; }, get Live() { return window.Live; }, get B() { return window.B; }, get U() { return window.U5; }, get Safe() { return window.Safe; },
    async go(h) { location.hash = h; await settle(); return page; },
    async open(name, arg = '', view = '') { guard(() => window.U5.open(name, arg, view)); await settle(); return page; },
    close() { guard(() => window.U5.close()); },
    /* The page's own action for a key, as a click on it would do. */
    async act(el, more = {}) { guard(() => window.K.acts[el.dataset.act](el, Object.assign({target: el, preventDefault() {}}, more))); await settle(); return page; },
    main: () => { const m = document.getElementById('main'); return m ? m.innerHTML : ''; },
    launch: () => { const n = document.querySelector('[data-launch="row"]'); return n ? n.innerHTML : ''; },
    dialog: () => { const d = document.getElementById('u5dialog'); return d && d.open ? d.innerHTML : ''; },
    boot: () => { const b = document.getElementById('boot'); return b ? b.textContent : ''; },
    /* Everything that went wrong, in words: nothing here means the page drew cleanly. */
    problems() {
      const out = thrown.map((e) => `thrown: ${(e && e.stack) || e}`).concat(consoleErrors.map((e) => `console.error: ${e}`));
      for (const f of (window.Safe && window.Safe.failures) || []) out.push(`caught: ${f.what}: ${f.message}`);
      for (const n of document.querySelectorAll('[data-broke]')) out.push(`shown: ${n.textContent.slice(0, 200)}`);
      return [...new Set(out)];
    },
    clear() { thrown.length = 0; consoleErrors.length = 0; if (window.Safe) window.Safe.failures.length = 0; },
  };
  return page;
}
