/* Measure rig's checklist and its progress: a module of its own.
 *
 * The pure part (MeasureChoice.*: order, prerequisites, what the rig lacks,
 * what a launch sends, what the queue says) has no DOM, and
 * tests/js/workspace_measure.test.mjs loads it on its own. The two renderers
 * (renderChecklist, renderProgress) draw into a container they are handed and
 * touch nothing else on the page, so any shell can mount them: today's Run
 * experiment form, or a later Run page.
 *
 * The Python side is the authority. The catalog comes from the project's own
 * alhazen (workspace.py _measurement_offer: key, group, title, description,
 * order, needs, requires, provider, inputs, subject); the server refuses a
 * selection the child would refuse (check_measurements); the child decides
 * whether each job can really run on the rig. The hints here only say ahead
 * of time what the rig file already tells.
 *
 * Interface for a shell:
 *   MeasureChoice.create(catalog)            -> state
 *   MeasureChoice.toggle(state, key, on)     -> {state, note}
 *   MeasureChoice.selection(state)           -> keys in run order (what to send)
 *   MeasureChoice.problem(state)             -> why it cannot launch, or ''
 *   MeasureChoice.subjectNeed(state)         -> 'required' | 'optional' | 'none'
 *   MeasureChoice.rigHint(entry, rig)        -> what the rig file says is missing, or ''
 *   MeasureChoice.renderChecklist(el, state, {rig, onToggle, idPrefix, last, document})
 *   MeasureChoice.parameters(state)          -> the selected jobs' parameters to declare
 *   MeasureChoice.inputsToSend(state, values) -> {"<key>.<name>": value} for a launch
 *   MeasureChoice.renderOptions(el, state, options, {available, onChange, idPrefix, document})
 *   MeasureChoice.renderProgress(el, status, {onAnswer, document})
 *
 * Where the prompts are answered ("rig" or "dashboard") and the parameters
 * declared in advance are the launch's `measure_answers` and `measure_inputs`
 * (Rigs page: `answers`, `inputs`); with "dashboard" the queue shows the
 * prompt the run waits on (status.prompt) as a form, and `onAnswer` sends it
 * (POST /api/measure/answer, alhazen.modes.measure_answers).
 */
'use strict';

const MeasureChoice = (() => {
  /* Job states the child writes (alhazen.modes.measure_jobs), with the word
   * and lamp each gets. Only passed and measured are results. */
  const STATES = {
    queued: ['Queued', 'idle'],
    running: ['Running', 'run'],
    waiting: ['Waiting for operator', 'wait'],
    passed: ['Passed', 'ok'],
    measured: ['Measured', 'ok'],
    failed: ['Failed', 'bad'],
    error: ['Error', 'bad'],
    unavailable: ['Unavailable', 'off'],
    cancelled: ['Cancelled', 'off'],
    blocked: ['Not run', 'off'],
  };
  const RESULTS = ['passed', 'measured'];
  const STAND_IN_TRACKERS = ['mouse_sim', 'scripted'];

  function byOrder(a, b) {
    return a.order - b.order || (a.key < b.key ? -1 : a.key > b.key ? 1 : 0);
  }

  function create(catalog, selected = []) {
    const entries = [...(catalog || [])].sort(byOrder);
    const keys = new Set(entries.map((e) => e.key));
    return {entries, selected: new Set(selected.filter((k) => keys.has(k)))};
  }

  function entry(state, key) {
    return state.entries.find((e) => e.key === key);
  }

  /* Ticking a job ticks what it requires; unticking one unticks what
   * requires it. Either way the note says what else changed, so nothing
   * changes behind the reader's back. */
  function toggle(state, key, on) {
    const selected = new Set(state.selected);
    const changed = [];
    if (on) {
      const visit = (k) => {
        if (selected.has(k)) return;
        selected.add(k);
        if (k !== key) changed.push(k);
        (entry(state, k)?.requires || []).forEach(visit);
      };
      visit(key);
    } else {
      const drop = (k) => {
        if (!selected.has(k)) return;
        selected.delete(k);
        if (k !== key) changed.push(k);
        state.entries.filter((e) => (e.requires || []).includes(k)).forEach((e) => drop(e.key));
      };
      drop(key);
    }
    const titles = changed.map((k) => entry(state, k)?.title || k);
    let note = '';
    if (titles.length) note = (on ? 'Also selected, needed first: ' : 'Also cleared, it needs this: ')
      + titles.join(', ');
    return {state: {entries: state.entries, selected}, note};
  }

  function selection(state) {
    return state.entries.filter((e) => state.selected.has(e.key)).map((e) => e.key);
  }

  function problem(state) {
    if (!state.entries.length) return 'This experiment’s alhazen lists no measurements.';
    if (!state.selected.size) return 'Choose at least one measurement.';
    for (const key of state.selected) {
      const missing = (entry(state, key)?.requires || []).filter((k) => !state.selected.has(k));
      if (missing.length) return `${entry(state, key).title} needs ${missing.join(', ')}.`;
    }
    return '';
  }

  function subjectNeed(state) {
    const needs = selection(state).map((k) => entry(state, k).subject || 'none');
    if (needs.includes('required')) return 'required';
    if (needs.includes('optional')) return 'optional';
    return 'none';
  }

  /* What the rig file already says this job will not find (mirrors each
   * job's own unavailable(); the child has the last word). '' = nothing. */
  function rigHint(job, rig) {
    if (!rig) return '';
    const devices = rig.devices || {};
    const needs = job.needs || [];
    if (job.key === 'monitor.colour') return 'No colorimeter support';
    if (needs.includes('display') && rig.display?.backend === 'simulated') {
      return 'Display is simulated';
    }
    if (job.key.startsWith('tracker.') || needs.includes('tracker')) {
      const tracker = devices.eyetracker?.backend;
      if (!tracker) return 'No eye tracker on this rig';
      if (STAND_IN_TRACKERS.includes(tracker)) return `Tracker is the ${tracker} stand-in`;
    }
    if (job.key.startsWith('reward.')) {
      const reward = devices.reward?.backend;
      if (!reward) return 'No reward device on this rig';
      if (reward === 'simulated') return 'Reward is simulated';
    }
    if (job.key === 'neural.stream') {
      const spikes = devices.spikes?.backend;
      if (!spikes) return 'No acquisition configured (devices.spikes)';
      if (spikes === 'simulated') return 'Spike source is simulated';
    }
    return '';
  }

  function groups(state) {
    const out = [];
    for (const e of state.entries) {
      let group = out.find((g) => g.name === e.group);
      if (!group) out.push(group = {name: e.group, entries: []});
      group.entries.push(e);
    }
    return out;
  }

  function stateWord(name) {
    return STATES[name] || [name, 'idle'];
  }

  /* The queue in a few numbers, for a heading. */
  function summary(status) {
    if (!status) return '';
    const jobs = status.jobs || [];
    const results = jobs.filter((j) => RESULTS.includes(j.state)).length;
    const failed = jobs.filter((j) => ['failed', 'error'].includes(j.state)).length;
    const parts = [`${status.done ?? 0} of ${status.total ?? jobs.length} done`];
    if (results) parts.push(`${results} with a result`);
    if (failed) parts.push(`${failed} failed`);
    if (status.stopped) parts.push('stopped');
    return parts.join(' · ');
  }

  /* -------------------------------------------------------------- */
  /* Renderers: each draws into the container it is handed only.     */
  /* -------------------------------------------------------------- */

  function el(doc, tag, className, text) {
    const node = doc.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  /* `idPrefix` keeps two checklists on one page apart (the Run page's and a
   * config's on the Rigs page); `last` maps a key to what its latest
   * measurement on the rig config said ({text, tone: 'ok'|'bad'|'off'}),
   * shown under its description. */
  function renderChecklist(container, state, {rig = null, onToggle = () => {}, note = '',
    idPrefix = 'mx-', last = {}, document: doc = globalThis.document} = {}) {
    container.replaceChildren();
    const order = selection(state);
    for (const group of groups(state)) {
      const block = el(doc, 'div', 'mx-group');
      block.append(el(doc, 'h4', 'mx-group-title', group.name));
      for (const job of group.entries) {
        const id = `${idPrefix}${job.key.replace(/[^a-z0-9-]/g, '-')}`;
        const row = el(doc, 'label', 'mx-item');
        row.htmlFor = id;
        const box = el(doc, 'input');
        box.type = 'checkbox';
        box.id = id;
        box.value = job.key;
        box.checked = state.selected.has(job.key);
        box.addEventListener('change', () => onToggle(job.key, box.checked));
        const text = el(doc, 'span', 'mx-text');
        const title = el(doc, 'span', 'mx-title');
        const position = order.indexOf(job.key);
        if (position >= 0) {
          const step = el(doc, 'span', 'mx-step', String(position + 1));
          step.setAttribute('aria-label', `runs ${position + 1}`);
          title.append(step);
        }
        title.append(el(doc, 'span', '', job.title));
        text.append(title, el(doc, 'span', 'mx-desc', job.description || ''));
        const previous = last && last[job.key];
        if (previous && previous.text) {
          text.append(el(doc, 'span', `mx-last mx-last-${previous.tone || 'off'}`, previous.text));
        }
        const labels = [];
        if (job.subject === 'required') labels.push(['mx-tag', 'subject']);
        if ((job.needs || []).includes('operator')) labels.push(['mx-tag', 'operator input']);
        if (job.provider && job.provider !== 'alhazen') labels.push(['mx-tag', job.provider]);
        const hint = rigHint(job, rig);
        if (hint) {
          row.classList.add('mx-unavailable');
          labels.push(['mx-tag mx-tag-warn', hint]);
        }
        if (labels.length) {
          const tags = el(doc, 'span', 'mx-tags');
          tags.append(...labels.map(([cls, word]) => el(doc, 'span', cls, word)));
          text.append(tags);
        }
        row.append(box, text);
        block.append(row);
      }
      container.append(block);
    }
    const foot = el(doc, 'p', 'mx-order');
    foot.textContent = order.length
      ? `Runs in this order: ${order.map((k) => state.entries.find((e) => e.key === k).title).join(' → ')}`
      : 'Nothing selected: tick the measurements to run, one after another.';
    container.append(foot);
    if (note) container.append(el(doc, 'p', 'mx-note', note));
  }


  /* -------------------------------------------------------------- */
  /* Parameters declared in advance, and where prompts are answered.  */
  /* -------------------------------------------------------------- */

  /* "pulse_ms (ms)" -> {name: 'pulse_ms', unit: 'ms'} */
  function splitInput(text) {
    const raw = String(text || '');
    const space = raw.indexOf(' ');
    if (space < 0) return {name: raw, unit: ''};
    return {name: raw.slice(0, space), unit: raw.slice(space + 1).replace(/^\((.*)\)$/, '$1')};
  }

  /* The selected jobs' parameters, in run order: every input the job lists
   * except the readings it takes while it runs (`results`, e.g. the volume
   * in the beaker). An empty one is asked during the run. */
  function parameters(state) {
    const out = [];
    for (const key of selection(state)) {
      const job = entry(state, key);
      const readings = new Set(job.results || []);
      const fields = (job.inputs || []).map(splitInput).filter((f) => f.name && !readings.has(f.name));
      if (fields.length) out.push({key, title: job.title, fields});
    }
    return out;
  }

  /* What a launch sends as measure_inputs: the non-empty values of the
   * selected jobs' parameters only (a value kept for a job since unticked
   * is not sent). */
  function inputsToSend(state, values) {
    const out = {};
    for (const job of parameters(state)) {
      for (const field of job.fields) {
        const id = `${job.key}.${field.name}`;
        const value = String((values || {})[id] ?? '').trim();
        if (value) out[id] = value;
      }
    }
    return out;
  }

  /* Where prompts are answered and the parameters to declare, for the
   * selected jobs. `options` is {answers: 'rig'|'dashboard', values}; every
   * change calls onChange({answers, values}). `available` false: the
   * experiment's alhazen asks at the rig and takes nothing in advance. */
  function renderOptions(container, state, options, {available = true, onChange = () => {},
    idPrefix = 'mxo-', document: doc = globalThis.document} = {}) {
    container.replaceChildren();
    const answers = options?.answers === 'dashboard' ? 'dashboard' : 'rig';
    const values = {...(options?.values || {})};
    container.hidden = !selection(state).length;
    if (container.hidden) return;
    if (!available) {
      container.append(el(doc, 'p', 'mx-opt-note',
        'Prompts are answered at the rig. Update this experiment’s alhazen to answer them '
        + 'here and declare parameters in advance.'));
      return;
    }
    const where = el(doc, 'div', 'mx-where');
    where.setAttribute('role', 'radiogroup');
    where.setAttribute('aria-label', 'Where prompts are answered');
    where.append(el(doc, 'span', 'mx-where-label', 'Answer prompts'));
    for (const [value, word] of [['rig', 'At the rig'], ['dashboard', 'On this page']]) {
      const label = el(doc, 'label', 'mx-where-choice');
      const radio = el(doc, 'input');
      radio.type = 'radio';
      radio.name = `${idPrefix}answers`;
      radio.value = value;
      radio.checked = answers === value;
      radio.addEventListener('change', () => {
        if (radio.checked) onChange({answers: value, values});
      });
      label.append(radio, el(doc, 'span', '', word));
      where.append(label);
    }
    container.append(where);
    container.append(el(doc, 'p', 'mx-opt-note', answers === 'dashboard'
      ? 'Questions, arming the reward and readings appear here while the run goes. '
        + 'Keys a measurement itself uses (calibration targets, response keys) stay at the rig.'
      : 'Questions and readings are typed on the rig’s screen.'));
    const jobs = parameters(state);
    if (!jobs.length) return;
    const box = el(doc, 'div', 'mx-params');
    box.append(el(doc, 'h4', 'mx-group-title', 'Parameters'));
    box.append(el(doc, 'p', 'mx-opt-note', 'Fill in what you know now; an empty one is asked during the run.'));
    for (const job of jobs) {
      const group = el(doc, 'div', 'mx-param-job');
      group.append(el(doc, 'span', 'mx-param-title', job.title));
      const grid = el(doc, 'div', 'mx-param-grid');
      for (const field of job.fields) {
        const id = `${job.key}.${field.name}`;
        const label = el(doc, 'label', 'mx-param');
        const domId = `${idPrefix}${id.replace(/[^a-z0-9-]/gi, '-')}`;
        label.htmlFor = domId;
        const name = el(doc, 'span', 'mx-param-name', field.name.replace(/_/g, ' '));
        if (field.unit) name.append(el(doc, 'span', 'mx-param-unit', field.unit));
        label.append(name);
        const input = el(doc, 'input');
        input.id = domId;
        input.value = values[id] ?? '';
        input.placeholder = '—';
        input.setAttribute('autocomplete', 'off');
        input.dataset.parameter = id;
        input.addEventListener('input', () => {
          values[id] = input.value;
          onChange({answers, values}, {quiet: true});
        });
        label.append(input);
        grid.append(label);
      }
      group.append(grid);
      box.append(group);
    }
    container.append(box);
  }

  /* The prompt a run waits on, as a form. Built once per prompt id and kept
   * across redraws, so what is being typed survives the next status poll. */
  function promptBox(doc, prompt, onAnswer) {
    const box = el(doc, 'form', 'mx-ask');
    box.setAttribute('aria-label', 'Answer needed');
    box.append(el(doc, 'span', 'mx-ask-label', 'Answer needed'));
    box.append(el(doc, 'p', 'mx-ask-text', prompt.text || ''));
    if (prompt.problem) box.append(el(doc, 'p', 'mx-ask-problem', prompt.problem));
    const status = el(doc, 'p', 'mx-ask-status', '');
    const actions = el(doc, 'div', 'mx-ask-actions');
    const send = async (answer, buttons) => {
      buttons.forEach((b) => { b.disabled = true; });
      status.textContent = 'Sending…';
      try {
        await onAnswer({prompt: prompt.id, ...answer});
        status.textContent = 'Sent. Waiting for the measurement…';
      } catch (e) {
        status.textContent = e?.message || String(e);
        buttons.forEach((b) => { b.disabled = false; });
      }
    };
    if (prompt.kind === 'confirm') {
      const yes = el(doc, 'button', 'primary', 'Yes');
      const no = el(doc, 'button', 'quiet', 'No');
      yes.type = 'button';
      no.type = 'button';
      yes.addEventListener('click', () => send({answer: true}, [yes, no]));
      no.addEventListener('click', () => send({answer: false}, [yes, no]));
      actions.append(yes, no);
    } else {
      const row = el(doc, 'span', 'mx-ask-row');
      const input = el(doc, 'input');
      input.inputMode = 'decimal';
      input.setAttribute('autocomplete', 'off');
      input.setAttribute('aria-label', prompt.text || 'Value');
      const range = prompt.low !== undefined && prompt.high !== undefined
        ? `${prompt.low} to ${prompt.high}` : '';
      input.placeholder = range;
      row.append(input, el(doc, 'span', 'mx-param-unit', prompt.unit || ''));
      const ok = el(doc, 'button', 'primary', 'Send');
      ok.type = 'submit';
      const stop = el(doc, 'button', 'quiet', 'Stop this measurement');
      stop.type = 'button';
      box.addEventListener('submit', (event) => {
        event?.preventDefault?.();
        const value = String(input.value || '').trim();
        if (!value) {
          status.textContent = 'Type the value first.';
          return;
        }
        send({value}, [ok, stop]);
      });
      stop.addEventListener('click', () => send({cancel: true}, [ok, stop]));
      actions.append(row, ok, stop);
      box.mxFocus = input;
    }
    box.append(actions, status);
    return box;
  }

  function renderProgress(container, status, {onAnswer = null,
    document: doc = globalThis.document} = {}) {
    const prompt = status && status.answers === 'dashboard' && onAnswer ? status.prompt : null;
    const kept = container.mxAsk && prompt && container.mxAsk.id === prompt.id ? container.mxAsk : null;
    if (kept) {
      [...container.children].forEach((child) => { if (child !== kept.node) child.remove(); });
    } else {
      container.replaceChildren();
      container.mxAsk = null;
    }
    container.hidden = !status;
    if (!status) return;
    if (prompt && !kept) {
      const node = promptBox(doc, prompt, onAnswer);
      container.mxAsk = {id: prompt.id, node};
      container.append(node);
      node.mxFocus?.focus?.({preventScroll: true});
    }
    const head = el(doc, 'div', 'mx-progress-head');
    head.append(el(doc, 'h3', 'mx-progress-title', 'Measurements'),
      el(doc, 'span', 'mx-progress-count', summary(status)));
    const bar = el(doc, 'div', 'mx-bar');
    const fill = el(doc, 'span', 'mx-bar-fill');
    const total = status.total || (status.jobs || []).length || 1;
    fill.style.width = `${Math.round(100 * (status.done || 0) / total)}%`;
    bar.append(fill);
    const list = el(doc, 'ol', 'mx-queue');
    for (const job of status.jobs || []) {
      const [word, lamp] = stateWord(job.state);
      const item = el(doc, 'li', `mx-job mx-${lamp}`);
      if (job.key === status.current) item.classList.add('mx-current');
      const top = el(doc, 'div', 'mx-job-top');
      top.append(el(doc, 'span', 'mx-job-title', job.title), el(doc, 'span', `mx-state mx-${lamp}`, word));
      item.append(top);
      if (job.waiting_for) {
        const here = status.answers === 'dashboard' && status.prompt && job.key === status.current;
        item.append(el(doc, 'p', 'mx-wait', `${here ? 'Waiting for your answer above' : 'At the rig'}: `
          + job.waiting_for));
      }
      if (job.summary) item.append(el(doc, 'p', 'mx-summary', job.summary));
      list.append(item);
    }
    container.append(head, bar, list);
    if (status.report) container.append(el(doc, 'p', 'mx-report', `Report: ${status.report}`));
  }

  return {
    STATES, create, toggle, selection, problem, subjectNeed, rigHint, groups, summary,
    stateWord, renderChecklist, renderProgress, parameters, inputsToSend, renderOptions,
    splitInput,
  };
})();

if (typeof window !== 'undefined') window.MeasureChoice = MeasureChoice;
