/* Alhazen experiment workspace — Live session and Results (Rams + Signal).
 *
 * workspace.js owns the pages, the polling and the selected run; this module
 * draws what is particular to two of them, into containers it is handed:
 *
 *   WorkspaceLive.renderLive(ctx)    Live session's right column (#live-side),
 *                                    the last trial's events (#live-phases),
 *                                    from GET /api/runs/<id>/live
 *   WorkspaceLive.renderResults(ctx) Results (#results-body, #results-actions)
 *                                    for the run's session folder, from
 *                                    /api/manage/history and /api/data/*
 *   WorkspaceLive.hideResults()      Results was left: drop late answers
 *   WorkspaceLive.dial(...)          the Rams dial, an SVG element
 *   pure helpers (no DOM), exported for tests/js/workspace_live.test.mjs:
 *     clock, eventName, outcomeTone, conditionGrid, trialStats, median,
 *     figureTitle, figures
 *
 * Rule: nothing is drawn from a guess. A session's live monitor reports what
 * it reports (alhazen.cli.workspace_live.summarize); a saved session holds
 * the files it holds. An element whose value is not there is left out, and
 * the page says plainly what is missing when everything is.
 *
 * ctx (from workspace.js): {project, run, api, token, node, link, navigate,
 * label, title, date, rigParts}. Text is set with textContent only: run
 * records, console lines and CSV cells all come from files on disk.
 */
'use strict';

const WorkspaceLive = (() => {
  const SVG = 'http://www.w3.org/2000/svg';

  /* ---------------------------------------------------------------- */
  /* Pure helpers                                                      */
  /* ---------------------------------------------------------------- */

  /** "mm:ss" (or "h:mm:ss") of `seconds`; '' for a value that is not one. */
  function clock(seconds) {
    if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds < 0) return '';
    const s = Math.floor(seconds);
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const pad = (n) => String(n).padStart(2, '0');
    return h ? `${h}:${pad(m)}:${pad(s % 60)}` : `${pad(m)}:${pad(s % 60)}`;
  }

  /** An event's name as words: "FIX_ACQUIRED" → "Fix acquired". */
  function eventName(name) {
    const words = String(name || '').replace(/_/g, ' ').trim().toLowerCase();
    return words ? words[0].toUpperCase() + words.slice(1) : '';
  }

  /** How an outcome reads in the display: 'good' for one that is a success
   *  by its name, 'warn' for an abort, a break or a failure, '' otherwise.
   *  The words carry the meaning; the colour only repeats it. */
  function outcomeTone(label) {
    const text = String(label || '');
    if (/^(correct|success|hit|rewarded)/i.test(text)) return 'good';
    if (/(abort|break|broke|fail|lost|error|fault|timeout|no_?response|miss)/i.test(text)) {
      return 'warn';
    }
    return '';
  }

  /** The trials per condition, from a grouped-mean panel's groups: the
   *  condition labels (columns, numeric order when all are numbers), the
   *  series (rows) and each cell's n (null where there is no group). */
  function conditionGrid(conditions) {
    const groups = (conditions && conditions.groups) || [];
    if (!groups.length) return null;
    const columns = [...new Set(groups.map((g) => g.label))];
    if (columns.every((c) => c !== '' && !Number.isNaN(Number(c)))) {
      columns.sort((a, b) => Number(a) - Number(b));
    }
    const rows = [...new Set(groups.map((g) => g.series))];
    const cells = rows.map((series) => columns.map((label) => {
      const g = groups.find((x) => x.series === series && x.label === label);
      return g && typeof g.n === 'number' ? g.n : null;
    }));
    return {columns, rows, cells};
  }

  /** The median of the finite numbers in `values`; null when none. */
  function median(values) {
    const xs = values.filter((v) => typeof v === 'number' && Number.isFinite(v))
      .sort((a, b) => a - b);
    if (!xs.length) return null;
    const mid = Math.floor(xs.length / 2);
    return xs.length % 2 ? xs[mid] : (xs[mid - 1] + xs[mid]) / 2;
  }

  /** The q-th quantile (0..1) of finite numbers, linear between ranks. */
  function quantile(values, q) {
    const xs = values.filter((v) => typeof v === 'number' && Number.isFinite(v))
      .sort((a, b) => a - b);
    if (!xs.length) return null;
    const at = (xs.length - 1) * q;
    const lo = Math.floor(at);
    const hi = Math.ceil(at);
    return xs[lo] + (xs[hi] - xs[lo]) * (at - lo);
  }

  /** What a session's trials file says, by its columns (each part only when
   *  the file has the column): the trials, the outcomes, the share counted a
   *  success, the reaction time in ms (median and quartiles) and the share
   *  rewarded. `table` is GET /api/data/table's answer. */
  function trialStats(table) {
    const columns = (table && table.columns) || [];
    const rows = (table && table.rows) || [];
    const col = (name) => columns.indexOf(name);
    const truth = (v) => String(v).toLowerCase() === 'true';
    const out = {trials: rows.length, outcomes: [], success: null, rt: null, rewarded: null,
      completed: null};
    if (col('outcome') >= 0) {
      const counts = new Map();
      for (const r of rows) {
        const o = r[col('outcome')];
        if (o) counts.set(o, (counts.get(o) || 0) + 1);
      }
      out.outcomes = [...counts].map(([label, count]) => ({label, name: eventName(label), count}));
    }
    if (col('success') >= 0) {
      const judged = rows.filter((r) => ['true', 'false'].includes(String(r[col('success')])
        .toLowerCase()));
      if (judged.length) {
        out.success = {success: judged.filter((r) => truth(r[col('success')])).length,
          of: judged.length};
      }
    }
    if (col('rt_ms') >= 0) {
      const rts = rows.map((r) => Number.parseFloat(r[col('rt_ms')]))
        .filter((v) => Number.isFinite(v));
      if (rts.length) {
        out.rt = {median: median(rts), q1: quantile(rts, 0.25), q3: quantile(rts, 0.75),
          max: Math.max(...rts), n: rts.length};
      }
    }
    if (col('completed') >= 0) {
      out.completed = {completed: rows.filter((r) => truth(r[col('completed')])).length};
    }
    if (col('rewarded') >= 0) {
      const judged = rows.filter((r) => ['true', 'false'].includes(String(r[col('rewarded')])
        .toLowerCase()));
      if (judged.length) {
        out.rewarded = {rewarded: judged.filter((r) => truth(r[col('rewarded')])).length,
          of: judged.length};
      }
    }
    return out;
  }

  /** "figures/eye_tracker.png" → "Eye tracker". */
  function figureTitle(path) {
    const stem = String(path).split('/').pop().replace(/\.[^.]+$/, '');
    return eventName(stem.replace(/-/g, '_'));
  }

  /** A session's figures to show: one image per figure (PNG over SVG, and
   *  never both), with the text file beside it when the session wrote one. */
  function figures(run) {
    const images = (run && run.images) || [];
    const names = new Set(((run && run.files) || []).map((f) => f.name));
    const byStem = new Map();
    for (const path of images) {
      const stem = path.replace(/\.[^.]+$/, '');
      const ext = path.slice(stem.length + 1).toLowerCase();
      const had = byStem.get(stem);
      if (!had || (ext === 'png' && !had.path.toLowerCase().endsWith('.png'))) {
        byStem.set(stem, {path, title: figureTitle(path),
          text: names.has(`${stem}.txt`) ? `${stem}.txt` : null});
      }
    }
    return [...byStem.values()];
  }

  /* ---------------------------------------------------------------- */
  /* Drawing helpers                                                   */
  /* ---------------------------------------------------------------- */

  function svg(tag, attributes = {}) {
    const el = document.createElementNS(SVG, tag);
    for (const [k, v] of Object.entries(attributes)) el.setAttribute(k, String(v));
    return el;
  }

  /** The Rams dial: a 270° track, the filled arc to `fraction` (0..1), ten
   *  ticks and the orange dot at the needle; the value and the label beside
   *  it are text, so the dial is decoration over words. */
  function dial(node, {fraction, value, label, caption = '', size = 100}) {
    const f = Math.max(0, Math.min(1, Number(fraction) || 0));
    const r = size / 2 - 10;
    const c = size / 2;
    const a0 = Math.PI * 0.75;
    const sweep = Math.PI * 1.5;
    const pt = (a, rr = r) => [c + rr * Math.cos(a), c + rr * Math.sin(a)];
    const arc = (a, b, cls) => {
      const [x0, y0] = pt(a);
      const [x1, y1] = pt(b);
      return svg('path', {d: `M${x0.toFixed(2)} ${y0.toFixed(2)} A${r} ${r} 0 ${b - a > Math.PI ? 1 : 0} 1 `
        + `${x1.toFixed(2)} ${y1.toFixed(2)}`, class: cls});
    };
    const box = svg('svg', {viewBox: `0 0 ${size} ${size}`, width: size, height: size,
      'aria-hidden': 'true', class: 'dial-svg'});
    box.append(arc(a0, a0 + sweep, 'dial-track'));
    if (f > 0) box.append(arc(a0, a0 + sweep * f, 'dial-fill'));
    for (let i = 0; i <= 10; i += 1) {
      const a = a0 + (sweep * i) / 10;
      const [x0, y0] = pt(a, r - 12);
      const [x1, y1] = pt(a, r - 17);
      box.append(svg('line', {x1: x0.toFixed(2), y1: y0.toFixed(2), x2: x1.toFixed(2),
        y2: y1.toFixed(2), class: 'dial-tick'}));
    }
    const [px, py] = pt(a0 + sweep * f);
    box.append(svg('circle', {cx: px.toFixed(2), cy: py.toFixed(2), r: 5, class: 'dial-dot'}));
    const wrap = node('figure', 'dial');
    const face = node('div', 'dial-face');
    face.append(box, node('span', 'dial-value', value));
    wrap.append(face, node('figcaption', 'dial-label', label));
    if (caption) wrap.append(node('p', 'dial-caption', caption));
    return wrap;
  }

  /** Means with their intervals by condition (the experiment's own grouped
   *  panel): one marker and whisker per group, a line per series, zero
   *  drawn when the range spans it. Labels are text in the SVG. */
  function meansChart(node, conditions, {width = 312, height = 170} = {}) {
    const grid = conditionGrid(conditions);
    if (!grid) return null;
    const groups = conditions.groups;
    // The axis spans the means and their intervals, but an interval from
    // one or two trials can be many times wider than every mean: the axis
    // stops at four times the largest mean's distance from zero (at least
    // 1), and a whisker that goes past it is cut at the edge, open-ended.
    const means = groups.map((g) => g.mean).filter((v) => typeof v === 'number' && Number.isFinite(v));
    if (!means.length) return null;
    const limit = Math.max(1, 4 * Math.max(...means.map(Math.abs)));
    const ys = groups.flatMap((g) => [g.mean, g.low, g.high])
      .filter((v) => typeof v === 'number' && Number.isFinite(v))
      .map((v) => Math.max(-limit, Math.min(limit, v)));
    let lo = Math.min(...ys, 0);
    let hi = Math.max(...ys, 0);
    if (hi === lo) hi = lo + 1;
    const pad = {l: 40, r: 10, t: 10, b: 34};
    const x = (i) => pad.l + ((width - pad.l - pad.r) * (i + 0.5)) / grid.columns.length;
    const y = (v) => pad.t + ((height - pad.t - pad.b) * (hi - v)) / (hi - lo);
    const box = svg('svg', {viewBox: `0 0 ${width} ${height}`, class: 'means-chart',
      role: 'img', 'aria-label': `${conditions.title || 'Means'} by condition`});
    for (const v of [lo, (lo + hi) / 2, hi]) {
      box.append(svg('line', {x1: pad.l, x2: width - pad.r, y1: y(v).toFixed(1), y2: y(v).toFixed(1),
        class: 'chart-grid'}));
      const t = svg('text', {x: pad.l - 6, y: (y(v) + 3).toFixed(1), class: 'chart-tick',
        'text-anchor': 'end'});
      t.textContent = Math.abs(v) >= 10 ? v.toFixed(0) : v.toFixed(2);
      box.append(t);
    }
    if (lo < 0 && hi > 0) {
      box.append(svg('line', {x1: pad.l, x2: width - pad.r, y1: y(0).toFixed(1), y2: y(0).toFixed(1),
        class: 'chart-zero'}));
    }
    grid.columns.forEach((label, i) => {
      const t = svg('text', {x: x(i).toFixed(1), y: height - pad.b + 14, class: 'chart-tick',
        'text-anchor': 'middle'});
      t.textContent = label;
      box.append(t);
    });
    grid.rows.forEach((series, s) => {
      const cls = s === 0 ? 'chart-series-a' : 'chart-series-b';
      const offset = grid.rows.length > 1 ? (s - (grid.rows.length - 1) / 2) * 6 : 0;
      const points = [];
      grid.columns.forEach((label, i) => {
        const g = groups.find((q) => q.series === series && q.label === label);
        if (!g || typeof g.mean !== 'number') return;
        const cx = x(i) + offset;
        if (typeof g.low === 'number' && typeof g.high === 'number') {
          const clip = (v) => Math.max(lo, Math.min(hi, v));
          box.append(svg('line', {x1: cx.toFixed(1), x2: cx.toFixed(1), y1: y(clip(g.low)).toFixed(1),
            y2: y(clip(g.high)).toFixed(1), class: `chart-whisker ${cls}`}));
        }
        points.push([cx, y(g.mean)]);
      });
      if (points.length > 1) {
        box.append(svg('polyline', {points: points.map((q) => q.map((v) => v.toFixed(1)).join(','))
          .join(' '), class: `chart-line ${cls}`}));
      }
      for (const [cx, cy] of points) {
        box.append(svg('circle', {cx: cx.toFixed(1), cy: cy.toFixed(1), r: 3.2, class: `chart-dot ${cls}`}));
      }
    });
    const xl = svg('text', {x: (pad.l + width - pad.r) / 2, y: height - 4, class: 'chart-axis',
      'text-anchor': 'middle'});
    xl.textContent = grid.rows.length > 1 ? `Condition · ${grid.rows.join(', ')}` : 'Condition';
    box.append(xl);
    return box;
  }

  /** The trials-per-condition grid: series down, conditions across, each
   *  count in a raised cell. */
  function gridTable(node, grid) {
    const table = node('table', 'cond-grid');
    const head = node('tr');
    head.append(node('th', '', ''));
    for (const c of grid.columns) head.append(node('th', 'mono', c));
    table.append(head);
    grid.rows.forEach((series, r) => {
      const tr = node('tr');
      tr.append(node('th', 'cond-series', series || '—'));
      for (const n of grid.cells[r]) tr.append(node('td', 'mono', n === null ? '—' : String(n)));
      table.append(tr);
    });
    return table;
  }

  /** A lamp row: lamp, words, readout in mono. */
  function lampRow(node, part) {
    const li = node('li', 'check-row');
    const lamp = node('span', `lamp ${part.lamp || 'off'}`);
    lamp.setAttribute('aria-hidden', 'true');
    li.append(lamp, node('span', 'check-name', part.name), node('span', 'check-readout', part.readout));
    return li;
  }

  /* ---------------------------------------------------------------- */
  /* Live session                                                      */
  /* ---------------------------------------------------------------- */

  /* The last report drawn, by run, and the run whose report is final
   * (no longer running, read once). */
  let liveFor = null;
  let liveReport = null;
  let liveFinal = null;
  let liveEpoch = 0;

  async function renderLive(ctx) {
    const {run, node} = ctx;
    const side = document.getElementById('live-side');
    if (!side) return;
    if (!run) {
      liveFor = null;
      liveReport = null;
      side.replaceChildren(node('p', 'live-empty', 'No session has run here yet. Start one on '
        + 'Session setup; it shows here while it runs, and the last one stays here after.'));
      drawPhases(ctx, null);
      return;
    }
    const active = ['running', 'stopping'].includes(run.status);
    if (liveFor !== run.id) {
      liveFor = run.id;
      liveReport = null;
      liveFinal = null;
    }
    if (active || liveFinal !== run.id) {
      const epoch = ++liveEpoch;
      try {
        const report = await ctx.api(`/api/runs/${encodeURIComponent(run.id)}/live`);
        if (epoch !== liveEpoch || liveFor !== run.id) return;
        liveReport = report;
        if (!active) liveFinal = run.id;
      } catch (e) {
        if (epoch !== liveEpoch) return;
        liveReport = {available: false, problem: e.message};
      }
    }
    drawSide(ctx, liveReport, active);
    drawPhases(ctx, liveReport);
  }

  function drawPhases(ctx, report) {
    const strip = document.getElementById('live-phases');
    if (!strip) return;
    const last = report?.available ? report.last_trial : null;
    strip.hidden = !last || !last.events?.length;
    if (strip.hidden) {
      strip.replaceChildren();
      return;
    }
    const items = last.events.map((e, i) => {
      const li = ctx.node('li', 'phase' + (i === last.events.length - 1 ? ' current' : ''));
      li.append(ctx.node('span', 'phase-bar'), ctx.node('span', 'phase-name', eventName(e.event)),
        ctx.node('span', 'phase-time', e.ms === null ? '' : `+${e.ms} ms`));
      return li;
    });
    strip.setAttribute('aria-label', `Trial ${last.index}: its events so far`);
    strip.replaceChildren(...items);
  }

  function drawSide(ctx, report, active) {
    const {node} = ctx;
    const side = document.getElementById('live-side');
    const parts = [];
    if (!report?.available) {
      const why = active
        ? 'Waiting for the session’s live monitor. Its counts appear here once it reports.'
        : 'This run’s live monitor reported nothing that was kept (a run without trials, a '
          + 'rig with the live monitor off, or a run from before this page kept its reports).';
      parts.push(node('p', 'live-empty', why));
    } else {
      // The counter display: the trial count and the outcomes.
      const counter = node('div', 'display counter');
      counter.append(node('p', 'd-label', report.stale ? 'Trials, last report' : 'Trial'));
      const big = node('p', 'd-big', typeof report.trials === 'number'
        ? String(report.trials).padStart(4, '0') : '—');
      counter.append(big);
      const outcomes = (report.outcomes || []).slice(0, 4);
      if (outcomes.length) {
        const row = node('div', 'd-counts');
        for (const o of outcomes) {
          const cell = node('div', 'd-count');
          cell.append(node('span', 'd-count-label', o.name),
            node('span', `d-count-value ${outcomeTone(o.label)}`, String(o.count)));
          row.append(cell);
        }
        counter.append(row);
      }
      parts.push(counter);
      // Dials, each only when its value is reported.
      const dials = node('div', 'dials');
      if (report.success && report.success.of) {
        const share = report.success.success / report.success.of;
        dials.append(dial(node, {fraction: share, value: `${Math.round(share * 100)}%`,
          label: 'Correct', size: 96}));
      }
      if (report.rt && typeof report.rt.median === 'number') {
        const top = Math.max(...(report.rt.bins || []).map((b) => b.x1).filter(Number.isFinite),
          report.rt.median * 1.5);
        dials.append(dial(node, {fraction: report.rt.median / top,
          value: `${Math.round(report.rt.median)}`, label: report.rt.x_label
            ? `Median ${report.rt.x_label.replace(/\s*\(ms\)/, '')} (ms)` : 'Median (ms)', size: 96}));
      }
      if (dials.children.length) parts.push(dials);
      const grid = conditionGrid(report.conditions);
      if (grid) {
        parts.push(node('p', 'panel-label', 'Trials per condition'), gridTable(node, grid));
        const chart = meansChart(node, report.conditions);
        if (chart) {
          parts.push(node('p', 'panel-label', report.conditions.title || 'Means so far'));
          if (report.conditions.y_label) parts.push(node('p', 'chart-unit', report.conditions.y_label));
          parts.push(chart);
        }
      }
      if (report.reward) {
        parts.push(node('p', 'live-reward', `Reward so far: ${report.reward}`));
      }
      if (report.stale) {
        parts.push(node('p', 'help', active
          ? 'The live monitor did not answer this time; these are its last counts.'
          : 'The session has ended; these are the last counts its live monitor reported.'));
      }
    }
    const rig = (ctx.rigParts || []).filter((x) => ['display', 'tracker', 'reward', 'disk']
      .includes(x.key));
    if (rig.length) {
      const list = node('ul', 'check-rows compact');
      for (const part of rig) list.append(lampRow(node, part));
      parts.push(list);
    }
    side.replaceChildren(...parts);
  }

  /* ---------------------------------------------------------------- */
  /* Results                                                           */
  /* ---------------------------------------------------------------- */

  let resultsEpoch = 0;
  let resultsFor = '';

  function hideResults() {
    resultsEpoch += 1;
    resultsFor = '';
  }

  /** Results for the selected run: its session folder (as the Sessions page
   *  joins launches to folders), the dials from its trials file, its saved
   *  figures with their notes, and actions on its files. Redrawn only when
   *  the run or its status changed. */
  async function renderResults(ctx) {
    const {run, project, node, api} = ctx;
    const body = document.getElementById('results-body');
    const actions = document.getElementById('results-actions');
    if (!body || !actions) return;
    const signature = JSON.stringify([project?.id, run?.id, run?.status]);
    if (signature === resultsFor) return;
    resultsFor = signature;
    const epoch = ++resultsEpoch;
    actions.replaceChildren();
    if (!run) {
      body.replaceChildren(node('p', 'live-empty', 'No session has run from this dashboard yet. '
        + 'Its results show here once one has; every saved session is on Sessions and Data.'));
      return;
    }
    if (['running', 'stopping'].includes(run.status)) {
      body.replaceChildren(node('p', 'live-empty', 'This session is still running: its figures '
        + 'are written when it ends. Live session shows it now.'));
      return;
    }
    body.replaceChildren(node('p', 'm-loading', 'Reading the session…'));
    let folder;
    try {
      const history = await api(`/api/manage/history?project=${encodeURIComponent(project.id)}`);
      folder = (history.launches || []).find((l) => l.id === run.id)?.session_folder || null;
    } catch (e) {
      if (epoch === resultsEpoch) body.replaceChildren(node('p', 'live-empty', e.message));
      return;
    }
    if (epoch !== resultsEpoch) return;
    if (!folder) {
      body.replaceChildren(node('p', 'live-empty', run.mode === 'run' || run.mode === 'test'
        || run.mode === 'simulate' || run.mode === 'training'
        ? 'No session folder is known for this run (it may have stopped before trial one). '
          + 'Its console is on Live session.'
        : 'This run writes no session folder; what it made is under Media from this run.'));
      return;
    }
    const where = `project=${encodeURIComponent(project.id)}&root=${encodeURIComponent(folder.root)}`
      + `&run=${encodeURIComponent(folder.run)}`;
    let saved;
    let table = null;
    try {
      saved = await api(`/api/data/run?${where}`);
      const trialsFile = (saved.tables || []).find((t) => t.kind === 'trials');
      if (trialsFile) {
        table = await api(`/api/data/table?project=${encodeURIComponent(project.id)}`
          + `&root=${encodeURIComponent(folder.root)}&runs=${encodeURIComponent(folder.run)}&kind=trials`);
      }
    } catch (e) {
      if (epoch === resultsEpoch) body.replaceChildren(node('p', 'live-empty', e.message));
      return;
    }
    if (epoch !== resultsEpoch) return;
    drawActions(ctx, actions, folder, saved);
    const parts = [];
    const stats = table ? trialStats(table) : null;
    const dials = node('section', 'setup-panel results-dials');
    dials.setAttribute('aria-label', 'This session in numbers');
    if (stats) {
      if (stats.success) {
        const share = stats.success.success / stats.success.of;
        dials.append(dial(node, {fraction: share, value: `${(share * 100).toFixed(1)}%`,
          label: 'Correct', caption: `${stats.success.success} of ${stats.success.of}`, size: 120}));
      }
      if (stats.rt) {
        dials.append(dial(node, {fraction: stats.rt.median / Math.max(stats.rt.max, 1),
          value: `${Math.round(stats.rt.median)} ms`, label: 'Median reaction time',
          caption: `IQR ${Math.round(stats.rt.q1)} to ${Math.round(stats.rt.q3)}`, size: 120}));
      }
      if (stats.rewarded) {
        const share = stats.rewarded.rewarded / stats.rewarded.of;
        dials.append(dial(node, {fraction: share, value: `${Math.round(share * 100)}%`,
          label: 'Rewarded', caption: `${stats.rewarded.rewarded} of ${stats.rewarded.of}`, size: 120}));
      }
      const outcomes = (stats.outcomes || []).map((o) => `${o.count} ${o.name.toLowerCase()}`).join(' · ');
      if (stats.completed) {
        const share = stats.completed.completed / Math.max(stats.trials, 1);
        dials.append(dial(node, {fraction: share, value: String(stats.completed.completed),
          label: `Completed of ${stats.trials} trials`, caption: outcomes, size: 120}));
      } else {
        dials.append(node('p', 'results-count', `${stats.trials} trials${outcomes ? ` · ${outcomes}` : ''}`));
      }
    } else {
      dials.append(node('p', 'live-empty', 'This session has no trials file.'));
    }
    parts.push(dials);
    const shown = figures(saved);
    if (shown.length) {
      const grid = node('div', 'figure-grid');
      for (const f of shown) {
        const panel = node('figure', 'setup-panel result-figure');
        panel.append(node('h2', '', f.title));
        const img = node('img');
        img.alt = `${f.title}: the session’s figure ${f.path}`;
        img.loading = 'lazy';
        img.src = `/data/file?${where}&name=${encodeURIComponent(f.path)}`
          + `&token=${encodeURIComponent(ctx.token)}`;
        const open = node('a', 'figure-open');
        open.href = img.src;
        open.target = '_blank';
        open.rel = 'noreferrer';
        open.append(img);
        panel.append(open);
        const note = node('figcaption', 'figure-note');
        panel.append(note);
        grid.append(panel);
        if (f.text) {
          api(`/api/data/text?${where}&name=${encodeURIComponent(f.text)}`).then((answer) => {
            if (epoch !== resultsEpoch) return;
            const lines = String(answer.text || '').split('\n').map((l) => l.trim()).filter(Boolean);
            note.replaceChildren(...lines.map((l) => node('span', 'figure-line', l)));
          }).catch(() => {});
        }
      }
      parts.push(grid);
    } else {
      parts.push(node('p', 'live-empty', 'This session saved no figures.'));
    }
    body.replaceChildren(...parts);
  }

  function drawActions(ctx, actions, folder, saved) {
    const {node, project, token} = ctx;
    const buttons = [];
    const data = ctx.link('quiet', 'Open in Data', project.id, 'data');
    buttons.push(data);
    if (saved.page) {
      const page = node('button', 'quiet', 'Saved live monitor');
      page.type = 'button';
      page.addEventListener('click', async () => {
        const answer = await ctx.api(`/api/data/page?project=${encodeURIComponent(project.id)}`
          + `&root=${encodeURIComponent(folder.root)}&run=${encodeURIComponent(folder.run)}`
          + `&name=${encodeURIComponent(saved.page)}`);
        if (answer?.url) window.open(answer.url, '_blank', 'noopener');
      });
      buttons.push(page);
    }
    const trials = (saved.tables || []).find((t) => t.kind === 'trials');
    if (trials) {
      const a = node('a', 'primary button-link', 'Download trials');
      const query = new URLSearchParams({project: project.id, root: folder.root, run: folder.run,
        name: trials.name, token});
      a.href = `/data/download?${query}`;
      a.setAttribute('download', trials.name);
      a.rel = 'noreferrer';
      buttons.push(a);
    }
    actions.replaceChildren(...buttons);
  }

  return {
    renderLive, renderResults, hideResults, dial,
    clock, eventName, outcomeTone, conditionGrid, trialStats, median, quantile, figureTitle, figures,
  };
})();

if (typeof window !== 'undefined') window.WorkspaceLive = WorkspaceLive;
