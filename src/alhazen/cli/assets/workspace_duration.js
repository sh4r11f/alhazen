/* The launch's duration estimate, beside the Start button: a module of its own.
 *
 * The Python side is the authority. POST /api/estimate (cli/workspace_estimate.py)
 * asks the project's own alhazen, through the run.py a launch would start
 * (--estimate-duration), how long the launch the form describes would take,
 * and answers with the numbers and the words (modes/estimate.py). This module
 * only asks at the right moments and shows the answer: it never computes a
 * duration itself.
 *
 * Its rules, which the tests hold (tests/js/workspace_duration.test.mjs):
 * - A change to anything that decides the duration (DurationEstimate.signature
 *   of the shell's draft) clears the number at once and shows "Estimating…":
 *   the previous task's number is never shown as if it were current.
 * - Edits in quick succession are asked about once, after they settle
 *   (debounceMs); a request overtaken by a newer one is aborted, and an
 *   answer that arrives for a draft that is no longer the form's is dropped.
 * - A draft the shell cannot send yet (null: parameters still loading, no
 *   project) shows why there is no estimate, not an old one.
 *
 * Interface for a shell:
 *   DurationEstimate.signature(draft)              -> string ('' for null)
 *   DurationEstimate.describe(answer)              -> {state, value, counts, plus, details}
 *     counts: the conditions, the trials of each and the total, e.g.
 *     "72 conditions × 8 trials = 576 trials · 8 blocks" (answers from an
 *     older alhazen carry no per-condition counts: "576 trials · 8 blocks")
 *   DurationEstimate.mount(container, {ask, read, debounceMs, document, timers})
 *       -> {update(), refresh(), dispose(), current()}
 *     ask(draft, signal) -> Promise<answer>   (POST /api/estimate)
 *     read()             -> the draft, or {waiting: 'why'} / null
 */
'use strict';

const DurationEstimate = (() => {
  /* The draft's fields that decide a duration, in a fixed order, so two
   * drafts that differ only in key order are one signature. */
  const FIELDS = [
    'project', 'mode', 'task', 'parameter_set', 'rig', 'trials', 'headless', 'mouse',
    'extra_args', 'parameters_yaml', 'parameters', 'measurements', 'calibration_preset',
    'ladder', 'stage', 'rehearse',
  ];

  function stable(value) {
    if (Array.isArray(value)) return value.map(stable);
    if (value && typeof value === 'object') {
      const out = {};
      Object.keys(value).sort().forEach((k) => { out[k] = stable(value[k]); });
      return out;
    }
    return value;
  }

  function signature(draft) {
    if (!draft || draft.waiting) return '';
    return JSON.stringify(FIELDS.map((f) => [f, stable(draft[f] ?? null)]));
  }

  /* Seconds as a span's bounds read: 0.25 s, 2 s, 1.5–2.5 s. */
  function seconds(x) {
    if (x === null || x === undefined) return '…';
    const r = Math.round(x * 100) / 100;
    return `${r}`;
  }

  function spanText(span) {
    if (span.expected_s !== null && span.min_s === span.max_s) return `${seconds(span.min_s)} s`;
    const range = `${seconds(span.min_s)}–${span.max_s === null ? 'no limit' : seconds(span.max_s)} s`;
    if (span.expected_s !== null) return `${seconds(span.expected_s)} s (${range})`;
    if (span.kind === 'wait') {
      const from = span.min_s > 0 ? `${seconds(span.min_s)}–` : 'up to ';
      return `${from}${seconds(span.max_s)} s, waiting on the subject`;
    }
    return range;
  }

  const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;

  /* What each condition runs, from the answer's per_condition (an alhazen
   * older than these counts sends none, and the line is the total alone):
   * "72 conditions × 8 trials", "24 conditions, 8–16 trials each",
   * "6 conditions, trials decided by the staircase". */
  function conditionsText(counts) {
    const per = counts?.per_condition;
    if (!per) return '';
    const n = counts.conditions;
    if (counts.kind === 'planned') {
      const groups = per.groups || [];
      if (!groups.length || !n) return '';
      if (groups.length === 1) return `${plural(n, 'condition')} × ${plural(groups[0].trials, 'trial')}`;
      return `${plural(n, 'condition')}, ${groups.at(-1).trials}–${groups[0].trials} trials each`;
    }
    const decided = `trials decided by ${per.decided_by || 'the stopping rule'}`;
    return n ? `${plural(n, 'condition')}, ${decided}` : decided;
  }

  function trialsText(counts) {
    const t = counts.trials;
    const hi = counts.trials_max;
    if (hi === t) return plural(t, 'trial');
    if (hi === null || hi === undefined) return `${t}+ trials`;
    return `${t}–${hi} trials`;
  }

  function countsText(counts) {
    if (!counts) return '';
    let text = trialsText(counts);
    const each = conditionsText(counts);
    if (each) text = counts.kind === 'planned' ? `${each} = ${text}` : `${text} · ${each}`;
    if (counts.blocks) text += ` · ${plural(counts.blocks, 'block')}`;
    return text;
  }

  /* A duration in the sum: "50 s", "9 min", "1 h 5 min". */
  function clock(s) {
    if (s < 90) return `${seconds(s)} s`;
    const minutes = Math.round(s / 60);
    if (minutes < 90) return `${minutes} min`;
    return `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
  }

  /* "9 min" and "16 min" read "9–16 min"; unlike units keep both. */
  function spanOf(a, b) {
    const unit = (t) => (t.match(/ \D+$/) || [''])[0];
    return unit(a) === unit(b) ? `${a.slice(0, a.length - unit(a).length)}–${b}` : `${a}–${b}`;
  }

  const range = (lo, hi, text) => (hi === null || hi === undefined
    ? `${text(lo)}+` : (Math.abs(hi - lo) < 0.005 ? text(lo) : spanOf(text(lo), text(hi))));

  /* The sums behind the headline, one per line and nothing else:
   *   "0.5 + 2 + 0–2.5 + 1 = 3.5–6 s"            one trial, span by span
   *   "144 × 3.5–6 s + 50 s rests = 9–16 min"    the session
   * A trial's low end takes each span at its expected (else minimum)
   * length and its high end at its expected (else maximum), as the
   * headline does; what the headline holds beyond the trials is the rests. */
  function mathLines(answer) {
    const per = answer.per_trial;
    const counts = answer.counts;
    const total = answer.seconds;
    if (!per) return [];
    const lines = [];
    let lo = per.min_s;
    let hi = per.max_s;
    if (per.spans) {
      const low = (s) => (s.expected_s ?? s.min_s ?? 0);
      const high = (s) => (s.expected_s ?? s.max_s);
      lo = per.spans.reduce((sum, s) => sum + low(s), 0);
      hi = per.spans.some((s) => high(s) === null || high(s) === undefined)
        ? null : per.spans.reduce((sum, s) => sum + high(s), 0);
      const terms = per.spans.map((s) => range(low(s), high(s), seconds));
      lines.push({label: 'Trial', text: `${terms.join(' + ')} = ${range(lo, hi, seconds)} s`,
        title: per.spans.map((s) => s.label).join(' + ')});
    }
    if (!per.spans) {
      // The trial differs by condition: these are the shortest and longest,
      // which no multiplication turns into the session's total.
      if (lo !== null && lo !== undefined) {
        lines.push({label: 'Trial', text: `${range(lo, hi, seconds)} s, by condition`});
      }
      return lines;
    }
    if (!counts || !total || total.low === null || total.low === undefined) return lines;
    const n = counts.trials;
    // No upper bound on the trials (trials_max null): no sum reaches the total.
    if (counts.trials_max === null) return lines;
    const nMax = counts.trials_max === undefined ? n : counts.trials_max;
    // The session's sum is shown only when it gives the total: what is left
    // over (the rests) must be the same at both ends of the range.
    const restLow = total.low - n * lo;
    const restHigh = hi === null || total.high === null || total.high === undefined
      ? restLow : total.high - nMax * hi;
    if (restLow < -0.5 || Math.abs(restHigh - restLow) > 1) return lines;
    const rests = restLow > 0.5 ? ` + ${clock(restLow)} rests` : '';
    lines.push({label: 'Session',
      text: `${range(n, nMax, (x) => `${x}`)} × ${range(lo, hi, seconds)} s${rests} = ${answer.headline || range(total.low, total.high, clock)}`});
    return lines;
  }

  const STATES = {
    ok: 'ok', partial: 'partial', unknown: 'unknown', 'open-ended': 'open',
    unavailable: 'unavailable', refused: 'refused', error: 'error',
  };

  /* An answer as the page shows it: what goes in the line, and the sections
   * of the disclosure (each a heading and its lines). */
  function describe(answer) {
    if (!answer) return {state: 'none', value: '', counts: '', plus: '', details: []};
    const state = STATES[answer.status] || 'error';
    const details = [];
    const math = mathLines(answer);
    if (math.length) details.push({heading: '', lines: math});
    if (answer.jobs) {
      details.push({
        heading: 'Measurements',
        lines: answer.jobs.map((j) => `${j.title}: ${j.timed_s === null ? 'not timed' : `${seconds(j.timed_s)} s`}`),
      });
    }
    const counts = answer.counts;
    if (answer.reason && state !== 'ok') details.unshift({heading: 'Why', lines: [answer.reason]});
    return {
      state,
      value: answer.headline || '',
      counts: countsText(counts),
      plus: answer.plus || '',
      details,
    };
  }

  function mount(container, options) {
    const doc = options.document || container.ownerDocument;
    // Called through wrappers: the browser's own setTimeout refuses to be
    // called as a method of another object ("Illegal invocation").
    const timers = options.timers || {
      setTimeout: (fn, ms) => setTimeout(fn, ms),
      clearTimeout: (id) => clearTimeout(id),
    };
    const debounceMs = options.debounceMs ?? 350;
    let shown = null;      // signature of the answer on screen ('' none)
    let wanted = '';       // signature of the form now
    let timer = null;
    let inflight = null;   // {signature, controller}
    let answer = null;

    const node = (tag, cls, text) => {
      const el = doc.createElement(tag);
      if (cls) el.className = cls;
      if (text !== undefined) el.textContent = text;
      return el;
    };
    const root = node('section', 'duration');
    root.setAttribute('aria-live', 'polite');
    root.setAttribute('aria-label', 'Estimated session duration');
    const row = node('div', 'duration-row');
    const eyebrow = node('span', 'duration-eyebrow', 'Duration');
    const value = node('span', 'duration-value');
    const counts = node('span', 'duration-counts');
    row.append(eyebrow, value, counts);
    const plus = node('p', 'duration-plus');
    const more = node('details', 'duration-details');
    const summary = node('summary', '', 'Show the math');
    const body = node('div', 'duration-body');
    more.append(summary, body);
    root.append(row, plus, more);
    container.replaceChildren(root);

    function paint(view) {
      root.dataset.state = view.state;
      value.textContent = view.value;
      // " · "-separated parts; each after the first ("8 blocks") stays on
      // one line, so a narrow column breaks between parts, not inside one.
      counts.replaceChildren(...String(view.counts || '').split(' · ').flatMap((part, i) => {
        const span = node('span', i ? 'duration-part' : '', part);
        return i ? [node('span', '', ' · '), span] : [span];
      }));
      counts.hidden = !view.counts;
      plus.textContent = view.plus;
      plus.hidden = !view.plus;
      body.replaceChildren(...view.details.map((section) => {
        const block = node('div', 'duration-section');
        if (section.heading) block.append(node('h4', '', section.heading));
        const list = node('ul');
        section.lines.forEach((line) => {
          if (typeof line === 'string') return list.append(node('li', '', line));
          const item = node('li', 'duration-math');
          if (line.title) item.title = line.title;
          item.append(node('span', 'duration-math-label', line.label), node('code', '', line.text));
          return list.append(item);
        });
        block.append(list);
        return block;
      }));
      more.hidden = !view.details.length;
    }

    function pending(text) {
      paint({state: 'pending', value: text, counts: '', plus: '', details: []});
    }

    async function ask(draft, sig) {
      if (inflight) inflight.controller.abort();
      const controller = new AbortController();
      inflight = {signature: sig, controller};
      try {
        const result = await options.ask(draft, controller.signal);
        if (sig !== wanted) return;          // overtaken: the form moved on
        answer = result;
        shown = sig;
        paint(describe(result));
      } catch (e) {
        if (controller.signal.aborted || sig !== wanted) return;
        answer = null;
        shown = sig;
        paint({state: 'error', value: 'No estimate', counts: '', plus: '',
          details: [{heading: 'Why', lines: [e.message || String(e)]}]});
      } finally {
        if (inflight && inflight.controller === controller) inflight = null;
      }
    }

    /* The page's form must keep working whatever happens here: a fault in
     * the estimate is shown in its own box (and the console), never thrown
     * into the shell that called. */
    function update(force = false) {
      try {
        change(force);
      } catch (e) {
        if (timer) timers.clearTimeout(timer);
        timer = null;
        wanted = '';
        if (typeof console !== 'undefined') console.error('duration estimate:', e);
        paint({state: 'error', value: 'No estimate', counts: '', plus: '',
          details: [{heading: 'Why', lines: [`The page could not ask: ${e.message || e}`]}]});
      }
    }

    function change(force) {
      const draft = options.read();
      if (!draft || draft.waiting) {
        wanted = '';
        if (timer) timers.clearTimeout(timer);
        timer = null;
        if (inflight) inflight.controller.abort();
        inflight = null;
        answer = null;
        shown = null;
        if (draft && draft.waiting) pending(draft.waiting);
        else paint({state: 'none', value: '', counts: '', plus: '', details: []});
        return;
      }
      const sig = signature(draft);
      if (!force && sig === wanted) return;  // nothing that decides it changed
      wanted = sig;
      // Cleared at once: the number on screen belongs to another form.
      answer = null;
      shown = null;
      pending('Estimating…');
      if (timer) timers.clearTimeout(timer);
      if (inflight && inflight.signature !== sig) {
        inflight.controller.abort();
        inflight = null;
      }
      timer = timers.setTimeout(() => {
        timer = null;
        ask(draft, sig);
      }, debounceMs);
    }

    function dispose() {
      if (timer) timers.clearTimeout(timer);
      if (inflight) inflight.controller.abort();
      container.replaceChildren();
    }

    paint({state: 'none', value: '', counts: '', plus: '', details: []});
    return {
      update: () => update(false),
      refresh: () => update(true),
      dispose,
      current: () => ({signature: shown, answer}),
    };
  }

  return {signature, describe, mount, spanText, countsText, conditionsText};
})();

if (typeof window !== 'undefined') window.DurationEstimate = DurationEstimate;
