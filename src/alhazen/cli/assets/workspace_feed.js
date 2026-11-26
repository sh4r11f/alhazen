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
  const FAST_MS = 250, SLOW_MS = 1000, TRAIL = 40;
  let timer = 0, lastSlow = 0, busy = false, gen = 0, started = 0;
  let seq = {trial: 0, gaze: 0, state: 0}, trail = [], drawnKey = '', drawnReport = null, drawnLog = null;
  let W = 40, H = 22.5;

  const sx = (x) => (x + W / 2).toFixed(2), sy = (y) => (H / 2 - y).toFixed(2);
  function shapes(tr) {
    return tr.shapes.map((s) => {
      if (s.kind === 'circle') {
        const st = s.role === 'stimulus' ? 'fill="#ff4d3d"' : s.role === 'region' ? 'fill="none" stroke="#8f8c84" stroke-width=".06" stroke-dasharray=".3 .3"' : 'fill="none" stroke="#e9e7e1" stroke-width=".08"';
        return `<circle cx="${sx(s.center[0])}" cy="${sy(s.center[1])}" r="${s.radius}" ${st}><title>${esc(s.name)}</title></circle>`;
      }
      if (s.kind === 'line') return `<line x1="${sx(s.start[0])}" y1="${sy(s.start[1])}" x2="${sx(s.end[0])}" y2="${sy(s.end[1])}" stroke="#e9e7e1" stroke-width=".14" stroke-linecap="round"><title>${esc(s.name)}</title></line>`;
      return '';
    }).join('');
  }
  const each = (name, fn) => { if (L.root) L.root.querySelectorAll(`[data-live="${name}"]`).forEach(fn); };
  const set = (name, v) => each(name, (n) => { if (n.textContent !== String(v)) n.textContent = v; });
  const html = (name, v) => each(name, (n) => { n.innerHTML = v; });

  function chartConditions(c) {
    const labels = [...new Set(c.groups.map((g) => g.label))].sort((a, b) => a - b), w = 320, h = 150, x0 = 38, y0 = 118;
    const vals = c.groups.map((g) => g.mean), lo = Math.min(0, ...vals), hi = Math.max(1, ...vals);
    const X = (i) => x0 + 24 + i * ((w - x0 - 40) / Math.max(1, labels.length - 1)), Y = (v) => y0 - ((v - lo) / (hi - lo)) * 96;
    const pts = c.groups.map((g) => `<circle class="${g.series === '1' ? 's1' : 's2'}" cx="${X(labels.indexOf(g.label)) + (g.series === '1' ? 5 : -5)}" cy="${Y(g.mean).toFixed(1)}" r="4.5"><title>coherence ${g.label}, direction ${g.series}: ${g.mean.toFixed(2)}°, n ${g.n}</title></circle>`).join('');
    return `<svg class="chart" viewBox="0 0 ${w} ${h}" width="100%" role="img" aria-label="${esc(c.title)}"><line class="ax" x1="${x0}" y1="${Y(0)}" x2="${w - 6}" y2="${Y(0)}"/><line class="ax" x1="${x0}" y1="18" x2="${x0}" y2="${y0}"/><text x="${x0 - 6}" y="${Y(hi) + 4}" text-anchor="end">${hi.toFixed(1)}</text><text x="${x0 - 6}" y="${Y(0) + 4}" text-anchor="end">0</text>${labels.map((l, i) => `<text x="${X(i)}" y="${y0 + 16}" text-anchor="middle">${l}</text>`).join('')}${pts}<text x="${w - 6}" y="${h - 2}" text-anchor="end">coherence</text></svg>`;
  }
  function chartRt(rt) {
    const w = 320, h = 130, x0 = 30, y0 = 100, mx = Math.max(...rt.bins.map((b) => b.count)), bw = (w - x0 - 8) / rt.bins.length;
    return `<svg class="chart" viewBox="0 0 ${w} ${h}" width="100%" role="img" aria-label="Reaction time histogram, median ${Math.round(rt.median)} ms"><line class="ax" x1="${x0}" y1="${y0}" x2="${w - 6}" y2="${y0}"/>${rt.bins.map((b, i) => `<rect class="bar" x="${(x0 + i * bw + 1).toFixed(1)}" y="${(y0 - (b.count / mx) * 78).toFixed(1)}" width="${(bw - 2).toFixed(1)}" height="${((b.count / mx) * 78).toFixed(1)}"><title>${b.x0}–${b.x1} ms: ${b.count}</title></rect>`).join('')}<text x="${x0}" y="${y0 + 16}">${rt.bins[0].x0}</text><text x="${w - 6}" y="${y0 + 16}" text-anchor="end">${rt.bins[rt.bins.length - 1].x1} ms</text></svg>`;
  }
  function phases(lt) {
    const ev = lt.events, tot = ev[ev.length - 1].ms || 1;
    const bars = ev.slice(0, -1).map((e, i) => { const d = ev[i + 1].ms - e.ms; return d > 0 ? `<span data-grow="${d}" title="${esc(e.event)} ${d} ms"></span>` : ''; }).join('');
    const rows = ev.map((e) => `<tr><td>${esc(e.event)}</td><td class="num">${e.ms} ms</td></tr>`).join('');
    return `<div class="phases" role="img" aria-label="Phase timings of trial ${lt.index}, ${tot} ms">${bars}</div><div class="tablewrap"><table class="tbl"><caption class="sr">Events of trial ${lt.index}</caption><tbody>${rows}</tbody></table></div>`;
  }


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
    const tr = L.view, rep = L.report && L.report.available ? L.report : null, done = rep ? rep.trials || 0 : 0;
    const g = trail[trail.length - 1];
    each('stage', (st) => {
      let svg = st.querySelector('svg');
      if (!tr) { if (!st.dataset.key) { st.dataset.key = 'none'; st.innerHTML = `<span class="cap">${L.done ? 'The session has ended; the trial view is drawn while it runs.' : 'Waiting for the first trial…'}</span>`; } return; }
      if (!svg) { st.innerHTML = `<svg viewBox="0 0 ${W.toFixed(2)} ${H.toFixed(2)}" preserveAspectRatio="xMidYMid meet" role="img" aria-label="Trial view: stimulus layout and gaze"><g data-s></g><polyline data-trail fill="none" stroke="#3ccf7e" stroke-width=".1" stroke-linejoin="round" opacity=".7"/><circle data-dot r=".35" fill="#3ccf7e"/></svg><span class="badge" data-b></span><span class="cap" data-c></span>`; svg = st.querySelector('svg'); st.dataset.key = ''; }
      const key = `${tr.trial_index}:${tr.attempt}:${tr.result ? 'r' : 'p'}`;
      if (st.dataset.key !== key) { st.dataset.key = key; svg.setAttribute('viewBox', `0 0 ${W.toFixed(2)} ${H.toFixed(2)}`); svg.querySelector('[data-s]').innerHTML = shapes(tr); const lab = tr.shapes.find((s) => s.kind === 'label'); st.querySelector('[data-c]').textContent = lab ? lab.text : ''; st.querySelector('[data-b]').textContent = `trial ${tr.trial_index} · attempt ${tr.attempt}`; }
      svg.querySelector('[data-trail]').setAttribute('points', trail.map((p) => `${sx(p[2])},${sy(p[3])}`).join(' '));
      const dot = svg.querySelector('[data-dot]'); if (g) { dot.setAttribute('cx', sx(g[2])); dot.setAttribute('cy', sy(g[3])); dot.style.display = ''; } else dot.style.display = 'none';
    });
    const now = tr ? tr.trial_index : done;
    set('trial', now || '–'); set('of', L.total || '');
    if (L.root) L.root.querySelectorAll('[data-live-of]').forEach((n) => { n.hidden = !L.total; });
    set('elapsed', L.t.toFixed(1) + ' s');
    set('gaze', g ? `${g[2].toFixed(1)}°, ${g[3].toFixed(1)}°` : '–');
    each('bar', (b) => { b.style.width = (L.done && !L.total ? 100 : L.total ? Math.min(100, (done / L.total) * 100) : 0).toFixed(1) + '%'; });
    set('state', statusWord());
    const key = tr ? `${tr.trial_index}:${tr.attempt}:${tr.result ? tr.result.line : ''}` : '';
    if (key !== drawnKey) {
      drawnKey = key;
      set('condition', tr ? condition(tr.condition) || '–' : '–');
      set('result', tr ? (tr.result ? tr.result.line : 'in progress') : '–');
    }
    if (rep !== drawnReport) {
      drawnReport = rep;
      const others = rep && rep.success ? Math.max(0, rep.success.of - rep.success.success) : 0;
      set('done', done); set('correct', rep && rep.success ? `${rep.success.success} / ${rep.success.of}` : '0 / 0');
      set('breaks', rep ? others : '–'); set('reward', rep && rep.reward != null ? rep.reward : '–');
      set('drops', '–');
      set('rt', rep && rep.rt && rep.rt.median != null ? Math.round(rep.rt.median) + ' ms' : '–');
      set('outcomes', rep && rep.outcomes.length ? rep.outcomes.map((o) => `${o.name} ${o.count}`).join(' · ') : 'No trial finished yet');
      set('conditions-title', rep && rep.conditions ? rep.conditions.title : 'Conditions');
      html('conditions', rep && rep.conditions && rep.conditions.groups.length ? chartConditions(rep.conditions) : '<p class="small muted">The task has no grouped panel, or no trial has finished yet.</p>');
      html('rtchart', rep && rep.rt && rep.rt.bins && rep.rt.bins.length ? chartRt(rep.rt) : '');
      if (rep && rep.last_trial && rep.last_trial.events && rep.last_trial.events.length) { html('phases', phases(rep.last_trial)); set('phase-title', `Trial ${rep.last_trial.index}`); L.root.querySelectorAll('[data-grow]').forEach((n) => { n.style.flex = `${n.dataset.grow} 0 0`; }); }
      else html('phases', '<p class="small muted">No trial has finished yet.</p>');
    }
    const log = L.detail ? L.detail.log || '' : '';
    if (log !== drawnLog) {
      drawnLog = log;
      const lines = log.split('\n');
      each('console', (c) => { const stick = c.scrollTop + c.clientHeight >= c.scrollHeight - 8; c.innerHTML = lines.slice(c.dataset.tail ? -Number(c.dataset.tail) : 0).map((l) => `<div>${esc(l)}</div>`).join(''); if (stick) c.scrollTop = c.scrollHeight; });
    }
    const f = L.detail && L.detail.failure;
    const warn = f ? `<div class="banner bad"><span class="lamp bad" aria-hidden="true"></span><div><b>${esc(f.heading || 'The session failed')}.</b>${f.reason ? ' ' + esc(f.reason) : ''}</div></div>`
      : L.problem ? `<div class="banner warn"><span class="lamp warn" aria-hidden="true"></span><div><b>The live monitor is not answering.</b> ${esc(L.problem)} The session goes on; the console below is current.</div></div>`
      : rep && rep.stale && !L.done ? '<div class="banner warn"><span class="lamp warn" aria-hidden="true"></span><div><b>Showing the last report kept.</b> The live monitor has not answered since.</div></div>'
      : '<div class="banner ok"><span class="lamp live" aria-hidden="true"></span><div>Nothing needs attention.</div></div>';
    each('warn', (n) => { if (n.dataset.key !== warn) { n.dataset.key = warn; n.innerHTML = warn; } });
  }

  async function fast(mine) {
    const f = await Boot.api(`/api/runs/${L.run}/monitor?trial=${seq.trial}&gaze=${seq.gaze}&state=${seq.state}`);
    if (mine !== gen) return;
    L.streams = f.streams || L.streams;
    if (f.trial) {
      seq.trial = f.trial.seq;
      const v = f.trial.view;
      if (!L.view || v.trial_index !== L.view.trial_index || v.attempt !== L.view.attempt) trail = [];
      L.view = v;
      if (v.screen) { W = v.screen.width_dva; H = v.screen.height_dva; }
    }
    if (f.gaze) { seq.gaze = f.gaze.seq; for (const s of f.gaze.samples) if (!L.view || s[0] === L.view.trial_index) trail.push(s); if (trail.length > TRAIL) trail = trail.slice(-TRAIL); }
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
  const reset = () => { drawnMedia = null; seq = {trial: 0, gaze: 0, state: 0}; trail = []; drawnKey = '\0'; drawnReport = undefined; drawnLog = null; };
  L.start = (root, opts = {}) => {
    const same = opts.run === L.run && !L.done && timer;
    L.root = root; L.onDone = opts.onDone; L.media = opts.media || null; if (opts.total != null) L.total = opts.total;
    drawnViewer = null; drawnMedia = null; drawnKey = '\0'; drawnReport = undefined; drawnLog = null;
    if (same) { draw(); return; }
    gen++; clearInterval(timer); reset(); busy = false;
    Object.assign(L, {run: opts.run, detail: null, report: null, view: null, phase: null, problem: '', done: false, playing: true, t: 0});
    started = opts.started ? new Date(opts.started).getTime() : Date.now();
    draw(); timer = setInterval(tick, FAST_MS); tick();
  };
  L.toggle = () => { if (L.done) return false; L.playing = !L.playing; draw(); return L.playing; };
  L.stop = () => { gen++; clearInterval(timer); timer = 0; L.playing = false; L.run = null; };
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
