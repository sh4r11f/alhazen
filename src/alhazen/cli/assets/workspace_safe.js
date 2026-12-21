/* workspace_safe.js: the page draws whatever the launcher answers.
 *
 * Two things keep one missing answer from taking the page with it.
 *
 * Shapes. Every part of FX has a stand-in: the shape the page reads, with
 * nothing in it. Safe.source(key, answer) lays the answer over its stand-in,
 * deeply, so a part the launcher left out or answered null (an experiment
 * pinned to an older alhazen has no calibration presets, say) is an empty
 * list or mapping and never a null the page would read through.
 *
 * Guards. Safe.part(what, draw) draws one part of a page; when it throws,
 * that part reads "This part could not be drawn: <reason>" with the details
 * and the rest of the page is drawn as usual. Safe.each(what, steps) runs
 * steps that draw nothing themselves, each on its own.
 *
 *   Safe.STAND                 the stand-in of each FX source
 *   Safe.fill(value, stand)    value over its stand-in, deeply
 *   Safe.source(key, value)    the same, for a named FX source
 *   Safe.answer(path, value)   the same, for what is read on demand (K.need)
 *   Safe.part(what, fn, ...a)  fn(...a), or the notice when it throws
 *   Safe.soft(what, fn, alt)   fn(), or alt when it throws
 *   Safe.each(what, fns)       every fn, whichever of them throws
 *   Safe.wrap(obj, prefix)     every function of obj becomes a guarded part
 *   Safe.failures              what was caught, newest last
 */
'use strict';

const Safe = (() => {
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const isMap = (v) => !!v && typeof v === 'object' && !Array.isArray(v);
  const clone = (v) => (v === undefined ? v : JSON.parse(JSON.stringify(v)));

  /* One experiment of /api/state. */
  const PROJECT = {
    id: '', name: '', title: '', slug: '', path: '', python: '', available: false, archived: false,
    measurements: [], parameter_sets: [], scripts: [], tasks: [], ladders: [], rigs: [], machine_rigs: [], shared_rigs: [], configs: [],
    capabilities: [], calibration_targets: {images: [], defaults: {pulse: {}}}, meta: {},
  };
  /* A list stand-in with one entry describes each entry of the list; an answer that is not a list becomes an empty one. */
  const STAND = {
    experiments: {projects: [PROJECT], runs: [], active: null},
    system: {alhazen: '', machine: '', disk: null},
    ai: {available: false, reason: ''},
    account: {configured: false, state: '', message: '', links: {}},
    library: {configured: false, items: [], uploads: {}, local: {}, source: null},
    servers: {servers: [], default: null, credentials: {}, sync: {}, login: {}},
    rig_configs: {machine: {}, default: null, configs: [], sync: {}},
    rig_templates: {templates: [], suggested: null},
    rig_schema: {properties: {}, $defs: {}},
    subjects: {subjects: [], experimenters: [], assigned: [], files: {}},
    sessions: {launches: [], sessions: [], roots: [], missing: [], problems: []},
    data_roots: {roots: [], missing: [], problems: []},
    session_rig: {machine: {}, config: {}, configs: [], values: {monitor: {}, devices: {}}, events: [], task_events: [], dropped: [], calibration_presets: {presets: {}}, live_streams: {}},
    task_schema: {properties: {}, $defs: {}},
    training: {ladders: []},
  };

  /* What the page reads on demand (K.need), by the start of its address. An answer that is not a
   * mapping at all is said as an error, which every part that reads one already shows. */
  const NEED = [
    ['/api/data/run', {images: [], files: [], tables: [], texts: [], artifacts: []}],
    ['/api/data/notes', {text: ''}],
    ['/api/data/table', {columns: [], rows: []}],
    ['/api/data/text', {text: ''}],
    ['/api/upload/receipts', {receipts: []}],
    ['/api/config', {values: {}}],
    ['/api/runs/', {log: '', command: []}],
    ['/api/machine-rigs/history', {saves: [], versions: []}],
    ['/api/machine-rigs/version', {text: ''}],
    ['/api/manage/csv-plan', {rows: [], files: []}],
    ['/api/manage/participants-plan', {rows: [], files: []}],
    ['/api/training', {ladders: []}],
  ];
  function answer(path, value) {
    if (!isMap(value)) return {error: 'The launcher answered nothing for this part.'};
    if (value.error) return value;
    const hit = NEED.find(([p]) => String(path).startsWith(p));
    return hit ? fill(value, hit[1]) : value;
  }

  function fill(value, stand) {
    if (Array.isArray(stand)) {
      if (!Array.isArray(value)) return [];
      return stand.length ? value.map((x) => fill(x, stand[0])) : value;
    }
    if (isMap(stand)) {
      if (!isMap(value)) return fill({}, stand);
      for (const k of Object.keys(stand)) value[k] = fill(value[k], stand[k]);
      return value;
    }
    return value === undefined || value === null ? stand : value;
  }
  const source = (key, value) => (key in STAND ? fill(value, STAND[key]) : value);
  const empty = (key) => fill(null, STAND[key]);

  const failures = [];
  function report(what, e) {
    failures.push({what, message: e && e.message ? e.message : String(e)});
    if (failures.length > 50) failures.shift();
    if (typeof console !== 'undefined') console.error(`${what} could not be drawn:`, e);
  }
  const html = (what, e) => `<div class="banner warn broke5" role="alert" data-broke="${esc(what)}"><span class="lamp warn" aria-hidden="true"></span><div><b>This part could not be drawn: ${esc(e && e.message ? e.message : String(e))}</b>`
    + `<details class="fold"><summary>Console details</summary><pre class="display log prob5-raw" tabindex="0">${esc(`${what}\n${(e && e.stack) || e}`)}</pre></details></div></div>`;
  function part(what, fn, ...args) { try { return fn(...args); } catch (e) { report(what, e); return html(what, e); } }
  function soft(what, fn, alt) { try { return fn(); } catch (e) { report(what, e); return alt; } }
  function each(what, fns) { let n = 0; for (const f of fns) { try { f(); } catch (e) { n++; report(`${what}${f.name ? ` (${f.name})` : ''}`, e); } } return n; }
  function wrap(obj, prefix) {
    for (const k of Object.keys(obj)) {
      const fn = obj[k];
      if (typeof fn !== 'function' || fn.guarded) continue;
      const g = (...args) => part(`${prefix}${k}`, fn, ...args);
      g.guarded = true;
      obj[k] = Object.assign(g, fn);
    }
    return obj;
  }
  return {STAND, PROJECT, NEED, answer, fill, source, empty, failures, report, html, part, soft, each, wrap, clone};
})();

if (typeof window !== 'undefined') window.Safe = Safe;
