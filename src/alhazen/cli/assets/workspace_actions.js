/* What the page's keys do to the dashboard: every action is one request to
 * the backend, then the parts of FX it changed are read again and the page
 * redrawn. Dialog keys carry data-do="<name>"; menus and page keys use
 * data-act="do" data-do="<name>" data-arg="…".
 *
 *   A.run(name, el, {values, form, msg, shut})
 *
 * A refused action leaves the dialog open and says why inside it. */
(function () {
  'use strict';
  const K = window.K, Boot = window.Boot, fx = window.FX, proj = K.proj;
  const A = (window.A = {});
  const api = Boot.api, pid = () => proj.id;
  const nul = (v) => (v == null || String(v).trim() === '' ? null : v);
  /* Read parts of FX again, rebuild the model, redraw. */
  const again = async (...keys) => { if (keys.length) await Boot.load(keys); K.build(); if (K.rerender) K.rerender(); if (K.followSync) K.followSync(); };
  A.again = again;
  /* While the library uploads an experiment in the background, read it again until the job ends, so the page says how it went. */
  /* Followed too while the launcher reads the library itself (after it starts, or a connection changes): its first answer holds no copy yet. */
  K.followUpload = () => { clearTimeout(K._up); const busy = () => !!fx.library.refreshing || Object.values(fx.library.uploads || {}).concat((fx.library.items || []).map((x) => x.job)).some((j) => j && j.status === 'running');
    /* Unsaved edits are not drawn over: it asks again once they are saved or left. Its redraw is one nobody asked for,
     * so a dialog keeps what is typed or chosen in it (U.close). */
    const step = async () => { if (window.U5 && window.U5.dirty && window.U5.dirty()) { K._up = setTimeout(step, 1500); return; } try { await Boot.load(['library']); K.build(); if (K.rerender) K.rerender(true); if (K.followSync) K.followSync(); } catch (e) { /* asked again on the next step */ } if (busy()) K._up = setTimeout(step, 1500); }; if (busy()) K._up = setTimeout(step, 1500); };
  /* What an action answers: in a dialog, the one alert at the top of its body (U.say); elsewhere a toast. */
  /* Session setup follows a rig config that was just made this machine's default, as the dashboard before this design did (1d8851c opened on the default unless one was picked in the form). */
  const follow = (id) => { const r = K.rigs.find((x) => x.id === id); if (r && !r.problem && K.setup.rig !== r.name) K.setSetup('rig', r.name); };
  const fail = (el, msg, bad = true, detail = '') => { if (!(window.U5 && window.U5.say(el, msg, bad, detail))) K.toast(K.errLine(msg)); };
  const subj = (code) => K.subjects.find((x) => x.code === code);
  const expr = (name) => K.experimenters.find((x) => x.name === name);
  const selection = (list) => { const by = {}; for (const s of list) (by[s.root] = by[s.root] || []).push(s.dataId || s.id); return Object.entries(by).map(([root, runs]) => ({root, runs})); };
  A.selection = selection;

  /* A task parameter file is checked by the experiment's own Python, then kept for this run, written back, or saved as a new one. */
  const task = (action, label, v, more) => { const ps = (proj.parameter_sets || []).find((x) => x.label === label) || {}, file = ps.params ? K.need(`/api/config?project=${encodeURIComponent(pid())}&path=${encodeURIComponent(ps.params)}`) : null;
    return api('/api/task-settings', Object.assign({action, project: pid(), selected: label || null, values: v, sha256: file ? file.sha256 : null}, more)); };
  const target = (t) => { t = Object.assign({}, t); (t.appearance === 'standard' ? ['images', 'image_size_dva'] : ['dot_color', 'dot_size_px']).concat(['pulse', 'ring_shrink', 'ring_knock'].filter((k) => k !== t.motion), t.appearance === 'random_images' && !(t.images || []).length ? ['images'] : []).forEach((k) => delete t[k]); return t; };
  const cal = (action, v, more) => api('/api/calibration-settings', Object.assign({project: pid(), action, target: target(v.target), sha256: (fx.session_rig.calibration_presets || {}).sha256}, more));

  const node = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
  const upCtx = (server) => ({api, node, project: pid(), server: server ? server.id : null, serverName: server ? server.name : '', protocol: server ? server.protocol : '',
    link: (cls, text) => { const a = node('a', cls, text); a.href = '#/settings/servers'; return a; }});
  const upDone = async () => { K.drop('/api/upload/'); await again('sessions'); };
  const upBegin = (el, list) => { let box = el.parentElement; while (box && !box.querySelector('[data-up-box]')) box = box.parentElement; box = box || document; const host = box.querySelector('[data-up-box]'), pick = box.querySelector('[data-up-server]');
    const all = fx.servers.servers || [], server = all.find((x) => x.id === (pick ? pick.value : fx.servers.default)) || all[0];
    if (!host || !server) throw new Error('Add an upload server in Settings, Servers first.');
    if (!list.length) throw new Error('No session to upload.');
    window.ArchiveUpload.begin(upCtx(server), host, selection(list)); };
  /* Wherever an Upload block is drawn, the upload in progress shows in it, and the page reads the receipts again when it ends. */
  const upWatch = () => document.querySelectorAll('[data-up-progress]:not([data-on])').forEach((n) => { n.dataset.on = '1'; window.ArchiveUpload.watch(n, upCtx(null), upDone); });
  /* The parts the earlier dashboard drew itself are mounted where the page leaves a place for them. */
  const mPanel = (eyebrow, title, aside) => { const box = node('section', 'panel'), head = node('div', 'panel-head'); head.append(node('h2', '', title)); if (aside) head.append(aside); box.append(head); return box; };
  const MOUNT = {
    juice: (n) => { const d = K.dataDetail(K.session(n.dataset.arg)); if (d && d.juice && window.JuiceChart) n.replaceChildren(window.JuiceChart.render(d.juice, {node})); },
    training: (n) => { const t = K.need(`/api/training?project=${encodeURIComponent(pid())}`); const box = t && !t.error && window.TrainingLadder ? window.TrainingLadder.historyPanel(t, {node, panel: mPanel}) : null; if (box) n.replaceChildren(box); }};
  const mountAll = () => document.querySelectorAll('[data-mount]:not([data-on])').forEach((n) => { n.dataset.on = '1'; MOUNT[n.dataset.mount](n); });
  new MutationObserver(mountAll).observe(document.getElementById('app'), {childList: true, subtree: true});
  new MutationObserver(upWatch).observe(document.getElementById('app'), {childList: true, subtree: true}); upWatch();

  const STALE_DRAFT = 'This config changed since your draft', esc = K.esc;
  const DO = {
    /* ---- Config editors: a rig config is saved on this machine; a preset and a parameter file are changed for one run ---- */
    'cfg-use': async (el, c) => { const [kind, name] = el.dataset.arg.split(/:(.*)/), v = JSON.parse(JSON.stringify(c.values));
      if (kind === 'rig') { const r = K.rig(name); await api('/api/rig-settings', {id: r.id, values: v, sha256: r.sha256}); /* A draft changed again is still a draft of the version it was begun on, not of the one the config has since become. */
        const kept = c.form && c.form.kept && K.tempRig && K.tempRig.name === r.name && K.tempRig.sha256;
        K.tempRig = {name: r.name, values: v, sha256: kept || r.sha256}; }
      else if (kind === 'cal') { K.tempTarget = (await cal('use', v)).target; K.tempTargetOf = name; }
      else { /* A draft put back to the saved values is no draft: the run is the config's again. */ const kept = (await task('use', name, v)).values, draft = !c.form || !c.form.saved || JSON.stringify(c.values) !== JSON.stringify(c.form.saved); K.tempParams = draft ? kept : null; K.tempParamsOf = draft ? name : null; }
      if (K.rerender) K.rerender(); },
    /* The rig config as edited, checked as it would be on Save; nothing is written. */
    'cfg-check': async (el, c) => { const name = el.dataset.arg.split(/:(.*)/)[1], r = K.rig(name);
      const out = await api('/api/machine-rigs/check', {id: r.id, text: JSON.stringify(c.values)});
      const ch = (out.changes || []).map((x) => x.path || String(x));
      c.keep = true; c.msg = ch.length ? `This config is valid. Saving it would change ${ch.length} setting${ch.length === 1 ? '' : 's'}: ${ch.join(', ')}.` : 'This config is valid, and the same as the saved one.'; },
    'cfg-update': async (el, c) => { const [kind, name] = el.dataset.arg.split(/:(.*)/);
      if (kind === 'cal') { await cal('update', c.values, {selected: name}); K.tempTarget = K.tempTargetOf = null; await again('session_rig'); return; }
      if (kind === 'par') { await task('update', name, c.values); K.tempParams = null; K.drop('/api/config'); await again('experiments'); return; }
      const r = K.rig(name), ev = K.eventChoices(c.values), chosen = ev.lines.length + ev.diode.length > 0, values = JSON.parse(JSON.stringify(c.values));
      /* The editor opened on a draft kept for the run (Use for this run), and the config was changed since (here, in another tab
         or by a sync): the draft's other settings are the old ones, so saving it would take that change back. Refused, as a save
         of a file changed on disk is; Reload drops the draft, Keep my draft saves it over the change. */
      const draft = c.form && c.form.kept && K.tempRig && K.tempRig.name === r.name ? K.tempRig : null;
      if (draft && draft.sha256 && draft.sha256 !== r.sha256 && el.dataset.keep !== '1') throw Object.assign(new Error(STALE_DRAFT), {after: () => {
        const at = el.closest('dialog').querySelector('.d5-body > .derr .derr-in'); if (!at) return;
        at.insertAdjacentHTML('beforeend', ` <span class="row" data-stale-draft><button type="button" class="key small" data-act="do" data-do="rig-draft-reload" data-arg="${esc(r.name)}" title="Drop the draft and open the config as it is now">Reload</button><button type="button" class="key small" data-act="d5-done" data-do="cfg-update" data-arg="${esc(el.dataset.arg)}" data-keep="1" data-msg="${esc(el.dataset.msg || '')}" title="Save the draft over the changed config">Keep my draft</button></span>`); }});
      /* Event choices are never written into a machine's config (machine_rig.strip_events): they are the session's.
         Checked first as Use for this run checks them, then kept for the next run instead of dropped without a word. */
      if (chosen) await api('/api/rig-settings', {id: r.id, values, sha256: r.sha256});
      let out;
      try { out = await api('/api/machine-rigs/save', {id: r.id, values: c.values, sha256: r.sha256, by: /^#\/settings/.test(location.hash) ? 'rigs page' : 'run page'}); }
      catch (e) { if (e.status === 409 || /changed (elsewhere|on disk|since)/.test(e.message || '')) throw new Error(`${r.name} changed since you opened it (here, in another tab or by a sync), so this was not saved. Close and open it again to see the new version; copy anything you want to keep first.`); throw e; }
      if (chosen) {
        K.tempRig = {name: r.name, values};
        const what = [ev.diode.length ? `photodiode: ${ev.diode.join(', ')}` : '', ev.lines.length ? `event lines: ${ev.lines.join(', ')}` : ''].filter(Boolean).join('; ');
        const saved = out && Array.isArray(out.saved) ? out.saved.length > 0 : true;
        c.msg = `${saved ? `Rig config “${r.name}” updated. ` : `Nothing else in rig config “${r.name}” changed. `}The event choices (${what}) are each session’s, so they are kept for the next run, not written into the config.`;
      } else if (K.tempRig && K.tempRig.name === r.name) K.tempRig = null;
      await again('rig_configs', 'session_rig');
      /* What is kept for the next run is a draft of the config as it was just saved. */
      if (K.tempRig && K.tempRig.name === r.name) K.tempRig.sha256 = K.rig(r.name).sha256; },
    'rig-draft-reload': async (el) => { const name = el.dataset.arg; if (K.tempRig && K.tempRig.name === name) K.tempRig = null; window.U5.settle(); window.U5.close(); window.U5.open('rig-settings', name); },
    'cfg-saveas': async (el, c) => { const [kind, name] = el.dataset.arg.split(/:(.*)/), n = el.closest('.popover5, .pop5, dialog').querySelector('[name=saveas-name]').value.trim();
      if (kind === 'cal') { const out = await cal('copy', c.values, {name: n}); K.tempTarget = K.tempTargetOf = null; await again('session_rig'); if (out.selected) K.setSetup('preset', out.selected); if (K.rerender) K.rerender(); return; }
      if (kind === 'par') { const out = await task('copy', name, c.values, {name: n}); K.tempParams = null; K.drop('/api/config'); await again('experiments'); if (out.label) K.setSetup('paramSet', out.label); if (K.rerender) K.rerender(); return; }
      const r = K.rig(name), out = await api('/api/machine-rigs/create', {copy_of: r.id, values: c.values, sha256: r.sha256, name: n}); await again('rig_configs');
      const made = K.rigs.find((x) => x.id === out.created); if (made) K.setSetup('rig', made.name); await again('session_rig'); },
    /* ---- Experiments ---- */
    'open-project': async (el) => { Boot.open(el.dataset.arg); },
    /* A task's defaults and its parameter choices are read in the experiment's interpreter: another one, or a changed environment, may answer others. */
    recheck: async () => { await api('/api/projects', {project: proj.id, path: proj.path, python: proj.python || ''}); K.drop('/api/task-settings'); K.drop('/api/schema'); await again('experiments', 'system', 'task_schema'); },
    'check-folder': async (el, c) => { const v = c.values || {}; const a = await api(`/api/manage/folder?path=${encodeURIComponent(v.folder || '')}&python=${encodeURIComponent(v.python || '')}`); c.keep = true; c.msg = a.error || a.problem || a.note || a.message || (a.ok === false ? 'This folder cannot be registered.' : `Found ${a.title || a.name || 'an experiment'}${a.alhazen_version ? ` · alhazen ${a.alhazen_version}` : ''}.`); },
    register: async (el, c) => { const p = await api('/api/manage/register', {path: c.values.folder, python: c.values.python || ''}); K.drop('/api/manage/overview'); if (p && p.id === Boot.project) { K.drop('/api/config'); K.drop('/api/task-settings'); } await Boot.load(['experiments']); if (p && p.id) { if (p.id === Boot.project) await again('system'); Boot.open(p.id); } },
    'project-save': async (el, c) => { await api('/api/projects', {project: proj.id, path: proj.path, python: c.values.python || ''}); K.drop('/api/task-settings'); K.drop('/api/schema'); await again('experiments', 'system', 'task_schema'); },
    /* Delete (unregister) the experiment named by the button, not only the open one. The open one goes to
     * Overview; deleting another keeps this page, in place. */
    unregister: async (el) => { const id = (el && el.dataset.arg) || pid(); await api('/api/projects/remove', {id}); K.drop('/api/manage/overview'); if (id === Boot.project) { await Boot.load(['experiments']); Boot.open(''); } else await again('experiments'); },
    archive: async (el) => { const id = (el && el.dataset.arg) || pid(); await api('/api/manage/archive', {project: id, archived: true}); K.drop('/api/manage/overview'); await again('experiments'); },
    /* Read a registered folder again (after it was updated to a newer version): registering it again keeps
     * its notes, archive state and chosen interpreter, and re-reads its versions and tasks. */
    reload: async (el) => { const id = (el && el.dataset.arg) || pid(), x = K.projects.find((p) => p.id === id); if (!x) throw new Error('That experiment is no longer registered'); await api('/api/manage/register', {project: x.id, path: x.path, python: ''}); K.drop('/api/manage/overview'); if (id === Boot.project) { K.drop('/api/config'); K.drop('/api/task-settings'); await again('experiments', 'system'); } else await again('experiments'); },
    restore: async (el) => { await api('/api/manage/archive', {project: el.dataset.arg || pid(), archived: false}); await again('experiments'); },
    'meta-save': async (el) => { const box = el.closest('form, .stack, section') || document, g = (n) => (box.querySelector(`[name="${n}"]`) || {}).value || ''; await api('/api/manage/meta', {project: pid(), fields: {description: g('exp-desc'), notes: g('exp-notes')}}); /* Saved: what is in the boxes is no longer an unsaved edit. */ box.querySelectorAll('textarea').forEach((t) => { t.defaultValue = t.value; }); await again('experiments'); },
    /* ---- People ---- */
    'subject-save': async (el, c) => { const v = c.values, old = subj(el.dataset.arg), prev = old || {};
      const fields = {code: v.code, initials: nul(v.initials), age: v.age == null ? null : String(v.age), sex: nul(v.sex), notes: nul(v.notes), extra: v.extra || prev.extra || []};
      await api(old ? '/api/manage/people/subject-update' : '/api/manage/people/subject-add', old ? {project: pid(), id: old.id, revision: old.revision, fields} : {project: pid(), fields}); await again('subjects'); },
    'experimenter-save': async (el, c) => { const v = c.values, old = expr(el.dataset.arg), fields = {name: v.name, initials: nul(v.initials), notes: nul(v.notes)};
      await api(old ? '/api/manage/people/experimenter-update' : '/api/manage/people/experimenter-add', old ? {project: pid(), id: old.id, revision: old.revision, fields} : {project: pid(), fields, assign: true}); await again('subjects'); },
    'archive-subject': async (el) => { const s = K.subjects.find((x) => x.id === el.dataset.arg); await api('/api/manage/people/subject-status', {project: pid(), id: s.id, revision: s.revision, status: s.status === 'archived' ? 'active' : 'archived'}); await again('subjects'); },
    'archive-experimenter': async (el) => { const e = K.experimenters.find((x) => x.id === el.dataset.arg); await api('/api/manage/people/experimenter-status', {project: pid(), id: e.id, revision: e.revision, status: e.status === 'archived' ? 'active' : 'archived'}); await again('subjects'); },
    assign: async (el) => { await api('/api/manage/people/assign', {project: pid(), experimenter: el.dataset.arg}); await again('subjects'); },
    unassign: async (el) => { await api('/api/manage/people/unassign', {project: pid(), experimenter: el.dataset.arg}); await again('subjects'); },
    'csv-apply': async (el) => { const kind = el.dataset.arg, st = (K.csvImport || {})[kind] || {}, plan = st.plan || K.need(`/api/manage/csv-plan?project=${encodeURIComponent(pid())}&kind=${kind}`);
      await api('/api/manage/people/csv-apply', {project: pid(), kind, digest: plan.digest, ...(st.plan ? {name: st.name, content: st.content} : {})}); delete K.csvImport[kind]; K.drop('/api/manage/'); await again('subjects'); },
    /* The chosen file's text goes to the server, which answers with the plan the exported copy's path gives. */
    'csv-preview': async (el) => { const kind = el.dataset.arg, file = (document.querySelector('dialog[open] input[type="file"]').files || [])[0];
      if (!file) throw new Error('Choose a file first');
      const content = await file.text(), plan = await api('/api/manage/csv-preview', {project: pid(), kind, name: file.name, content});
      (K.csvImport = K.csvImport || {})[kind] = {name: file.name, content, plan}; K.open('import-csv', kind); },
    'csv-copy': async (el) => { (K.csvImport = K.csvImport || {})[el.dataset.arg] = {copy: true}; K.drop('/api/manage/csv-plan'); K.open('import-csv', el.dataset.arg); },
    'csv-again': async (el) => { delete (K.csvImport || {})[el.dataset.arg]; K.open('import-csv', el.dataset.arg); },
    /* One table of the chosen sessions, joined: the rows the backend reads, written as CSV here. */
    /* The pooled table as it is in the page: every loaded row, in the order and under the filter shown. */
    'pool-csv': async () => { const t = K.pool5 && K.pool5.table; if (!t || !t.rows.length) throw new Error('Load a table first.'); const cell = (x) => (/[",\n]/.test(x) ? `"${x.replace(/"/g, '""')}"` : x);
      const a = document.createElement('a'); a.href = URL.createObjectURL(new Blob([[t.columns.map(cell).join(',')].concat(t.rows.map((r) => r.map(cell).join(','))).join('\n') + '\n'], {type: 'text/csv'}));
      a.download = `${proj.slug || proj.name}_${K.pool5.kind}_pooled.csv`; document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 1000); },
    'pool-download': async (el, c) => { const v = c.values, list = K.sessions.filter((s) => s.hasData && (v.sessions || []).includes(s.id)); if (!list.length) throw new Error('Choose at least one session.');
      const cols = [], rows = [];
      for (const g of selection(list.map((s) => ({root: s.root, id: s.dataId})))) { const t = await api(`/api/data/table?project=${encodeURIComponent(pid())}&root=${encodeURIComponent(g.root)}&runs=${encodeURIComponent(g.runs.join(','))}&kind=${encodeURIComponent(v.kind)}`);
        for (const k of t.columns) if (!cols.includes(k)) cols.push(k);
        for (const r of t.rows) rows.push(Array.isArray(r) ? Object.fromEntries(t.columns.map((k, i) => [k, r[i]])) : r); }
      if (!rows.length) throw new Error(`The chosen sessions hold no ${v.kind} rows.`);
      const cell = (x) => { const t = x == null ? '' : typeof x === 'object' ? JSON.stringify(x) : String(x); return /[",\n]/.test(t) ? `"${t.replace(/"/g, '""')}"` : t; };
      const a = document.createElement('a'); a.href = URL.createObjectURL(new Blob([[cols.map(cell).join(',')].concat(rows.map((r) => cols.map((k) => cell(r[k])).join(','))).join('\n') + '\n'], {type: 'text/csv'}));
      a.download = `${proj.slug || proj.name}_${v.kind}_pooled.csv`; document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 1000); },
    'notes-save': async (el) => { const s = K.sessions.find((x) => x.id === el.dataset.arg), box = document.querySelector(`[data-notes="${el.dataset.arg}"]`);
      await api('/api/data/notes', {project: pid(), root: s.root, run: s.dataId, text: box.value}); delete K.noteDrafts[s.id]; K.drop('/api/data/notes'); K.toast('Notes saved'); if (K.rerender) K.rerender(); },
    'people-export': async () => { await api('/api/manage/people/export', {project: pid()}); await again('subjects'); },
    readback: async () => { const plan = K.need(`/api/manage/participants-plan?project=${encodeURIComponent(pid())}`); await api('/api/manage/people/participants-apply', {project: pid(), digest: plan.digest}); K.drop('/api/manage/'); await again('subjects'); },
    /* ---- Rigs ---- */
    'rig-default': async (el) => { await api('/api/machine-rigs/default', {id: el.dataset.arg}); await again('rig_configs', 'session_rig'); follow(el.dataset.arg); },
    'rig-delete': async (el) => { const r = K.rigs.find((x) => x.id === el.dataset.arg); await api('/api/machine-rigs/delete', {id: r.id, sha256: r.sha256}); await again('rig_configs', 'session_rig'); },
    'rig-add': async (el, c) => { const v = c.values, body = {name: v.name}; if (v.from) body.template = v.from; const a = await api('/api/machine-rigs/create', body); const made = a && (a.created || a.id || (a.config && a.config.id)); if (v.default && made) await api('/api/machine-rigs/default', {id: made}); await again('rig_configs', 'rig_templates', 'session_rig');
      if (v.default && made) follow(made); },
    'rig-file-check': async (el, c) => { const r = K.rigs.find((x) => x.id === el.dataset.arg), out = await api('/api/machine-rigs/check', {id: r.id, text: c.values.text});
      const ch = (out.changes || []).map((x) => x.path || String(x)); c.keep = true; c.msg = ch.length ? `Valid. Saving it would change ${ch.length} setting${ch.length === 1 ? '' : 's'}: ${ch.join(', ')}.` : 'Valid, and the same settings as the saved one.'; },
    'rig-file-save': async (el, c) => { const r = K.rigs.find((x) => x.id === el.dataset.arg);
      try { await api('/api/machine-rigs/save', {id: r.id, text: c.values.text, sha256: r.sha256}); }
      catch (e) { if (e.status === 409 || /changed (elsewhere|on disk|since)/.test(e.message || '')) throw new Error(`${r.name} changed since you opened it (here, in another tab or by a sync), so this was not saved. Close and open it again to see the new version; copy anything you want to keep first.`); throw e; }
      if (K.tempRig && K.tempRig.name === r.name) K.tempRig = null; await again('rig_configs', 'session_rig'); },
    'rig-rename': async (el, c) => { const r = K.rigs.find((x) => x.id === el.dataset.arg); await api('/api/machine-rigs/rename', {id: r.id, name: c.values.name, sha256: r.sha256}); await again('rig_configs', 'session_rig'); },
    'rig-sync': async () => { await api('/api/machine-rigs/sync', {}); await again('rig_configs'); },
    'rig-resolve': async (el) => { await api('/api/machine-rigs/resolve', {id: el.dataset.arg, keep: el.dataset.keep}); await again('rig_configs', 'session_rig'); },
    'machine-name': async (el, c) => { await api('/api/machine-rigs/machine-name', {name: c.values.name}); await again('rig_configs'); },
    /* ---- Servers ---- */
    'server-save': async (el, c) => { const v = Object.assign({}, c.values), old = (fx.servers.servers || []).find((x) => x.id === el.dataset.arg); if (old) v.id = old.id; const dl = el.closest('dialog'); for (const k of ['password', 'passphrase', 'privateKey']) if (!v[k]) { const x = dl && dl.querySelector(`[name="clear-${k}"]`); if (x && x.checked) v[k] = null; else delete v[k]; } await api('/api/upload/servers/save', {server: v}); await again('servers'); },
    'server-test': async (el, c) => { const a = await api('/api/upload/servers/test', {id: el.dataset.arg}); c.keep = true; c.msg = a.ok === false ? a.error || a.message || 'Not reachable.' : a.message || 'Reachable.'; },
    'server-default': async (el) => { await api('/api/upload/servers/default', {id: el.dataset.arg}); await again('servers'); },
    'server-delete': async (el) => { const s = fx.servers.servers.find((x) => x.id === el.dataset.arg); await api('/api/upload/servers/delete', {id: s.id}); await again('servers'); },
    'server-sync': async () => { await api('/api/upload/servers/sync', {}); await again('servers'); },
    'server-resolve': async (el) => { await api('/api/upload/servers/resolve', {id: el.dataset.arg, keep: el.dataset.keep}); await again('servers'); },
    /* ---- Uploads ---- */
    /* An upload asks first: the login an SFTP server needs, then a dry run of what would be copied, then the confirm (workspace_upload.js). */
    upload: async (el) => { upBegin(el, [K.session(el.dataset.arg)]); },
    'upload-all': async (el) => { upBegin(el, K.sessions.filter((s) => s.hasData && !s.upload)); },
    'upload-cancel': async () => { await api('/api/upload/cancel', {}); K.drop('/api/upload/'); await again(); },
    /* ---- Library and account ---- */
    'library-refresh': async () => { try { await api('/api/library/refresh', {}); } finally { K.drop('/api/library/upload'); await again('library'); } },
    /* What an upload would send is read each time it is asked for: the folder may have changed since. */
    'library-upload-open': async () => { K.drop('/api/library/upload'); K.open('library-upload'); },
    /* A platform that does not answer is said in a sentence; what the system said of it (a resolver's or a socket's error) is kept under Details. The typed address stays. */
    'library-connect': async (el, c) => {
      try { await api('/api/library/connect', {url: c.values.url, token: c.values.token, label: String(c.values.label || '').trim()}); }
      catch (e) { const m = /cannot be reached: ([\s\S]+)$/.exec(e.message || ''); if (!m) throw e;
        throw Object.assign(new Error(`The platform at ${c.values.url} cannot be reached. Check the address and that this machine is online.`), {detail: m[1]}); }
      await again('library', 'account', 'ai', 'servers', 'rig_configs'); },
    'library-disconnect': async () => { await api('/api/library/disconnect', {}); await again('library', 'account', 'ai', 'servers', 'rig_configs'); },
    /* The dialog's choice: the last commit, or the folder with its uncommitted changes. */
    'library-upload': async (el) => { const d = el && el.closest('dialog'), pick = d && d.querySelector('input[name="lib-what"]:checked'); await api('/api/library/upload', {project: pid(), uncommitted: !!pick && pick.value === '1'}); K.drop('/api/library/upload'); await again('library'); K.followUpload(); },
    'library-download': async (el) => { await api('/api/library/download', {id: el.dataset.arg, replace: el.dataset.replace === '1'}); await again('library', 'experiments'); K.followUpload(); },
    'account-refresh': async () => { await api('/api/account/refresh', {}); await again('account'); },
    /* ---- The dashboard itself ---- */
    shutdown: async () => { await api('/api/shutdown', {}); document.getElementById('app').innerHTML = '<p class="boot" role="status">The dashboard has shut down. You can close this tab.</p>'; },
    'open-page': async (el) => { const s = K.session(el.dataset.arg), a = await api(`/api/data/page?${K.runQuery(s)}&name=${encodeURIComponent(el.dataset.name || 'figures/live_monitor.html')}`); if (a && a.url) window.open(a.url, '_blank', 'noopener'); else throw new Error('This session saved no such page.'); },
    'download-table': async (el) => { const s = K.session(el.dataset.arg), d = await api(`/api/data/run?${K.runQuery(s)}`), t = (d.tables || []).find((x) => x.kind === (el.dataset.kind || 'trials')); if (!t) throw new Error(`This session saved no ${el.dataset.kind || 'trials'} table.`); const a = document.createElement('a'); a.href = K.fileUrl(s, t.name, true); a.download = ''; document.body.append(a); a.click(); a.remove(); },
    copy: async (el) => { await navigator.clipboard.writeText(el.dataset.arg || ''); },
  };
  A.DO = DO;
  A.run = async (name, el, c = {}) => {
    const fn = DO[name];
    if (!fn) { if (c.shut) c.shut(); K.toast(c.msg || el.dataset.msg || ''); return; }
    const was = el.disabled; el.disabled = true; el.setAttribute('aria-busy', 'true');
    try { await fn(el, c); if (c.shut && !c.keep) c.shut(); const m = c.msg || el.dataset.msg; if (m) (c.keep ? fail(el, m, false) : K.toast(m)); }
    catch (e) { if (e.message) fail(el, e.message, true, e.detail); if (e.after) e.after(); }
    finally { if (el.isConnected) { el.disabled = was; el.removeAttribute('aria-busy'); } }
  };
  /* A key inside a dialog acts on that dialog's own form. */
  /* A transfer or a read under way when the page is opened is followed as one started from it is. */
  K.followUpload();
  /* A change here is sent to the platform in the background: the rig configs and the servers are read again until that sync has ended, so the page says how it went. */
  K.followSync = () => { clearTimeout(K._sync); const parts = () => ['rig_configs', 'servers'].filter((k) => ((fx[k] || {}).sync || {}).syncing);
    const step = async () => { const keys = parts(); if (!keys.length) return; if (window.U5 && window.U5.dirty && window.U5.dirty()) { K._sync = setTimeout(step, 1500); return; } const said = () => JSON.stringify(keys.map((k) => fx[k]), (k, v) => (k === 'syncing' ? undefined : v)), was = said(); try { await Boot.load(keys); /* A sync that found nothing new draws nothing again. */ if (said() !== was) { K.build(); if (K.rerender) K.rerender(true); } } catch (e) { /* asked again on the next step */ } if (parts().length) K._sync = setTimeout(step, 1500); }; if (parts().length) K._sync = setTimeout(step, 1500); };
  K.followSync();
  /* The lists another tab (or the platform) can change are read again when this tab is come back to: it regains focus or becomes visible. What is typed and not saved (a dialog, a page's draft, a chosen file) is kept: the reading waits until it is saved or discarded. */
  K.REGAIN = ['experiments', 'rig_configs', 'servers', 'subjects', 'sessions', 'session_rig'];
  K.regain = () => { if (document.hidden || K._regain) return K._regain || Promise.resolve();
    const step = async () => { if (window.U5 && window.U5.dirty && window.U5.dirty()) { await new Promise((r) => { K._regainWait = setTimeout(r, 1500); }); return step(); } const said = () => JSON.stringify(K.REGAIN.map((k) => fx[k])), was = said(), held = K.rigs.find((r) => r.name === K.setup.rig); try { await Boot.load(K.REGAIN); /* Nothing new draws nothing again. */ if (said() !== was) { K.build();
      /* The rig config chosen for the launch, renamed elsewhere, is still the one chosen: a name no longer listed would launch the default instead. */
      const now = held && held.id && !K.rigs.some((r) => r.name === K.setup.rig) ? K.rigs.find((r) => r.id === held.id) : null;
      if (now) { if (K.tempRig && K.tempRig.name === held.name) K.tempRig.name = now.name; K.setup.rig = now.name; K.store.set('setup.' + proj.id, K.setup); }
      if (K.rerender) K.rerender(true); if (K.followSync) K.followSync(); } } catch (e) { /* read again the next time the tab is come back to */ } };
    K._regain = step().finally(() => { K._regain = null; }); return K._regain; };
  window.addEventListener('focus', () => { K.regain(); });
  document.addEventListener('visibilitychange', () => { K.regain(); });
  A.ctx = (el, more = {}) => { const l = window.U5 && window.U5.formOf(el); return Object.assign({values: l ? l.form.values : null, form: l ? l.form : null}, more); };
  K.acts.do = (el) => A.run(el.dataset.do, el, A.ctx(el));
  /* Import from a file starts at the file chooser each time it is opened from a menu. */
  document.addEventListener('click', (e) => { if (e.target.closest && e.target.closest('[data-act="open"][data-name="import-csv"]')) K.csvImport = {}; }, true);
})();
