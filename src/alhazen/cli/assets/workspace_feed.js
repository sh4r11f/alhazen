/* The live feed: what a running session reports, read from the launcher
 * (GET /api/runs/<id>/live for the monitor's panels, /api/runs/<id>/monitor
 * for the running trial's picture, gaze and phase, /api/runs/<id> for the
 * console and the status). Any element carrying data-live="<name>" is kept
 * up to date, so a page lays the live view out its own way.
 *
 *   Live.start(root, {run, started, total, onDone})   follow a running launch
 *   Live.final(root, {run})                           draw a finished launch's kept report
 *   Live.toggle()                                     pause or resume the drawing (the session goes on)
 *   Live.stop()                                       stop following
 */
(function () {
  'use strict';
  const K = window.K, esc = K.esc, Boot = window.Boot;
  const L = (window.Live = {t: 0, playing: false, done: false, root: null, total: 0, duration: 0, run: null, detail: null, report: null, view: null, phase: null, problem: ''});
  const FAST_MS = 250, SLOW_MS = 1000;
  let timer = 0, lastSlow = 0, busy = false, gen = 0, started = 0;
  let seq = {trial: 0, gaze: 0, state: 0}, drawnKey = '', drawnReport = null, drawnLog = null;

  const each = (name, fn) => { if (L.root) L.root.querySelectorAll(`[data-live="${name}"]`).forEach(fn); };
  const set = (name, v) => each(name, (n) => { if (n.textContent !== String(v)) n.textContent = v; });
  const html = (name, v) => each(name, (n) => { n.innerHTML = v; });

  /* The last trial's events in order, each with its time from the trial's start; the newest lit. */
  function phaseStrip(lt) {
    const ev = lt.events;
    return ev.map((e, i) => `<li${i === ev.length - 1 ? ' class="on"' : ''}><b>${esc(String(e.event).replace(/_/g, ' '))}</b><span class="num">+${Math.round(e.ms)} ms</span></li>`).join('');
  }

  /* ---- The framed monitor ----
   * The session serves its own live monitor on another loopback port (detail.monitor). The frame shows that page,
   * asked for with framed=1: a monitor that knows the word (live_monitor.js, "Framed") drops its header and its
   * Panels list, tells this page its height and its panel groups, and takes the group to show from the bar drawn
   * here. The frame is then as tall as the monitor's page and only ever grows for a group, so nothing under it
   * moves when a trial ends. An older alhazen's monitor never answers: its frame keeps a fixed height and scrolls
   * inside itself, as the dashboard framed it before. */
  let mon = {src: '', origin: '', hello: false, legacy: false, heights: {}, section: 'all', sections: [], bar: '', wait: 0};
  let room = null;
  const monFrame = () => (L.root ? L.root.querySelector('[data-mon-frame]') : null);
  const monRoom = (frame) => Math.max(320, Math.round(window.innerHeight - (frame.getBoundingClientRect().top + window.scrollY) - 8));
  function monSay(frame, what) { try { frame.contentWindow.postMessage(Object.assign({type: 'alhazen-dashboard'}, what), Boot.host ? '*' : mon.origin); } catch { /* the frame is gone */ } }
  function monApply(frame) {
    const box = frame.closest('[data-mon]'), bar = box && box.querySelector('[data-monbar]');
    frame.dataset.fit = mon.hello ? 'page' : 'own';
    const h = mon.hello ? mon.heights[mon.section] : 0;
    const want = h ? h + 'px' : '';
    if (frame.style.height !== want) frame.style.height = want;
    if (!bar) return;
    const html = mon.hello ? mon.sections.map((x) => `<button type="button" role="tab" id="montab-${esc(x.key)}" aria-selected="${x.key === mon.section}" data-act="monsec" data-arg="${esc(x.key)}">${esc(x.label)}${x.count !== '' && x.count != null ? ` <span class="count num">${esc(x.count)}</span>` : ''}</button>`).join('') : '';
    if (bar.dataset.key !== html) { bar.dataset.key = html; bar.innerHTML = html; }
    bar.hidden = !html;
  }
  /* For a few seconds after the live monitor goes, its pane keeps the room it had and the page its place. */
  const docTop = (n) => n.getBoundingClientRect().top + window.scrollY;
  const free = (pane) => { pane.style.minHeight = ''; pane.style.marginTop = ''; };
  function hold(frame) {
    const pane = frame.parentNode;
    if (!room || Date.now() - room.at > 15000 || pane.style.minHeight) return;
    pane.style.minHeight = room.h + 'px';
    /* The plot bar is away with the monitor; the pane stands where it stood under it. */
    const gap = room.top - docTop(pane); if (gap > 0) pane.style.marginTop = gap + 'px';
    window.scrollTo(0, room.y);
    setTimeout(() => free(pane), 15000 - (Date.now() - room.at));
  }
  function drawMonitor() {
    /* A session asked to stop closes its monitor at once: the frame goes first, so it does not ask a closed port. */
    const url = L.detail && !L.done && !mon.released && L.detail.status === 'running' ? L.detail.monitor || '' : '';
    if (L.root) L.root.querySelectorAll('[data-mon-open]').forEach((a) => { const open = url ? url + (url.includes('?') ? '&' : '?') + 'theme=' + K.theme() : ''; a.hidden = !url || !!Boot.host; if (url && a.getAttribute('href') !== open) a.setAttribute('href', open); });
    const frame = monFrame(); if (!frame) return;
    const note = frame.parentNode.querySelector('[data-mon-note]');
    /* A run that has ended: its saved monitor in the same frame (L.saved). */
    const kept = !url && saved && saved.url && (!L.run || L.done) && (saved.frame === frame || Date.now() - saved.at < 60000) ? saved.url : '';
    if (!url && !kept) {
      /* The frame is emptied, not only hidden: a hidden page would go on asking its closed port. */
      /* The frame's room and the page's place are kept (room) for the saved monitor that follows the last trial. */
      if (!frame.hidden) { if (mon.hello && frame.offsetHeight > 300) room = {h: frame.offsetHeight, y: window.scrollY, top: docTop(frame.parentNode), at: Date.now()};
        frame.hidden = true; delete frame.dataset.src; if (mon.hello) monSay(frame, {leave: true}); setTimeout(() => { if (!frame.dataset.src) Boot.frame(frame, 'about:blank'); }, 60); }
      if (note) { note.hidden = false; if (mon.released && L.detail && !L.done) note.innerHTML = '<span>The session is ending; its live monitor has closed.</span>'; }
      const bar = frame.closest('[data-mon]').querySelector('[data-monbar]'); if (bar) bar.hidden = true;
      hold(frame);
      return;
    }
    /* The dashboard's own copy of the monitor page, asking the session's monitor through the dashboard (cli/monitor_proxy.py):
     * the same page for every project, whatever alhazen it is pinned to. Only an alhazen whose monitor the dashboard cannot
     * read is framed as its own page, and the note under the frame says so. */
    const own = !kept && !L.detail.monitor_adapted;
    const src = kept ? kept : own ? url + (url.includes('?') ? '&' : '?') + 'framed=1' : Boot.href(`/api/runs/${encodeURIComponent(L.run)}/monitor-page?token=${encodeURIComponent(window.Boot.token())}&framed=1`);
    const old = frame.closest('[data-mon]').querySelector('[data-mon-own]');
    if (old) { old.hidden = !own; if (own) old.textContent = `This experiment runs alhazen ${L.detail.alhazen_version || 'of an unknown version'}, whose live monitor the dashboard cannot read; its own page is shown as it is.`; }
    if (own && Boot.host) {
      /* The session's own page is on its own port, which only its machine reaches. */
      delete frame.dataset.src; frame.hidden = true;
      if (note) { note.hidden = false; note.innerHTML = `<span>This experiment runs alhazen ${esc(L.detail.alhazen_version || 'of an unknown version')}, whose live monitor can be shown only on the machine itself.</span>`; }
      if (old) old.hidden = true;
      return;
    }
    if (mon.src !== src) { clearTimeout(mon.wait); mon = {src, origin: Boot.host ? 'null' : new URL(src).origin, hello: false, legacy: false, heights: {}, section: 'all', sections: [], bar: '', wait: 0}; }
    /* The theme rides on the address the frame is given, not on the one compared: a change of theme is told, not a reload. */
    if (frame.dataset.src !== src) { frame.dataset.src = src; Boot.frame(frame, src + (src.includes('?') ? '&' : '?') + 'theme=' + K.theme()); mon.hello = false; }
    if (kept) saved.frame = frame;
    if (frame.hidden) frame.hidden = false;
    if (note && !note.hidden) note.hidden = true;
    /* The saved monitor takes the live one's place: the pane keeps the room the live one had until the saved page
     * says its own height, and the page stays where it was read, not thrown back to its top. */
    if (kept) hold(frame);
    else if (mon.hello && frame.offsetHeight > 300) room = {h: frame.offsetHeight, y: window.scrollY, top: docTop(frame.parentNode), at: Date.now()};
    monApply(frame);
  }
  window.addEventListener('message', (e) => {
    const frame = monFrame(), d = e.data || {};
    if (!frame || e.source !== frame.contentWindow || e.origin !== mon.origin || d.type !== 'alhazen-monitor') return;
    const first = !mon.hello;
    if (d.ended) { mon.released = true; drawMonitor(); return; }
    mon.hello = true; mon.section = String(d.section || 'all'); mon.sections = Array.isArray(d.sections) ? d.sections : [];
    mon.heights[mon.section] = Math.max(mon.heights[mon.section] || 0, Math.round(Number(d.height) || 0));
    monApply(frame);
    /* Given back once the page has said its groups, which is when the plot bar is drawn above it again. */
    if (frame.parentNode.style.minHeight && mon.sections.length) free(frame.parentNode);
    if (first) monSay(frame, {viewport: monRoom(frame), theme: K.theme()});
  });
  /* The monitor wears the dashboard's theme, framed or opened in its own tab (another origin: the address carries it). */
  document.addEventListener('adc-theme', () => { const frame = monFrame(); if (frame && mon.hello) monSay(frame, {theme: K.theme()}); drawMonitor(); });
  window.addEventListener('resize', () => { const frame = monFrame(); mon.heights = {}; if (frame && mon.hello) monSay(frame, {viewport: monRoom(frame)}); });
  /* The bar's choice: the monitor shows the group and answers with its height. The page keeps its place: scrolled
   * past the monitor's top, it goes back to it, since the new group starts there. */
  /* Read the run again now, without waiting for the next turn. */
  L.tick = () => tick();
  L.release = () => { mon.released = true; drawMonitor(); };
  /* The saved monitor of a run that has ended (figures/live_monitor.html), framed where the live one was, so the
   * run's plots stay on Live session. `query` names the run's data folder (K.runQuery); '' takes it away. The link
   * is a ticket for this dashboard's own copy of the page with the file's snapshot (cli/monitor_proxy.py). */
  let saved = null;
  /* The numbers of a run that has ended, from the snapshot in its saved monitor: the page framed beside them
   * draws the same snapshot, where the last live report can be a trial short. */
  const finals = new Map();
  L.finalFor = (query) => {
    const had = finals.get(query);
    if (had && (had.report || had.asking || Date.now() - had.at < 3000)) return had.report;
    const mine = {report: null, asking: true, at: Date.now()};
    finals.set(query, mine);
    Boot.api(`/api/data/final?${query}`).then((r) => {
      mine.asking = false;
      if (!r || (!r.available && !('frame_drops' in r))) return;
      mine.report = r; draw();
      if (document.querySelector('[data-setup-ended]') && K.rerender) K.rerender(true);
    }, () => { mine.asking = false; });
    return null;
  };
  L.finalReport = () => (saved && (!L.run || L.done) ? L.finalFor(saved.query) : null);
  L.saved = async (query, hasPage) => {
    { const f = monFrame(); if (f) hold(f); }
    if (!query) { saved = null; return; }
    /* A ticket lasts two minutes: when it may have run out it is asked for again, unless this frame loaded the page while it was good. */
    const f = monFrame(), fresh = saved && Date.now() - saved.at < 60000;
    if (saved && saved.query === query && (fresh || (f && saved.frame === f))) { /* The page may have been drawn again: its numbers are put back. */ drawnReport = undefined; draw(); return; }
    const mine = saved = {query, url: '', at: Date.now()};
    L.finalFor(query);
    if (!hasPage) return;
    try {
      const a = await Boot.api(`/api/data/page?${query}&name=${encodeURIComponent('figures/live_monitor.html')}&framed=1`);
      /* Without framed=1 the file's snapshot could not be read: it is not framed, and the key to open it stays. */
      if (saved === mine && a && a.url && /[?&]framed=1$/.test(a.url)) { mine.url = Boot.href(a.url); drawMonitor(); }
    } catch { /* the note and its key to open the page stay */ }
  };
  L.section = (key) => {
    const frame = monFrame(); if (!frame || !mon.hello) return;
    mon.section = key; monApply(frame); monSay(frame, {section: key});
    const bar = frame.closest('[data-mon]').querySelector('[data-monbar]');
    const top = frame.getBoundingClientRect().top + window.scrollY - (bar ? bar.offsetHeight : 0) - 8;
    if (window.scrollY > top) window.scrollTo(0, top);
  };

  const condition = (c) => Object.entries(c || {}).map(([k, v]) => `${k.replace(/_/g, ' ')} ${typeof v === 'number' ? +v.toFixed(3) : v}`).join(', ');
  const statusWord = () => {
    const st = L.detail && L.detail.status;
    if (st === 'running') return L.playing ? 'Running' : 'Paused';
    return {stopping: 'Stopping', completed: 'Completed', failed: 'Failed', stopped: 'Stopped'}[st] || (L.done ? 'Completed' : 'Starting');
  };

  /* A launch without trials: the display a demo is showing, its keys, what it has saved; a movie run's clips. */
  const base = (p) => String(p).split(/[\\/]/).pop();
  const VIEWER = {demo: ['Demo', 'On the rig’s display now'], movie: ['Record movies', 'Recording clips, with no display'], script: ['Script', 'Running the experiment’s own script']};
  L.viewerHtml = (v, detail, done) => {
    const [name, doing] = VIEWER[v.kind] || VIEWER.script, st = detail.status;
    const ended = done ? ({cancelled: 'Stopped from the dashboard', stopped: 'Stopped from the dashboard', killed: 'Killed after it did not stop', failed: 'Failed', completed: 'Ended'}[st] || 'Ended') : '';
    const arts = (detail.artifacts || []).map((a) => String(a.path || a.name || a));
    const shots = arts.filter((n) => /\.(png|jpe?g)$/i.test(n)), clips = arts.filter((n) => /\.(mp4|webm|mov|gif)$/i.test(n));
    const cell = (k, val) => `<div class="readout"><span class="v">${val}</span><span class="k">${k}</span></div>`;
    const sh = v.showing;
    const head = v.kind === 'demo'
      ? cell(done ? 'Last display shown' : 'Display now showing', sh ? `${esc(sh.name)}${sh.count ? ` <span class="of">${sh.index} of ${sh.count}</span>` : ''}` : '<span class="of">Not reported by this alhazen</span>')
      : cell(name, `<span class="of">${done ? ended : doing}</span>`);
    const saved = v.kind === 'movie'
      ? cell('Clips saved', `${clips.length || v.clips.length}`)
      : v.kind === 'demo' ? cell('Screenshots saved', `${shots.length || v.written.length}`) : cell('Files saved', `${arts.length}`);
    const keys = v.keys.length ? `<div class="vkeys"><h4>Keys, on the rig’s keyboard</h4><dl>${v.keys.map((k) => `<div><dt>${esc(k.key)}</dt><dd>${esc(k.does)}</dd></div>`).join('')}</dl></div>` : '';
    const files = (v.kind === 'movie' ? (clips.length ? clips : v.clips.map((c) => c.path)) : shots.length ? shots : v.written).map(base);
    const list = files.length ? `<div class="vkeys"><h4>${v.kind === 'movie' ? 'Clips' : 'Screenshots'}, in Media</h4><ul>${files.map((n) => `<li>${esc(n)}</li>`).join('')}</ul></div>` : '';
    const note = v.kind === 'demo' ? (done ? `${ended}. A demo runs no trials and saves no data.` : 'A demo runs no trials and saves no data. Press S on the rig’s keyboard to save a screenshot; Stop run ends it.')
      : v.kind === 'movie' ? (done ? `${ended}. The clips are in Media.` : 'No trials run. The clips appear in Media as they are written.')
      : (done ? `${ended}. What it printed is in Console.` : 'This script runs no alhazen trials. What it prints is in Console.');
    return `<div class="vrow">${head}${saved}${cell(done ? 'Ran for' : 'Running for', `<span data-live="vtime">${Math.floor(L.t / 60)}:${String(Math.floor(L.t % 60)).padStart(2, '0')}</span>`)}</div>${keys}${list}<p class="cap">${note}</p>`;
  };
  let drawnViewer = null, drawnMedia = null;
  /* How far the session is, in its own counts. A trial ended early (a fixation break, an abort) is served again,
   * so the trials run can pass the number planned: "22 of 20" would read as a fault. With the session's count of
   * completed trials: those done of those planned, and how many were repeated. Without it (an older report):
   * the trials run and the number planned, side by side. */
  const repeats = (rep) => Number.isFinite(rep?.trials) && Number.isFinite(rep?.completed)
    ? Math.max(0, rep.trials - rep.completed) : null;
  L.trialCount = (rep, total) => {
    if (!rep) return {line: 'no trial yet', value: '–', label: 'Trials done'};
    const run = rep.trials || 0, done = rep.completed;
    if (typeof done !== 'number') return {line: `${run} ${run === 1 ? 'trial' : 'trials'}${total ? ` · ${total} planned` : ''}`, value: String(run), label: `Trials${total ? ` · ${total} planned` : ''}`};
    const again = repeats(rep), more = again ? ` · ${again} repeated` : '';
    return {line: `${done}${total ? ` of ${total}` : ''} done${more}`, value: `${done}${total ? ` of ${total}` : ''}`, label: `Trials done${more}`};
  };

  function drawViewer() {
    const d = L.detail, v = d && d.viewer;
    if (!v) return;
    const key = JSON.stringify([v, (d.artifacts || []).length, d.status, L.done]);
    each('viewer', (n) => { if (drawnViewer !== key || !n.dataset.drawn) { n.dataset.drawn = '1'; n.innerHTML = L.viewerHtml(v, d, L.done); } });
    drawnViewer = key;
    set('vtime', `${Math.floor(L.t / 60)}:${String(Math.floor(L.t % 60)).padStart(2, '0')}`);
    /* Screenshots and clips show in Media as they are written, not only after the run. */
    const m = (d.artifacts || []).length;
    if (L.media && !L.done && m !== drawnMedia) { drawnMedia = m; html('media', L.media(d)); }
  }

  function draw() {
    if (!L.root) return;
    drawViewer();
    const final = L.finalReport(), tr = L.view, rep = final?.available ? final : L.report?.available ? L.report : null, done = rep ? rep.trials || 0 : 0;
    /* An older monitor does not say that it is ending; the session's report does. */
    if (L.report && ['complete', 'stopped', 'failed', 'cancelled', 'stopping'].includes(L.report.status)) mon.released = true;
    drawMonitor();
    /* The session's own word on its devices, where it sends one; else the rig config's view stays (K.drawDevices). */
    L.root.querySelectorAll('[data-rig-devices="compact"]').forEach((n) => {
      const told = rep && Array.isArray(rep.devices) && window.DeviceView ? rep.devices : null;
      if (!told) { if (n.dataset.live) { delete n.dataset.live; K.drawDevices(L.root); } return; }
      n.dataset.live = '1';
      window.DeviceView.render(n, told, {compact: true, stale: !!rep.stale && !['complete', 'stopped', 'failed', 'cancelled'].includes(rep.status)});
    });
    const count = L.trialCount(rep, L.total);
    set('trials', count.line); set('trials-n', count.value); set('trials-k', count.label);
    set('elapsed', L.t.toFixed(1) + ' s');
    set('state', statusWord());
    const key = tr ? `${tr.trial_index}:${tr.attempt}:${tr.result ? tr.result.line : ''}` : '';
    if (key !== drawnKey) {
      drawnKey = key;
      set('condition', tr ? condition(tr.condition) || '–' : '–');
      set('result', tr ? (tr.result ? tr.result.line : 'in progress') : '–');
    }
    if (rep !== drawnReport) {
      drawnReport = rep;
      const ok = rep?.success, label = ok ? `Correct (${ok.success} of ${ok.of} completed trials)` : 'Correct (completed trials)';
      set('done', done); set('correct', ok ? `${ok.success} / ${ok.of}` : '0 / 0'); set('correct-k', label);
      /* The session's proportion correct, as the original Live session drew it beside the monitor. */
      const dial = L.root.querySelector('[data-live-dial]');
      if (dial) { const f = ok && ok.of ? ok.success / ok.of : 0, html = K.dial({fraction: f, value: ok && ok.of ? Math.round(100 * f) + '%' : '–', label, size: 96}); if (dial.dataset.key !== html) { dial.dataset.key = html; dial.innerHTML = html; } }
      set('breaks', repeats(rep) ?? '–'); set('reward', rep && rep.reward != null ? rep.reward : '–');
      set('rt', rep && rep.rt && rep.rt.median != null ? Math.round(rep.rt.median) + ' ms' : '–');
      set('outcomes', rep && rep.outcomes.length ? rep.outcomes.map((o) => `${o.name} ${o.count}`).join(' · ') : 'No trial finished yet');
      html('phasestrip', rep && rep.last_trial && rep.last_trial.events && rep.last_trial.events.length ? phaseStrip(rep.last_trial) : '<li class="none">No trial has finished yet.</li>');
    }
    set('drops', (L.run && !L.done ? rep : final)?.frame_drops ?? '–');
    const log = L.detail ? (L.detail.log || '') + '\0' + JSON.stringify(L.detail.stop || null) : '';
    if (log !== drawnLog) {
      drawnLog = log;
      each('console', (c) => { const stick = c.scrollTop + c.clientHeight >= c.scrollHeight - 8; c.innerHTML = window.K.consoleHtml(L.detail, c.dataset.tail ? Number(c.dataset.tail) : 0); if (stick) c.scrollTop = c.scrollHeight; });
    }
    const f = L.detail && L.detail.failure;
    const warn = f ? `<div class="banner bad"><span class="lamp bad" aria-hidden="true"></span><div><b>${esc(f.heading || 'The session failed')}.</b>${f.reason ? ' ' + esc(f.reason) : ''}</div></div>`
      : L.problem ? `<div class="banner warn"><span class="lamp warn" aria-hidden="true"></span><div><b>The live monitor is not answering.</b> ${esc(L.problem)} The session goes on; the console below is current.</div></div>`
      : rep && rep.stale && !L.done ? '<div class="banner warn"><span class="lamp warn" aria-hidden="true"></span><div><b>Showing the last report kept.</b> The live monitor has not answered since.</div></div>'
      : '<div class="banner ok"><span class="lamp live" aria-hidden="true"></span><div>Nothing needs attention.</div></div>';
    /* On Live session a warning that comes and goes with a report (the monitor late to answer) is shown in the
     * column beside the monitor, where it takes no room from it: above the monitor it pushed the plots down
     * for as long as it showed. Only a failure, which ends the run, is said above it. */
    const beside = !!L.root.querySelector('[data-live="warn"][data-only]');
    const put = (n, h) => { if (n.dataset.key !== h) { n.dataset.key = h; n.innerHTML = h; } };
    each('warn', (n) => put(n, n.dataset.only && !f ? '' : warn));
    each('lag', (n) => put(n, beside && !f && (L.problem || (rep && rep.stale && !L.done)) ? warn : ''));
  }

  async function fast(mine) {
    const f = await Boot.api(`/api/runs/${L.run}/monitor?trial=${seq.trial}&gaze=${seq.gaze}&state=${seq.state}`);
    if (mine !== gen) return;
    L.streams = f.streams || L.streams;
    if (f.trial) {
      seq.trial = f.trial.seq;
      const v = f.trial.view;
      L.view = v;
    }
    if (f.gaze) seq.gaze = f.gaze.seq;
    if (f.trial_state) { seq.state = f.trial_state.seq; L.phase = f.trial_state; }
  }
  async function slow(mine) {
    const [detail, report] = await Promise.all([Boot.api(`/api/runs/${L.run}`), Boot.api(`/api/runs/${L.run}/live`)]);
    if (mine !== gen) return;
    L.detail = detail; L.report = report; L.problem = report.problem && ['running'].includes(detail.status) && detail.monitor ? report.problem : '';
    if (detail.started) started = new Date(detail.started).getTime();
    if (!['running', 'stopping'].includes(detail.status)) {
      L.done = true; L.playing = false; L.t = detail.finished ? (new Date(detail.finished) - started) / 1000 : L.t;
      clearInterval(timer); timer = 0; draw();
      const cb = L.onDone; L.onDone = null; if (cb) cb(detail);
    }
  }
  async function tick() {
    if (busy || !L.run) return;
    busy = true; const mine = gen;
    try {
      if (performance.now() - lastSlow >= SLOW_MS || !L.detail) { lastSlow = performance.now(); await slow(mine); }
      if (mine === gen && !L.done && L.playing) await fast(mine);
    } catch (e) { if (mine === gen) L.problem = e.message; }
    busy = false;
    if (mine !== gen) return;
    if (!L.done) L.t = Math.max(0, (Date.now() - started) / 1000);
    if (L.playing || L.done) draw(); else { set('elapsed', L.t.toFixed(1) + ' s'); set('state', statusWord()); }
  }
  const reset = () => { drawnMedia = null; seq = {trial: 0, gaze: 0, state: 0}; drawnKey = '\0'; drawnReport = undefined; drawnLog = null; };
  L.start = (root, opts = {}) => {
    const same = opts.run === L.run && !L.done && timer;
    L.root = root; L.onDone = opts.onDone; L.media = opts.media || null; if (opts.total != null) L.total = opts.total;
    drawnViewer = null; drawnMedia = null; drawnKey = '\0'; drawnReport = undefined; drawnLog = null;
    if (same) { draw(); return; }
    gen++; clearInterval(timer); reset(); busy = false; mon.released = false;
    Object.assign(L, {run: opts.run, detail: null, report: null, view: null, phase: null, problem: '', done: false, playing: true, t: 0});
    started = opts.started ? new Date(opts.started).getTime() : Date.now();
    draw(); timer = setInterval(tick, FAST_MS); tick();
  };
  L.toggle = () => { if (L.done) return false; L.playing = !L.playing; draw(); return L.playing; };
  L.stop = () => { gen++; clearInterval(timer); timer = 0; L.playing = false; L.run = null; };
  /* Another experiment was opened: nothing of the old one's run, its monitor or its saved page is kept. */
  K.onOpen.push(() => {
    L.stop(); reset(); busy = false; saved = null; room = null; finals.clear(); drawnViewer = null;
    clearTimeout(mon.wait);
    mon = {src: '', origin: '', hello: false, legacy: false, heights: {}, section: 'all', sections: [], bar: '', wait: 0};
    Object.assign(L, {t: 0, done: false, total: 0, duration: 0, detail: null, report: null, view: null, phase: null, problem: '', onDone: null, media: null, streams: null});
  });
  /* A finished launch: its kept report and its console, read once. */
  L.final = async (root, opts = {}) => {
    const same = opts.run === L.run && L.done;
    L.root = root; drawnViewer = null; drawnKey = '\0'; drawnReport = undefined; drawnLog = null;
    if (same) { draw(); return; }
    gen++; clearInterval(timer); timer = 0; reset(); const mine = gen;
    Object.assign(L, {run: opts.run, detail: null, report: null, view: null, phase: null, problem: '', done: true, playing: false, t: 0});
    draw();
    if (!opts.run) return;
    try {
      const [detail, report] = await Promise.all([Boot.api(`/api/runs/${opts.run}`), Boot.api(`/api/runs/${opts.run}/live`)]);
      if (mine !== gen) return;
      L.detail = detail; L.report = report;
      L.t = detail.started && detail.finished ? (new Date(detail.finished) - new Date(detail.started)) / 1000 : 0;
    } catch (e) { if (mine === gen) L.problem = e.message; }
    if (mine === gen) draw();
  };
})();
