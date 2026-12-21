/* A rig config's measurements on the Rigs page: Measure rig with no
 * experiment, and what was measured on the config before (from the Rigs page
 * or from an experiment's Run page). A module of its own.
 *
 * The pure part (RigMeasure.rows, counts, sourceText, appliedText,
 * changedSince, lastFor, canApplyGamma) has no DOM, and
 * tests/js/workspace_rig_measure.test.mjs loads it on its own. render() draws
 * one config's Measure section into the container it is handed and touches
 * nothing else; workspace_manage.js opens it under a config's row, and
 * workspace.js uses lastFor() on the Run page's checklist.
 *
 * The Python side is the authority (cli/rig_measurements.py): the catalog is
 * alhazen's own measurements, the server checks the selection and refuses a
 * run while a session runs, and the child decides what can be measured.
 *
 * Interface:
 *   RigMeasure.rows(view)                 -> one row per measurement: latest verdict, later attempt
 *   RigMeasure.counts(entry)              -> '2 passed · 1 unavailable'
 *   RigMeasure.sourceText(entry)          -> 'Rigs page' | 'Run page of <experiment>'
 *   RigMeasure.appliedText(applied)       -> 'Reward calibration stored (revision 3)'
 *   RigMeasure.changedSince(item, config) -> '' or why a re-measure may be due
 *   RigMeasure.lastFor(view, config, date)-> {key: {text, tone}} for MeasureChoice's `last`
 *   RigMeasure.canApplyGamma(entry)       -> whether Apply gamma is offered
 *   RigMeasure.render(container, {config, api, date, document, schedule})
 */
'use strict';

const RigMeasure = (() => {
  const WORDS = {
    passed: ['Passed', 'ok'],
    measured: ['Measured', 'ok'],
    failed: ['Failed', 'bad'],
    error: ['Error', 'bad'],
    unavailable: ['Unavailable', 'off'],
    cancelled: ['Cancelled', 'off'],
    blocked: ['Not run', 'off'],
    queued: ['Queued', 'off'],
    running: ['Running', 'run'],
    waiting: ['Waiting', 'run'],
  };
  const RUNNING = ['running', 'stopping'];

  function word(state) {
    return WORDS[state] || ['Not measured', 'none'];
  }

  /* One row per measurement the page offers (catalog order), then any the
   * history holds that it does not (an experiment's own, measured from its
   * Run page). */
  function rows(view) {
    const latest = (view && view.latest) || {};
    const catalog = (view && view.catalog) || [];
    const out = [];
    const seen = new Set();
    for (const job of [...catalog].sort((a, b) => a.order - b.order)) {
      seen.add(job.key);
      out.push(row(job, latest[job.key]));
    }
    for (const [key, item] of Object.entries(latest)) {
      if (!seen.has(key)) out.push(row({key, title: item.title || key, affects: item.affects}, item));
    }
    return out;
  }

  function row(job, item) {
    const state = item ? item.state : null;
    const [text, tone] = word(state);
    return {
      key: job.key,
      title: (item && item.title) || job.title || job.key,
      state,
      word: text,
      tone,
      summary: (item && item.summary) || '',
      at: (item && item.at) || null,
      affects: (job.affects && job.affects.length ? job.affects : (item && item.affects)) || [],
      later: (item && item.later) || null,
      config: (item && item.config) || null,
      source: (item && item.source) || null,
      measured: !!item,
    };
  }

  function counts(entry) {
    const tally = {};
    for (const job of (entry && entry.jobs) || []) {
      const [text] = word(job.state);
      tally[text] = (tally[text] || 0) + 1;
    }
    return Object.entries(tally).map(([text, n]) => `${n} ${text.toLowerCase()}`).join(' · ');
  }

  function sourceText(entry) {
    const source = (entry && entry.source) || {};
    if (source.kind === 'experiment') return `Run page of ${source.name || 'an experiment'}`;
    return 'Rigs page';
  }

  function appliedText(applied) {
    if (!applied) return '';
    const revision = applied.config && applied.config.revision !== undefined
      ? ` (revision ${applied.config.revision})` : '';
    if (applied.what === 'gamma') {
      const value = typeof applied.value === 'number' ? ` ${applied.value.toFixed(2)}` : '';
      return `Gamma${value} applied to the config${revision}`;
    }
    if (applied.what === 'reward') return `Reward calibration stored with the config${revision}`;
    return `${applied.what} written${revision}`;
  }

  /* Why a measurement may no longer describe the config: it was taken on an
   * earlier version of the file. '' when it was taken on this one. */
  function changedSince(item, config) {
    const then = item && item.config;
    if (!then || !config || !then.sha256 || !config.sha256) return '';
    if (then.sha256 === config.sha256) return '';
    return `Taken on revision ${then.revision ?? '?'}; the config has changed since`;
  }

  /* For the Run page's checklist: what each measurement last said on this
   * config, in a few words. */
  function lastFor(view, config, date = (s) => String(s || '').slice(0, 10)) {
    const out = {};
    for (const r of rows(view)) {
      if (!r.measured) continue;
      let text;
      if (r.state) {
        text = `Last on ${config?.name || 'this config'}: ${r.word}, ${date(r.at)}`;
        if (changedSince(r, config)) text += ' (config changed since)';
      } else if (r.later) {
        text = `Last on ${config?.name || 'this config'}: ${word(r.later.state)[0]}, ${date(r.later.at)}`;
      }
      if (text) out[r.key] = {text, tone: r.state ? r.tone : 'off'};
    }
    return out;
  }

  /* When and where a measurement's value was taken. One with no value (never run, or only an attempt that
   * gave none: unavailable, cancelled) has no time or source of its own to say. */
  function takenText(r, date = (s) => String(s || '').slice(0, 10)) {
    if (!r.state) return 'No value yet: the rig config holds what was typed in.';
    return `${date(r.at)} · from the ${sourceText(r)}${r.config && r.config.revision !== undefined ? ` · config revision ${r.config.revision}` : ''}`;
  }

  function canApplyGamma(entry) {
    // Readings made through a gamma correction verify it; they are never a gamma to apply.
    return ((entry && entry.jobs) || []).some((j) => j.key === 'monitor.luminance'
      && ['measured', 'passed'].includes(j.state) && j.through !== 'correction');
  }

  /* -------------------------------------------------------------- */
  /* The section: drawn into the container it is handed only.        */
  /* -------------------------------------------------------------- */

  function el(doc, tag, className, text) {
    const node = doc.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function button(doc, text, className, onClick) {
    const b = el(doc, 'button', className || 'quiet', text);
    b.type = 'button';
    if (onClick) b.addEventListener('click', onClick);
    return b;
  }

  function messageBox(doc, kind, text) {
    const box = el(doc, 'div', `m-message m-${kind}`);
    box.setAttribute('role', kind === 'error' ? 'alert' : 'status');
    /* A validation error is said in a sentence here; the Rigs page lists what is wrong. */
    const P = typeof Problem !== 'undefined' ? Problem : null;
    box.append(el(doc, 'span', '', P && P.read(text) ? P.line(text) : text));
    return box;
  }

  function stateTag(doc, state, text) {
    const [w, tone] = word(state);
    return el(doc, 'span', `rmx-state rmx-${tone}`, text || w);
  }

  /* ---- A report, as a person reads it ---- */

  /* The numbers a measurement reports, by the names the operator knows them by. */
  const NUMBERS = {
    n: ['Frames timed', 0, ''], measured_hz: ['Measured refresh rate', 2, 'Hz'], nominal_hz: ['Configured refresh rate', 2, 'Hz'],
    expected_interval_s: ['Expected frame interval', 2, 'ms'], median: ['Median frame interval', 2, 'ms'],
    iqr: ['Spread of the interval (IQR)', 2, 'ms'], min: ['Shortest interval', 2, 'ms'], max: ['Longest interval', 2, 'ms'],
    n_dropped: ['Late frames', 0, ''], dropped_fraction: ['Late frames, share', 1, '%'], duration_s: ['Took', 1, 's'],
    gamma: ['Gamma', 2, ''],
  };
  const SECONDS_AS_MS = new Set(['expected_interval_s', 'median', 'iqr', 'min', 'max']);
  const tidy = (x, places) => { const t = Number(x).toFixed(places); return places ? t.replace(/\.?0+$/, '') || '0' : t; };

  function numberRow(key, value) {
    const known = NUMBERS[key];
    if (typeof value === 'boolean') return [labelOf(key), value ? 'Yes' : 'No'];
    if (typeof value === 'string') return value ? [labelOf(key), value] : null;
    if (typeof value !== 'number' || !Number.isFinite(value)) return null;
    if (known) {
      const [label, places, unit] = known;
      const shown = SECONDS_AS_MS.has(key) ? value * 1000 : unit === '%' ? value * 100 : value;
      return [label, `${tidy(shown, places)}${unit ? ` ${unit}` : ''}`];
    }
    const unit = (/_(hz|s|ms|px|cm|deg|ml|ul)$/.exec(key) || [])[1];
    return [labelOf(key), `${tidy(value, Number.isInteger(value) ? 0 : 3)}${unit ? ` ${unit}` : ''}`];
  }

  function labelOf(key) {
    if (NUMBERS[key]) return NUMBERS[key][0];
    const t = String(key).replace(/_(hz|s|ms|px|cm|deg|ml|ul)$/, '').replace(/^n_/, 'number of ').replace(/_/g, ' ');
    return t.charAt(0).toUpperCase() + t.slice(1);
  }

  /* "494.75 Hz measured against 165 configured, 4 of 120 frames late" reads as the
   * sentence the card carries: "494.75 Hz measured, 165 Hz configured: 4 of 120 frames late". */
  function sentence(job) {
    const d = (job && job.detail) || {};
    if (typeof d.measured_hz === 'number' && typeof d.nominal_hz === 'number' && typeof d.n === 'number') {
      return `${tidy(d.measured_hz, 2)} Hz measured, ${tidy(d.nominal_hz, 2)} Hz configured: `
        + `${d.n_dropped || 0} of ${d.n} frames late`;
    }
    const said = String((job && job.summary) || '').trim();
    if (said) return said.charAt(0).toUpperCase() + said.slice(1);
    return job && job.state === 'skipped' ? 'Not run.' : 'No result was recorded.';
  }

  /* What one measurement's report shows: {sentence, state, when, took, rows: [[label, value]], notes}. */
  function reportOf(job) {
    const d = (job && job.detail) || {};
    const rows = [], notes = [];
    for (const [key, value] of Object.entries(d)) {
      if (key === 'notes') { for (const n of [].concat(value || [])) if (typeof n === 'string') notes.push(n); continue; }
      if (Array.isArray(value)) { if (value.length) rows.push([labelOf(key).replace(/ s$/, ''), `${value.length} readings, in the full report`]); continue; }
      if (value && typeof value === 'object') { rows.push([labelOf(key), 'In the full report']); continue; }
      const row = numberRow(key, value);
      if (row) rows.push(row);
    }
    return {sentence: sentence(job), state: job && job.state, when: (job && (job.finished || job.started)) || '', rows, notes};
  }

  /* The jobs of a report; a report written before jobs were kept has its measurements only. */
  function jobsOf(report) {
    if (report && Array.isArray(report.jobs) && report.jobs.length) return report.jobs;
    return ((report && report.measurements) || []).map((m) => {
      const {name, ok, summary, ...detail} = m || {};
      return {title: name, state: ok === false ? 'failed' : 'passed', summary, detail};
    });
  }

  function reportBox(doc, jobs, raw, date) {
    const box = el(doc, 'div', 'rmx-report');
    if (!jobs.length) box.append(el(doc, 'p', 'fhint', 'This report holds no measurement.'));
    for (const job of jobs) {
      const r = reportOf(job);
      const part = el(doc, 'div', 'rmx-result');
      if (jobs.length > 1) part.append(el(doc, 'h5', 'rmx-result-title', job.title || job.key || 'Measurement'));
      part.append(el(doc, 'p', 'rmx-sentence', r.sentence));
      const facts = el(doc, 'p', 'rmx-facts');
      facts.append(stateTag(doc, r.state));
      if (r.when) facts.append(el(doc, 'span', 'fhint', `Measured ${date(r.when)}`));
      part.append(facts);
      if (r.rows.length) {
        const table = el(doc, 'table', 'rmx-numbers');
        const body = el(doc, 'tbody');
        for (const [label, value] of r.rows) {
          const tr = el(doc, 'tr');
          const th = el(doc, 'th', '', label);
          th.setAttribute('scope', 'row');
          tr.append(th, el(doc, 'td', 'num', value));
          body.append(tr);
        }
        table.append(body);
        part.append(table);
      }
      for (const n of r.notes) part.append(el(doc, 'p', 'fhint', n));
      box.append(part);
    }
    const fold = el(doc, 'details', 'rmx-full');
    fold.append(el(doc, 'summary', '', 'Show the full report'));
    const text = JSON.stringify(raw, null, 2);
    const pre = el(doc, 'pre', 'm-pre rmx-raw', text);
    pre.setAttribute('tabindex', '0');
    const copy = button(doc, 'Copy', 'quiet', async () => {
      try { await globalThis.navigator.clipboard.writeText(text); copy.textContent = 'Copied'; } catch (e) { copy.textContent = 'Select the text to copy'; }
    });
    const row = el(doc, 'div', 'rmx-actions');
    row.append(copy);
    fold.append(pre, row);
    box.append(fold);
    return box;
  }

  function render(container, {config, api, date = (s) => String(s || '').slice(0, 16).replace('T', ' '),
    document: doc = globalThis.document, schedule = null} = {}) {
    const later = schedule || ((fn, ms) => {
      const t = setTimeout(fn, ms);
      if (t && t.unref) t.unref();
      return t;
    });
    // workspace_measure.js, loaded before this file: a global binding in the page.
    const Choice = (typeof MeasureChoice !== 'undefined' && MeasureChoice)
      || globalThis.window?.MeasureChoice || null;
    let state = null;
    let note = '';
    let view = null;
    let subject = '';
    let windowed = false;
    let error = '';
    let polling = false;
    let disposed = false;
    const prefix = `rmx-${String(config.id).replace(/[^A-Za-z0-9-]/g, '-')}-`;
    const memory = `alhazen-rig-measurements:${config.id}`;
    // Where the prompts are answered and the parameters declared in advance
    // (MeasureChoice.renderOptions), kept per config like the ticks.
    let options = {answers: 'rig', values: {}};
    try {
      const saved = JSON.parse(globalThis.localStorage?.getItem(`${memory}:options`) || '{}') || {};
      options = {answers: saved.answers === 'dashboard' ? 'dashboard' : 'rig',
        values: saved.values && typeof saved.values === 'object' ? saved.values : {}};
    } catch (e) { /* private mode, or nothing kept */ }
    // The running queue's container, kept across redraws: the prompt form in it
    // (and what is being typed into it) survives the 1.5 s poll.
    const progress = el(doc, 'div', 'rmx-progress');
    let asked = null;
    let historyOpen = false;

    const section = el(doc, 'section', 'rmx');
    section.dataset.config = config.id;
    container.replaceChildren(section);
    section.dispose = () => { disposed = true; };

    async function load() {
      try {
        view = await api(`/api/machine-rigs/measurements?id=${encodeURIComponent(config.id)}`);
        error = '';
      } catch (e) {
        error = e.message;
      }
      if (view && Choice && !state) {
        let saved = [];
        try { saved = (globalThis.localStorage?.getItem(memory) || '').split(',').filter(Boolean); } catch (e) { saved = []; }
        state = Choice.create(view.catalog || [], saved);
      }
      draw();
      const run = view && view.run;
      if (run && RUNNING.includes(run.status) && !polling && !disposed) {
        polling = true;
        later(() => { polling = false; if (!disposed && container.isConnected !== false) load(); }, 1500);
      }
    }

    function draw() {
      const focused = doc.activeElement;
      const refocus = focused && progress.contains?.(focused) ? focused : null;
      section.replaceChildren();
      if (error) section.append(messageBox(doc, 'error', error));
      if (!view) {
        if (!error) section.append(el(doc, 'p', 'm-loading', 'Reading this config’s measurements…'));
        return;
      }
      const earlier = el(doc, 'details', 'fold rmx-earlier');
      earlier.open = historyOpen;
      earlier.addEventListener('toggle', () => { historyOpen = earlier.open; });
      earlier.append(el(doc, 'summary', '', `Every measurement run on this config${view.count ? ` (${view.count})` : ''}`), historyBlock());
      section.append(headBlock(), ...cardBlocks(), earlier);
      if (refocus) refocus.focus?.({preventScroll: true});
    }

    /* What a launch sends for these measurements: the ones named, what they
     * require first, and the parameters typed into their cards. */
    function selectionFor(keys) {
      let st = Choice.create(view.catalog || []);
      for (const key of keys) st = Choice.toggle(st, key, true).state;
      return st;
    }

    async function start(keys, key) {
      const st = selectionFor(keys);
      if (Choice.subjectNeed(st) === 'required' && !subject.trim()) {
        error = 'This measures the subject in the chair: give a subject ID first.';
        draw();
        return;
      }
      try {
        view = await api('/api/machine-rigs/measure', {id: config.id,
          measurements: Choice.selection(st), subject: subject.trim(), windowed,
          answers: options.answers, inputs: Choice.inputsToSend(st, options.values)});
        error = '';
        asked = key || null;
      } catch (e) {
        error = e.message;
      }
      draw();
      load();
    }

    function remember() {
      try { globalThis.localStorage?.setItem(`${memory}:options`, JSON.stringify(options)); } catch (e) { /* private mode */ }
    }

    /* Why nothing can be started now, or ''. */
    function blocked() {
      const elsewhere = view.measuring && view.measuring !== config.id;
      return (elsewhere ? 'Another config is being measured.' : '') || view.busy
        || (config.problem ? 'This config does not load, so it cannot be measured.' : '');
    }

    /* The head: how every run here is made, and Measure all. */
    function headBlock() {
      const box = el(doc, 'div', 'rmx-block rmx-how');
      const row = el(doc, 'div', 'rmx-options');
      const where = el(doc, 'label', 'f rmx-answers');
      where.append(el(doc, 'span', '', 'Answer the prompts'));
      const pick = el(doc, 'select');
      for (const [value, text] of [['rig', 'At the rig'], ['dashboard', 'Here, in the card being measured']]) {
        const o = el(doc, 'option', '', text);
        o.value = value;
        o.selected = (options.answers === 'dashboard' ? 'dashboard' : 'rig') === value;
        pick.append(o);
      }
      pick.addEventListener('change', () => { options = {...options, answers: pick.value}; remember(); });
      where.append(pick);
      const who = el(doc, 'label', 'f');
      who.append(el(doc, 'span', '', 'Subject ID'));
      const input = el(doc, 'input');
      input.value = subject;
      input.placeholder = 'For measurements of a subject…';
      input.setAttribute('autocomplete', 'off');
      input.addEventListener('input', () => { subject = input.value; });
      who.append(input);
      const win = el(doc, 'label', 'rmx-check');
      const box2 = el(doc, 'input');
      box2.type = 'checkbox';
      box2.checked = windowed;
      box2.addEventListener('change', () => { windowed = box2.checked; });
      win.append(box2, el(doc, 'span', '', 'In a window'));
      row.append(where, who, win);
      box.append(row);
      const run = view.run;
      const active = run && RUNNING.includes(run.status);
      const actions = el(doc, 'div', 'rmx-actions');
      const all = button(doc, 'Measure all', 'quiet', () => { all.disabled = true; start((view.catalog || []).map((j) => j.key)); });
      const problem = blocked();
      all.disabled = !!problem || !!active || !Choice;
      actions.append(all);
      if (problem) actions.append(el(doc, 'span', 'm-hint rmx-problem', problem));
      box.append(actions);
      if (run && !active) box.append(lastRunLine(run));
      return box;
    }

    /* One card per measurement, by group: what it is, its current value and
     * where that came from, its parameters, its own Run; while it is measured,
     * its prompts and Stop; then its report and Apply gamma. */
    function cardBlocks() {
      if (!Choice) return [messageBox(doc, 'note', 'The measurement list did not load; reload the page.')];
      const run = view.run;
      const active = run && RUNNING.includes(run.status);
      const status = (active && run.measurement) || null;
      const queued = active ? (run.measurements || []) : [];
      const current = status && status.current ? status.current
        : active ? (queued.includes(asked) ? asked : queued[0]) : null;
      const problem = blocked();
      const all = rows(view);
      const catalog = Object.fromEntries((view.catalog || []).map((j) => [j.key, j]));
      const groups = [...new Set(all.map((r) => (catalog[r.key] || {}).group || 'Measured from an experiment'))];
      return groups.map((group) => {
        const sec = el(doc, 'section', 'd5-sec');
        sec.append(el(doc, 'h3', '', group));
        for (const r of all.filter((x) => ((catalog[x.key] || {}).group || 'Measured from an experiment') === group)) {
          const job = catalog[r.key];
          const card = el(doc, 'div', 'meas5');
          card.dataset.key = r.key;
          const head = el(doc, 'div', 'mhead');
          const text = el(doc, 'div');
          text.append(el(doc, 'b', '', r.title));
          if (job && job.description) text.append(el(doc, 'p', 'fhint', job.description));
          const facts = [];
          if (r.affects.length) facts.push(`Sets: ${r.affects.join(', ')}.`);
          if (job && (job.needs || []).length) facts.push(`Needs: ${job.needs.join(', ')}.`);
          if (job && (job.requires || []).length) facts.push(`Runs first: ${job.requires.map((k) => (catalog[k] || {}).title || k).join(', ')}.`);
          if (job && job.subject && job.subject !== 'none') facts.push(`Subject: ${job.subject}.`);
          if (facts.length) text.append(el(doc, 'p', 'fhint', facts.join(' ')));
          head.append(text);
          const mine = active && queued.includes(r.key);
          if (job) {
            const go = button(doc, mine ? (r.key === current ? 'Measuring…' : 'Queued') : 'Run', '', () => { go.disabled = true; start([r.key], r.key); });
            go.disabled = !!problem || !!active;
            if (problem && !active) go.title = problem;
            head.append(go);
          }
          card.append(head);
          /* Its current value, and where it came from. */
          const value = el(doc, 'p', 'mvalue');
          value.append(stateTag(doc, r.state));
          if (r.summary) value.append(el(doc, 'span', 'rmx-summary', r.summary));
          value.append(el(doc, 'span', 'fhint', takenText(r, date)));
          card.append(value);
          const changed = changedSince(r, config);
          if (r.state && changed) card.append(el(doc, 'p', 'fhint rmx-stale', changed));
          if (r.later) {
            card.append(el(doc, 'p', 'fhint rmx-later', `A later attempt: ${word(r.later.state)[0].toLowerCase()}`
              + `${r.later.summary ? `, ${r.later.summary}` : ''} (${date(r.later.at)}).`));
          }
          /* Its parameters; one left empty is asked during the run. */
          const fields = job ? (job.inputs || []).map(Choice.splitInput).filter((x) => x.name && !(job.results || []).includes(x.name)) : [];
          if (fields.length && !mine) {
            const grid = el(doc, 'div', 'fgrid5 three');
            for (const field of fields) {
              const id = `${r.key}.${field.name}`;
              const label = el(doc, 'label', 'f');
              const name = field.name.replace(/_(cm|ms|s|ml|ul)$/, '').replace(/_/g, ' ');
              label.append(el(doc, 'span', '', name.charAt(0).toUpperCase() + name.slice(1)));
              const typed = el(doc, 'input', /path/.test(field.unit) ? 'mono' : /text/.test(field.unit) ? '' : 'num');
              typed.name = `mi-${id}`;
              typed.value = (options.values || {})[id] || '';
              typed.placeholder = /path/.test(field.unit) ? 'A CSV file of readings…' : 'Asked during the run…';
              typed.setAttribute('autocomplete', 'off');
              typed.addEventListener('input', () => { options = {...options, values: {...(options.values || {}), [id]: typed.value}}; remember(); });
              if (field.unit && !/path|text/.test(field.unit)) {
                const wrap = el(doc, 'span', 'unit5');
                const unit = el(doc, 'span', 'u', field.unit.replace(/,.*$/, ''));
                unit.setAttribute('aria-hidden', 'true');
                wrap.append(typed, unit);
                label.append(wrap);
              } else label.append(typed);
              grid.append(label);
            }
            card.append(grid);
          }
          /* While it is measured: its state, the prompt it waits on, Stop. */
          if (mine) {
            const live = el(doc, 'div', 'mlive');
            const mineJob = status ? (status.jobs || []).find((x) => x.key === r.key) : null;
            if (r.key === current) {
              Choice.renderProgress(progress, status
                ? {...status, jobs: mineJob ? [mineJob] : []}
                : {jobs: [], done: 0, total: queued.length}, {
                document: doc,
                onAnswer: async (answer) => {
                  await api('/api/measure/answer', {run: run.id, ...answer});
                  load();
                },
              });
              live.append(progress);
              live.append(el(doc, 'p', 'fhint', run.answers === 'dashboard'
                ? 'Questions, arming the reward and readings appear here. Keys the measurement itself '
                  + 'uses (calibration targets, response keys) stay at the rig.'
                : 'Prompts appear on the rig’s screen; answer them there, arming the reward too.'));
              const actions = el(doc, 'div', 'rmx-actions');
              const stop = button(doc, run.status === 'stopping' ? 'Stopping…' : 'Stop', 'danger', async () => {
                stop.disabled = true;
                try {
                  await api('/api/machine-rigs/measure/stop', {run: run.id});
                } catch (e) {
                  error = e.message;
                }
                load();
              });
              stop.disabled = run.status === 'stopping';
              actions.append(stop);
              if (run.live) {
                const link = el(doc, 'a', 'rmx-live', 'Open the live monitor');
                link.href = run.live;
                link.target = '_blank';
                link.rel = 'noopener';
                actions.append(link);
              }
              live.append(actions);
            } else if (mineJob) {
              const line = el(doc, 'p', 'fhint');
              line.append(stateTag(doc, mineJob.state), el(doc, 'span', '', mineJob.summary || ' In this run’s queue.'));
              live.append(line);
            }
            card.append(live);
          }
          /* The report its value came from, and Apply. */
          const entry = r.measured && (view.history || []).find((x) => x.at === r.at && (x.jobs || []).some((y) => y.key === r.key));
          if (entry && !mine) {
            for (const applied of entry.applied || []) {
              if (applied.what !== 'gamma' || r.key === 'monitor.luminance') card.append(el(doc, 'p', 'fhint rmx-applied', appliedText(applied)));
            }
            const where = el(doc, 'div', 'rmx-entry-work');
            const actions = el(doc, 'div', 'rmx-actions');
            if (r.key === 'monitor.luminance' && canApplyGamma(entry)) {
              const done = (entry.applied || []).some((a) => a.what === 'gamma');
              const apply = button(doc, done ? 'Apply gamma again' : 'Apply gamma', 'quiet', async () => {
                apply.disabled = true;
                try {
                  view = await api('/api/machine-rigs/measurements/apply-gamma', {id: config.id, entry: entry.id});
                  error = '';
                } catch (e) {
                  error = e.message;
                }
                draw();
              });
              apply.title = 'Fit the gamma from these readings and write it beside the config’s file; the '
                + 'gamma it replaces is kept.';
              actions.append(apply);
            }
            const show = button(doc, 'Report', 'quiet', async () => {
              if (where.firstChild) { where.replaceChildren(); return; }
              try {
                const answer = await api(`/api/machine-rigs/measurements/report?id=${encodeURIComponent(config.id)}`
                  + `&entry=${encodeURIComponent(entry.id)}`);
                const jobs = (answer.report && answer.report.jobs) || [];
                const own = Array.isArray(jobs) ? jobs.find((x) => x && x.key === r.key) : null;
                where.replaceChildren(reportBox(doc, own ? [own] : jobsOf(answer.report), own || answer.report, date));
              } catch (e) {
                where.replaceChildren(messageBox(doc, 'error', e.message));
              }
            });
            actions.append(show);
            card.append(actions, where);
          }
          sec.append(card);
        }
        return sec;
      });
    }

    function lastRunLine(run) {
      const words = {completed: 'finished', cancelled: 'was stopped', killed: 'was stopped by force',
        failed: 'did not finish', interrupted: 'was interrupted'};
      const text = `The last run here ${words[run.status] || run.status}, ${date(run.finished || run.started)}`
        + (run.entry ? '.' : ': nothing was kept.');
      const line = el(doc, 'p', 'm-hint rmx-lastrun', text);
      if (!run.entry && run.log) {
        const fold = el(doc, 'details', 'mrc-fold');
        fold.append(el(doc, 'summary', '', 'Console'), el(doc, 'pre', 'm-pre', run.log));
        line.append(fold);
      }
      return line;
    }

    function historyBlock() {
      const box = el(doc, 'div', 'rmx-block');
      const history = view.history || [];
      if (!history.length) {
        box.append(el(doc, 'p', 'm-hint', 'Nothing measured on this config yet.'));
        return box;
      }
      const list = el(doc, 'ol', 'rmx-history');
      for (const entry of history) {
        const item = el(doc, 'li', 'rmx-entry');
        item.dataset.entry = entry.id;
        const fold = el(doc, 'details');
        const summary = el(doc, 'summary', 'rmx-entry-head');
        summary.append(el(doc, 'span', 'rmx-entry-when', date(entry.at)),
          el(doc, 'span', 'rmx-entry-source', sourceText(entry)),
          el(doc, 'span', 'rmx-entry-counts', counts(entry)));
        if (entry.config && entry.config.revision !== undefined) {
          summary.append(el(doc, 'span', 'rmx-entry-rev', `rev ${entry.config.revision}`));
        }
        fold.append(summary);
        const jobs = el(doc, 'ul', 'rmx-entry-jobs');
        for (const job of entry.jobs || []) {
          const li = el(doc, 'li');
          li.append(stateTag(doc, job.state), el(doc, 'span', 'rmx-entry-job', job.title || job.key));
          if (job.summary) li.append(el(doc, 'span', 'rmx-summary', job.summary));
          jobs.append(li);
        }
        fold.append(jobs);
        for (const applied of entry.applied || []) {
          fold.append(el(doc, 'p', 'rmx-applied', appliedText(applied)));
        }
        const where = el(doc, 'div', 'rmx-entry-work');
        const actions = el(doc, 'div', 'rmx-actions');
        if (canApplyGamma(entry)) {
          const applied = (entry.applied || []).some((a) => a.what === 'gamma');
          const apply = button(doc, applied ? 'Apply gamma again' : 'Apply gamma', 'quiet', async () => {
            apply.disabled = true;
            try {
              view = await api('/api/machine-rigs/measurements/apply-gamma', {id: config.id, entry: entry.id});
              error = '';
            } catch (e) {
              error = e.message;
            }
            draw();
          });
          apply.title = 'Fit the gamma from these readings and write it beside the config’s file; the '
            + 'gamma it replaces is kept.';
          actions.append(apply);
        }
        const show = button(doc, 'Report', 'quiet', async () => {
          try {
            const answer = await api(`/api/machine-rigs/measurements/report?id=${encodeURIComponent(config.id)}`
              + `&entry=${encodeURIComponent(entry.id)}`);
            where.replaceChildren(reportBox(doc, jobsOf(answer.report), answer.report, date));
          } catch (e) {
            where.replaceChildren(messageBox(doc, 'error', e.message));
          }
        });
        actions.append(show);
        fold.append(actions, where);
        item.append(fold);
        list.append(item);
      }
      box.append(list);
      return box;
    }

    draw();
    load();
    return section;
  }

  return {
    WORDS, word, rows, counts, reportOf, jobsOf, sentence, sourceText, appliedText, changedSince, lastFor, takenText, canApplyGamma, render,
  };
})();

if (typeof window !== 'undefined') window.RigMeasure = RigMeasure;
