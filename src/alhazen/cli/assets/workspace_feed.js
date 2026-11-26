/* Live replay: plays the recording captured from the real Simulate session
 * (fixtures/live_recording.json) at its own pace. Any element carrying
 * data-live="<name>" is kept up to date, so each concept lays the live view
 * out its own way. window.Live.start(root, {onDone}) / stop() / toggle(). */
(function () {
  'use strict';
  const rec = window.FX.live_recording, K = window.K, esc = K.esc;
  const trials = rec.trials, N = trials.length, gaze = rec.gaze, snaps = rec.snapshots;
  const T_END = gaze[gaze.length - 1][1] + 0.6;
  const ends = trials.map((t, i) => (i + 1 < N ? trials[i + 1].t - 0.1 : T_END - 0.3));
  const scr = trials[0].screen, W = scr.width_dva, H = scr.height_dva;
  const L = (window.Live = {t: 0, playing: false, done: false, root: null, total: N, duration: T_END});
  let raf = 0, last = 0, lastKey = '', lastCount = -1, gi = 0;

  const snapFor = (n) => { let s = null; for (const x of snaps) if (x.trials <= n) s = x; return s; };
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
  const set = (name, v) => L.root.querySelectorAll(`[data-live="${name}"]`).forEach((n) => { if (n.textContent !== String(v)) n.textContent = v; });
  const html = (name, v) => L.root.querySelectorAll(`[data-live="${name}"]`).forEach((n) => { n.innerHTML = v; });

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
    const bars = ev.slice(0, -1).map((e, i) => { const d = ev[i + 1].ms - e.ms; return d > 0 ? `<span style="flex:${d} 0 0" title="${esc(e.event)} ${d} ms"></span>` : ''; }).join('');
    const rows = ev.map((e) => `<tr><td>${esc(e.event)}</td><td class="num">${e.ms} ms</td></tr>`).join('');
    return `<div class="phases" role="img" aria-label="Phase timings of trial ${lt.index}, ${tot} ms">${bars}</div><div class="tablewrap"><table class="tbl"><caption class="sr">Events of trial ${lt.index}</caption><tbody>${rows}</tbody></table></div>`;
  }

  function draw() {
    const t = L.t;
    let ti = 0; while (ti + 1 < N && trials[ti + 1].t <= t) ti++;
    const tr = trials[ti], done = ends.filter((e) => e <= t).length, snap = snapFor(done);
    while (gi < gaze.length && gaze[gi][1] <= t) gi++;
    const cur = []; for (let i = gi - 1; i >= 0 && gaze[i][0] === tr.trial_index && cur.length < 40; i--) cur.push(gaze[i]);
    const g = cur[0];
    const key = tr.trial_index + ':' + (done > ti ? 'r' : 'p');
    L.root.querySelectorAll('[data-live="stage"]').forEach((st) => {
      let svg = st.querySelector('svg');
      if (!svg) { st.innerHTML = `<svg viewBox="0 0 ${W.toFixed(2)} ${H.toFixed(2)}" preserveAspectRatio="xMidYMid meet" role="img" aria-label="Trial view: stimulus layout and gaze"><g data-s></g><polyline data-trail fill="none" stroke="#3ccf7e" stroke-width=".1" stroke-linejoin="round" opacity=".7"/><circle data-dot r=".35" fill="#3ccf7e"/></svg><span class="badge" data-b></span><span class="cap" data-c></span>`; svg = st.querySelector('svg'); st.dataset.key = ''; }
      if (st.dataset.key !== key) { st.dataset.key = key; svg.querySelector('[data-s]').innerHTML = shapes(tr); const lab = tr.shapes.find((s) => s.kind === 'label'); st.querySelector('[data-c]').textContent = lab ? lab.text : ''; st.querySelector('[data-b]').textContent = `trial ${tr.trial_index} · attempt ${tr.attempt}`; }
      svg.querySelector('[data-trail]').setAttribute('points', cur.map((p) => `${sx(p[2])},${sy(p[3])}`).join(' '));
      const dot = svg.querySelector('[data-dot]'); if (g) { dot.setAttribute('cx', sx(g[2])); dot.setAttribute('cy', sy(g[3])); dot.style.display = ''; } else dot.style.display = 'none';
    });
    set('trial', Math.min(N, ti + 1)); set('of', N); set('elapsed', t.toFixed(1) + ' s');
    set('gaze', g ? `${g[2].toFixed(1)}°, ${g[3].toFixed(1)}°` : '–');
    L.root.querySelectorAll('[data-live="bar"]').forEach((b) => { b.style.width = ((done / N) * 100).toFixed(1) + '%'; });
    const drops = rec.dropped_frames.filter((d) => d[1] <= t);
    set('drops', drops.length);
    if (key !== lastKey || done !== lastCount) {
      lastKey = key; lastCount = done;
      const others = snap ? snap.outcomes.filter((o) => o.label !== 'CORRECT').reduce((a, o) => a + o.count, 0) : 0;
      set('done', done); set('correct', snap ? `${snap.success.success} / ${snap.success.of}` : '0 / 0');
      set('breaks', others); set('reward', snap ? snap.reward : '0.00 s');
      set('rt', snap && snap.rt ? Math.round(snap.rt.median) + ' ms' : '–');
      set('condition', `coherence ${tr.condition.coherence}, direction ${tr.condition.direction_sign > 0 ? 'up' : 'down'}`);
      set('result', tr.result && done > ti ? tr.result.line : 'in progress');
      set('outcomes', snap ? snap.outcomes.map((o) => `${o.name} ${o.count}`).join(' · ') : 'No trial finished yet');
      if (snap) { html('conditions', chartConditions(snap.conditions)); if (snap.rt) html('rtchart', chartRt(snap.rt)); html('phases', phases(snap.last_trial)); set('phase-title', `Trial ${snap.last_trial.index}`); }
      const lines = rec.console.concat(trials.slice(0, done).map((x) => `trial ${x.trial_index}: ${x.result ? x.result.line : 'ended'}`));
      L.root.querySelectorAll('[data-live="console"]').forEach((c) => { c.innerHTML = lines.slice(c.dataset.tail ? -Number(c.dataset.tail) : 0).map((l) => `<div>${esc(l)}</div>`).join(''); c.scrollTop = c.scrollHeight; });
      const warn = drops.length ? `<div class="banner warn"><span class="lamp warn" aria-hidden="true"></span><div><b>${drops.length} dropped frame${drops.length > 1 ? 's' : ''}</b> so far, the last in trial ${drops[drops.length - 1][0]} (${drops[drops.length - 1][2]} ms instead of 6.1 ms). The trial is marked, the session goes on.</div></div>` : `<div class="banner ok"><span class="lamp live" aria-hidden="true"></span><div>Nothing needs attention.</div></div>`;
      html('warn', warn);
    }
    set('state', L.done ? 'Completed' : L.playing ? 'Running' : 'Paused');
  }
  function tick(now) {
    if (!L.playing) return;
    L.t += Math.min(0.1, (now - last) / 1000) * (L.speed || 1); last = now;
    if (L.t >= T_END) { L.t = T_END; L.playing = false; L.done = true; draw(); if (L.onDone) L.onDone(); return; }
    draw(); raf = requestAnimationFrame(tick);
  }
  L.start = (root, opts = {}) => {
    cancelAnimationFrame(raf); L.root = root; L.onDone = opts.onDone; L.speed = opts.speed || 1;
    if (opts.restart || L.done) { L.t = 0; L.done = false; }
    if (opts.at != null) L.t = opts.at;
    gi = 0; lastKey = ''; lastCount = -1; L.playing = !opts.paused; last = performance.now(); draw();
    if (L.playing) raf = requestAnimationFrame(tick);
  };
  L.toggle = () => { if (L.done) return; L.playing = !L.playing; last = performance.now(); draw(); if (L.playing) raf = requestAnimationFrame(tick); return L.playing; };
  L.stop = () => { cancelAnimationFrame(raf); L.playing = false; };
  L.final = (root) => { L.stop(); L.root = root; L.t = T_END; L.done = true; gi = 0; lastKey = ''; lastCount = -1; draw(); };
})();
