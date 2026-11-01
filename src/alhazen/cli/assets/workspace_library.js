/* Alhazen experiment workspace — the library: the owner's copies on a
 * platform (an Experiment Platform host, or Mana), downloaded on demand.
 *
 * Served beside workspace.js (dashboard.py; GET /api/library, POST
 * /api/library/refresh and /api/library/download, workspace_library.py).
 * It loads after workspace.js (both deferred, in order) and starts itself
 * with that page's helpers (pageHelpers()); it then
 * draws two places it owns:
 *
 *   #library-nav   the sidebar, below the registered experiments: every copy
 *                  in the library that is not registered here, with its state
 *                  (Not downloaded, On this machine, Downloading…) and its one
 *                  action;
 *   #library-home  the Experiments page: the whole library with each copy's
 *                  disk state, saved sessions and actions, and the question a
 *                  download asks when a folder already holds other files and
 *                  data (Update the files, keep the data / Keep as it is).
 *
 * A registered copy is an ordinary experiment in the sidebar; the library
 * only adds what is not here yet. Nothing is downloaded without a click.
 *
 * Every registered experiment is also marked with its place in the library
 * (`local` in the answer, decorate()): Only on this machine, In your
 * library, Shared or Published. The marks go where workspace.js and
 * workspace_manage.js drew the experiment: an icon beside its title in the
 * sidebar, a mark and an Upload action on its Experiments-page row, and a
 * Platform block on its General page (.m-platform-slot) that previews what
 * an upload sends (GET /api/library/upload: the last commit, or the files
 * with uncommitted changes when the reader chooses so) and sends it (POST
 * /api/library/upload). An upload becomes a private listing in the account;
 * publishing it stays on the platform. A platform that takes no uploads
 * (Mana's library today) says so instead of offering the button.
 *
 * The page keeps asking while no library is connected, so a connection made
 * while it is open (alhazen library connect, the form below, or Mana's kit
 * writing library.json) shows up without a reload; the server reads the list
 * in the background the first time it sees a connection and says so
 * (`refreshing`), and the page asks often until that read is done. Without a
 * connection, the Experiments page offers the form: the platform's address
 * and a machine token from its Machines page (POST /api/library/connect).
 */
'use strict';

(function () {
  const POLL_BUSY_MS = 1500;
  const POLL_IDLE_MS = 20000;
  // No library yet: ask now and then whether one was connected meanwhile.
  const POLL_UNCONNECTED_MS = 5000;
  const STAGE_WORDS = {
    checking: 'Checking this machine',
    fetching: 'Downloading the files',
    writing: 'Writing the files',
    building: 'Building the environment',
    registering: 'Registering',
  };

  let h = null;          // the page's helpers (pageHelpers() in workspace.js)
  let data = null;       // the last /api/library answer
  let timer = null;
  let signature = '';
  const asked = new Set();      // copies whose download this tab started
  const kept = new Set();       // conflicts the reader chose to leave as they are
  let refreshing = false;
  let connectOpen = false;      // the connection form is shown
  let connecting = false;
  let connectError = '';

  function $(id) { return document.getElementById(id); }

  /* An experiment's place in the library: the words the page shows and the
   * icon that stands for them in the sidebar. */
  const PLACES = {
    local: {words: 'Only on this machine', icon: 'local'},
    library: {words: 'In your library', icon: 'library'},
    shared: {words: 'Shared', icon: 'shared'},
    published: {words: 'Published', icon: 'published'},
    uploading: {words: 'Uploading…', icon: 'uploading'},
  };
  const ICONS = {
    local: ['M3.5 4.5h13a1 1 0 0 1 1 1v8h-15v-8a1 1 0 0 1 1-1z', 'M1 15.5h18'],
    library: ['M6.2 15.5h8.1a3.4 3.4 0 0 0 .5-6.77 4.8 4.8 0 0 0-9.3 1.1 2.9 2.9 0 0 0 .7 5.67z'],
    shared: ['M7 9.2a2.6 2.6 0 1 0 0-5.2 2.6 2.6 0 0 0 0 5.2z', 'M2 16.5c.5-3 2.4-4.6 5-4.6s4.5 1.6 5 4.6',
      'M13.8 9.6a2.1 2.1 0 1 0 0-4.2', 'M14.6 12c1.9.3 3.2 1.8 3.6 4.5'],
    published: ['M10 17.5a7.5 7.5 0 1 0 0-15 7.5 7.5 0 0 0 0 15z', 'M2.5 10h15',
      'M10 2.5c2 2.1 3 4.6 3 7.5s-1 5.4-3 7.5c-2-2.1-3-4.6-3-7.5s1-5.4 3-7.5z'],
    uploading: ['M10 16V5', 'M5.5 9.5 10 5l4.5 4.5'],
  };
  const REASONS = {secret: 'credentials', data: 'session data', environment: 'environments and caches'};
  let previews = {};        // project id -> {key, answer, at, loading}
  const uncommitted = {};   // project id -> the reader chose to include uncommitted changes
  const againOpen = {};     // project id -> the reader opened "Upload a new version"

  function stateOf(item) {
    const job = item.job;
    if (job && job.status === 'running') return {key: 'busy', words: (STAGE_WORDS[job.stage] || 'Working') + '…'};
    if (job && job.status === 'conflict' && !kept.has(item.id)) return {key: 'ask', words: 'Needs your answer'};
    if (job && job.status === 'failed') return {key: 'bad', words: 'Download failed'};
    if (item.uploaded) return {key: 'ok', words: 'Uploaded from this machine'};
    if (!item.downloadable) return {key: 'idle', words: 'No revision yet'};
    const disk = item.disk;
    if (disk.state === 'absent') return {key: 'idle', words: 'Not downloaded'};
    if (disk.state === 'current') return {key: 'ok', words: item.project ? 'On this machine' : 'On this machine, not set up'};
    if (disk.state === 'outdated') return {key: 'warn', words: 'Newer revision in the library'};
    return {key: 'warn', words: 'Folder of unknown version'};
  }

  function actionOf(item) {
    const job = item.job;
    if (item.uploaded || !item.downloadable || (job && job.status === 'running')) return null;
    const disk = item.disk;
    if (disk.state === 'absent') return 'Download';
    if (disk.state === 'current') return item.project ? null : 'Set up';
    if (disk.state === 'outdated') return 'Update';
    return 'Check and set up';
  }

  function sessions(n) { return `${n} saved session${n === 1 ? '' : 's'}`; }

  /** Where experiment `pid` is in the library: {key, words, place}, or null
   *  when that cannot be said (no library, or it was not read yet). */
  function placeOf(answer, pid) {
    if (!answer || !answer.configured || !answer.local) return null;
    const job = (answer.uploads || {})[pid];
    if (job && job.status === 'running') return {key: 'uploading', words: PLACES.uploading.words, place: null};
    const place = answer.local[pid];
    if (!place || !PLACES[place.state]) return null;
    return {key: place.state, words: PLACES[place.state].words, place};
  }

  /** What may be done with experiment `pid` from here: 'upload' (only on this
   *  machine), 'again' (uploaded from here before: a new version), or null. */
  function uploadActionOf(answer, pid) {
    const at = placeOf(answer, pid);
    if (!at || !answer.upload || !answer.upload.available) return null;
    if (at.key === 'local') return 'upload';
    if (at.place && at.place.via === 'upload') return 'again';
    return null;
  }

  /** "12 files, 48 kB": the size of what an upload sends. */
  function sizeText(files, bytes) {
    const size = bytes >= 1e6 ? `${(bytes / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1e3))} kB`;
    return `${files} file${files === 1 ? '' : 's'}, ${size}`;
  }

  /** What an upload leaves out, by reason: "Left out: .env (credentials); 3 files (session data)". */
  function withheldText(withheld) {
    // Environments and caches are never part of an experiment; naming them is noise.
    const shown = (withheld || []).filter((w) => w.reason !== 'environment');
    if (!shown.length) return '';
    const by = {};
    for (const w of shown) (by[w.reason] = by[w.reason] || []).push(w.path);
    const parts = Object.entries(by).map(([reason, paths]) => {
      const what = paths.length === 1 ? paths[0] : `${paths.length} files`;
      return `${what} (${REASONS[reason] || reason})`;
    });
    return `Left out: ${parts.join('; ')}.`;
  }

  /** How long until the page asks again (ms), from the last answer. */
  function nextPoll(answer) {
    if (!answer || !answer.configured) return POLL_UNCONNECTED_MS;
    const busy = answer.refreshing || answer.items.some((x) => x.job && x.job.status === 'running')
      || Object.values(answer.uploads || {}).some((j) => j && j.status === 'running');
    return busy ? POLL_BUSY_MS : POLL_IDLE_MS;
  }

  /** The list just arrived (a background read finished, a connection
   * appeared): copies on disk may have been registered meanwhile. */
  function arrived(before, after) {
    if (!after || !after.configured) return false;
    if (!before || !before.configured) return !after.refreshing && after.fetched != null;
    return !!before.refreshing && !after.refreshing;
  }

  async function load() {
    data = await h.api('/api/library');
    draw();
    schedule();
  }

  async function refresh() {
    if (refreshing) return;
    refreshing = true;
    try {
      data = await h.api('/api/library/refresh', {});
      // A copy on disk with data may have been registered just now.
      h.refresh();
    } catch (e) {
      // The page keeps the last list and says why it is old.
      data = await h.api('/api/library');
      if (!data.error) data.error = e.message;
    } finally {
      refreshing = false;
    }
    draw();
    schedule();
  }

  function schedule() {
    clearTimeout(timer);
    timer = setTimeout(() => {
      const previous = data;
      const before = new Set((data && data.items || []).filter((x) => x.job && x.job.status === 'running').map((x) => x.id));
      h.api('/api/library').then((next) => {
        data = next;
        const finished = data.items.filter((x) => before.has(x.id) && x.job && x.job.status !== 'running');
        draw();
        schedule();
        if (arrived(previous, data)) h.refresh();
        if (finished.length) whenFinished(finished);
      }).catch((e) => { h.error(e.message); schedule(); });
    }, nextPoll(data));
  }

  /* A download this tab asked for that finished: show the new experiment's
   * Run page once the workspace lists it. */
  async function whenFinished(items) {
    h.refresh();
    for (const item of items) {
      if (item.job.status === 'done' && asked.has(item.id) && item.project) {
        asked.delete(item.id);
        await h.navigate(item.project, 'run');
      }
    }
  }

  async function download(item, replace) {
    h.error('');
    kept.delete(item.id);
    asked.add(item.id);
    try {
      await h.api('/api/library/download', {id: item.id, replace: !!replace});
    } catch (e) {
      asked.delete(item.id);
      h.error(e.message);
    }
    data = await h.api('/api/library');
    draw();
    schedule();
  }

  async function connect(form) {
    const url = form.querySelector('[name="url"]').value.trim();
    const token = form.querySelector('[name="token"]').value.trim();
    const label = form.querySelector('[name="label"]').value.trim();
    if (!url) { connectError = 'Give the platform’s address.'; draw(); return; }
    connecting = true;
    connectError = '';
    draw();
    try {
      data = await h.api('/api/library/connect', {url, token, label});
      connectOpen = false;
      formEl = null;
      h.refresh();
    } catch (e) {
      connectError = e.message;
    } finally {
      connecting = false;
    }
    signature = '';
    draw();
    schedule();
  }

  /* The connection form: the platform's address and a machine token. One
   * element while it is open, so a redraw (a poll, a download's progress)
   * never clears what is being typed; only its message and button change. */
  let formEl = null;
  function connectForm() {
    if (!formEl) formEl = buildForm();
    const message = formEl.querySelector('.library-connect-message');
    message.textContent = connectError;
    message.hidden = !connectError;
    const go = formEl.querySelector('button[type="submit"]');
    go.textContent = connecting ? 'Connecting…' : 'Connect';
    go.disabled = connecting;
    return formEl;
  }

  function closeForm() { connectOpen = false; connectError = ''; formEl = null; draw(); }

  function buildForm() {
    const form = h.node('form', 'library-connect');
    form.noValidate = true;
    const field = (name, label, type, hint, placeholder) => {
      const wrap = h.node('label', 'library-field');
      const input = h.node('input', '');
      input.name = name;
      input.type = type;
      input.autocomplete = 'off';
      input.spellcheck = false;
      if (placeholder) input.placeholder = placeholder;
      wrap.append(h.node('span', 'library-field-label', label), input);
      if (hint) wrap.append(h.node('span', 'library-field-hint', hint));
      return wrap;
    };
    form.append(
      field('url', 'Platform address', 'url', '', 'https://platform.example.org'),
      field('token', 'Machine token', 'password', 'Make one on the platform’s Machines page. A local platform’s link with #token= needs none.', ''),
      field('label', 'Name on this page', 'text', '', 'Library'),
    );
    const message = h.node('p', 'library-error library-connect-message', '');
    message.setAttribute('role', 'alert');
    message.hidden = true;
    form.append(message);
    const actions = h.node('div', 'library-connect-actions');
    const go = h.node('button', 'primary', 'Connect');
    go.type = 'submit';
    const cancel = h.node('button', '', 'Cancel');
    cancel.type = 'button';
    cancel.addEventListener('click', () => closeForm());
    actions.append(go, cancel);
    form.append(actions);
    form.addEventListener('submit', (e) => { e.preventDefault(); connect(form); });
    return form;
  }

  /* ---------------------------------------------------------------- sidebar */
  function navItem(item) {
    const st = stateOf(item);
    const group = h.node('div', 'nav-group library-nav-item');
    group.dataset.copy = item.id;
    const row = h.node('div', 'library-nav-row');
    const text = h.node('div', 'library-nav-text');
    text.append(h.node('span', 'library-nav-title', item.title), h.node('span', `library-nav-state ls-${st.key}`, st.words));
    row.append(text);
    const act = actionOf(item);
    if (act) {
      const b = h.node('button', 'library-nav-action', act === 'Download' ? 'Download' : act === 'Update' ? 'Update' : 'Set up');
      b.type = 'button';
      b.setAttribute('aria-label', `${act}: ${item.title}`);
      b.addEventListener('click', () => {
        if (item.disk.state !== 'absent' && item.disk.data.sessions) {
          // A folder with data: the Experiments page asks first.
          showOnHome(item.id);
        } else {
          download(item, false);
        }
      });
      row.append(b);
    } else if (st.key === 'ask' || st.key === 'bad') {
      const b = h.node('button', 'library-nav-action', 'Details');
      b.type = 'button';
      b.addEventListener('click', () => showOnHome(item.id));
      row.append(b);
    }
    group.append(row);
    return group;
  }

  async function showOnHome(id) {
    await h.navigate(null, null);
    const row = document.querySelector(`#library-home [data-copy="${CSS.escape(id)}"]`);
    if (row) { row.scrollIntoView({block: 'center'}); row.querySelector('button')?.focus(); }
  }

  function drawNav() {
    const nav = $('library-nav');
    if (!nav) return;
    const items = data && data.configured ? data.items.filter((x) => !x.project) : [];
    const parts = [];
    if (data && data.configured && (items.length || data.error)) {
      const head = h.node('div', 'library-nav-head');
      head.append(h.node('span', 'library-nav-label', `Library · ${data.source ? data.source.label : ''}`));
      parts.push(head);
      if (data.error) parts.push(h.node('p', 'library-nav-error', 'Not reachable now'));
      for (const item of items) parts.push(navItem(item));
    }
    nav.replaceChildren(...parts);
    if (parts.length) $('nav-experiment').hidden = false;
  }

  /* ---------------------------------------------------------------- Experiments page */
  function homeRow(item) {
    const st = stateOf(item);
    const row = h.node('div', `library-row ls-row-${st.key}`);
    row.dataset.copy = item.id;
    const main = h.node('div', 'library-main');
    const title = h.node('div', 'library-title', item.title);
    const sub = [];
    if (item.from && item.from !== item.title) sub.push(`From ${item.from}${item.by ? ' by ' + item.by : ''}`);
    else if (item.by) sub.push(`By ${item.by}`);
    if (item.revision) sub.push(`revision ${item.revision}`);
    main.append(title, h.node('div', 'library-sub', sub.join(' · ')));
    const disk = item.disk;
    const facts = [];
    if (disk.state !== 'absent') facts.push(disk.path);
    if (disk.data.sessions) facts.push(sessions(disk.data.sessions) + (disk.data.folders.length ? ` in ${disk.data.folders.join(', ')}` : ''));
    if (disk.state === 'outdated' && disk.marker) facts.push(`folder holds revision ${disk.marker.bundle}`);
    if (facts.length) main.append(h.node('div', 'library-disk', facts.join(' · ')));
    const job = item.job;
    if (job && job.status === 'done' && job.message && disk.state === 'current') main.append(h.node('div', 'library-note ls-ok', job.message));
    if (job && job.status === 'failed') main.append(h.node('div', 'library-note ls-bad', job.message));
    const side = h.node('div', 'library-side');
    side.append(h.node('span', `library-state ls-${st.key}`, st.words));
    const actions = h.node('div', 'library-actions');
    if (item.project) actions.append(h.link('library-open', 'Open', item.project, 'run'));
    const act = actionOf(item);
    if (act && !(job && job.status === 'conflict' && !kept.has(item.id))) {
      const b = h.node('button', act === 'Download' || act === 'Set up' ? 'primary library-go' : 'library-go', act);
      b.type = 'button';
      b.addEventListener('click', () => {
        if (disk.state !== 'absent' && disk.data.sessions && disk.state !== 'current') ask(row, item);
        else download(item, false);
      });
      actions.append(b);
    }
    side.append(actions);
    row.append(main, side);
    if (job && job.status === 'conflict' && !kept.has(item.id)) row.append(question(item, job.message));
    return row;
  }

  /* The question a folder with data asks before its files change. */
  function question(item, message) {
    const box = h.node('div', 'library-question');
    box.setAttribute('role', 'group');
    box.setAttribute('aria-label', `Update ${item.title}?`);
    const disk = item.disk;
    const n = disk.data.sessions;
    box.append(
      h.node('p', 'library-question-text', message || `${disk.path} holds ${sessions(n)}.`),
      h.node('p', 'library-question-detail', 'Updating writes this revision’s files over the old ones and deletes nothing: the saved sessions, the environment and any file you added stay. Keeping it leaves the folder exactly as it is.'),
    );
    const buttons = h.node('div', 'library-question-actions');
    const go = h.node('button', 'primary', 'Update the files, keep the data');
    go.type = 'button';
    go.addEventListener('click', () => download(item, true));
    const keep = h.node('button', '', 'Keep as it is');
    keep.type = 'button';
    keep.addEventListener('click', () => { kept.add(item.id); draw(); });
    buttons.append(go, keep);
    box.append(buttons);
    return box;
  }

  function ask(row, item) {
    if (row.querySelector('.library-question')) return;
    const box = question(item, `${item.disk.path} holds ${item.disk.state === 'outdated' ? 'revision ' + item.disk.marker.bundle : 'files this library did not write'} and ${sessions(item.disk.data.sessions)}.`);
    row.append(box);
    box.querySelector('button').focus();
  }

  function drawUnconnected(home) {
    const head = h.node('div', 'library-head');
    const words = h.node('div', 'library-head-text');
    words.append(
      h.node('h2', '', 'Library'),
      h.node('p', 'library-source', 'Connect this dashboard to your library on an Experiment Platform to list your copies here and download one when you run it.'),
    );
    head.append(words);
    if (!connectOpen) {
      const open = h.node('button', '', 'Connect a library');
      open.type = 'button';
      open.addEventListener('click', () => {
        connectOpen = true;
        draw();
        home.querySelector('input[name="url"]')?.focus();
      });
      head.append(open);
    }
    home.replaceChildren(head, ...(connectOpen ? [connectForm()] : []));
  }

  function drawHome() {
    const home = $('library-home');
    if (!home) return;
    if (!data) { home.hidden = true; home.replaceChildren(); return; }
    home.hidden = false;
    if (!data.configured) { drawUnconnected(home); return; }
    const head = h.node('div', 'library-head');
    const words = h.node('div', 'library-head-text');
    words.append(h.node('h2', '', 'Library'));
    if (data.source) words.append(h.node('p', 'library-source', `Your copies on ${data.source.label}. Downloads go to ${data.source.copies}.`));
    const busy = refreshing || data.refreshing;
    const again = h.node('button', '', busy ? 'Refreshing…' : 'Refresh');
    again.type = 'button';
    again.disabled = busy;
    again.addEventListener('click', () => refresh());
    const tools = h.node('div', 'library-head-actions');
    const other = h.node('button', 'quiet', connectOpen ? 'Close' : 'Connect another');
    other.type = 'button';
    other.addEventListener('click', () => { if (connectOpen) closeForm(); else { connectOpen = true; draw(); } });
    tools.append(other, again);
    head.append(words, tools);
    const parts = [head];
    if (connectOpen) parts.push(connectForm());
    if (data.error) parts.push(h.node('p', 'library-error', data.error));
    if (!data.items.length && !data.error) parts.push(h.node('p', 'library-empty', data.fetched ? 'Your library is empty. Add experiments to it on the platform.' : 'Loading the library…'));
    if (data.items.length) {
      const list = h.node('div', 'library-list');
      list.append(...data.items.map(homeRow));
      parts.push(list);
    }
    home.replaceChildren(...parts);
  }

  /* ---------------------------------------------------------------- places */
  function icon(name) {
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('viewBox', '0 0 20 20');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    svg.classList.add('lib-icon');
    for (const d of ICONS[name] || []) {
      const path = document.createElementNS(ns, 'path');
      path.setAttribute('d', d);
      svg.append(path);
    }
    return svg;
  }

  /** The mark of a place: an icon, and its words (hidden in the sidebar). */
  function mark(at, className, withWords) {
    const box = h.node('span', `${className} lp-${at.key}`);
    box.title = at.words + (at.place && at.place.version ? ` · v${at.place.version}` : '');
    box.append(icon(PLACES[at.key].icon), h.node('span', withWords ? 'lib-words' : 'lib-sr', at.words));
    return box;
  }

  /** Mark every experiment workspace.js and workspace_manage.js drew. */
  function decorate() {
    for (const group of document.querySelectorAll('#experiment-nav .nav-group[data-project]')) {
      const toggle = group.querySelector('.nav-group-toggle');
      if (!toggle) continue;
      toggle.querySelector('.lib-place')?.remove();
      const at = placeOf(data, group.dataset.project);
      if (at) toggle.querySelector('.nav-group-title')?.after(mark(at, 'lib-place', false));
    }
    for (const row of document.querySelectorAll('#home-list .m-exp[data-project]')) decorateRow(row);
    for (const slot of document.querySelectorAll('.m-platform-slot[data-project]')) drawPlatform(slot);
  }

  function decorateRow(row) {
    const pid = row.dataset.project;
    row.querySelector('.lib-chip')?.remove();
    row.querySelector('.lib-row-upload')?.remove();
    const at = placeOf(data, pid);
    if (!at) return;
    const chip = mark(at, 'lib-chip', true);
    const link = at.place && at.place.link;
    if (link) {
      const a = h.node('a', chip.className);
      a.href = link;
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      a.title = `${at.words}: open it on ${data.source ? data.source.label : 'the platform'}`;
      a.append(...chip.childNodes);
      row.querySelector('.m-exp-status')?.append(a);
    } else {
      row.querySelector('.m-exp-status')?.append(chip);
    }
    if (uploadActionOf(data, pid) === 'upload') {
      const b = h.node('button', 'm-action lib-row-upload', 'Upload');
      b.type = 'button';
      b.title = 'Upload to my account as a private listing';
      b.setAttribute('aria-label', `Upload ${row.querySelector('.m-exp-name')?.textContent || 'this experiment'} to my account`);
      b.addEventListener('click', () => quickUpload(pid, b));
      const actions = row.querySelector('.m-exp-actions');
      actions?.insertBefore(b, actions.firstChild);
    }
  }

  /** The row's Upload: the last commit at once when the folder has no
   *  uncommitted changes; otherwise the General page, which asks which. */
  async function quickUpload(pid, button) {
    h.error('');
    button.disabled = true;
    try {
      const answer = await preview(pid, false, true);
      if (answer.error) { h.error(answer.error); return; }
      if (answer.changes || answer.tooLarge) { await h.navigate(pid, 'general'); return; }
      await startUpload(pid, false);
    } catch (e) {
      h.error(e.message);
    } finally {
      button.disabled = false;
    }
  }

  async function preview(pid, withChanges, fresh) {
    const key = `${pid}:${withChanges ? 1 : 0}`;
    const known = previews[pid];
    if (!fresh && known && known.key === key && known.answer && Date.now() - known.at < 15000) return known.answer;
    previews[pid] = {key, answer: known && known.key === key ? known.answer : null, at: Date.now(), loading: true};
    try {
      const answer = await h.api(`/api/library/upload?project=${encodeURIComponent(pid)}&uncommitted=${withChanges ? 1 : 0}`);
      previews[pid] = {key, answer, at: Date.now(), loading: false};
      return answer;
    } catch (e) {
      previews[pid] = {key, answer: {error: e.message}, at: Date.now(), loading: false};
      throw e;
    }
  }

  async function startUpload(pid, withChanges) {
    h.error('');
    try {
      await h.api('/api/library/upload', {project: pid, uncommitted: !!withChanges});
    } catch (e) {
      h.error(e.message);
    }
    data = await h.api('/api/library');
    signature = '';
    draw();
    schedule();
  }

  /* ---------------------------------------------------------------- General */
  /** The General page's Platform block: where the experiment is, and the
   *  upload with what it sends. Redrawn only when what it shows changed. */
  function drawPlatform(slot) {
    const pid = slot.dataset.project;
    const at = placeOf(data, pid);
    const action = uploadActionOf(data, pid);
    const job = data && data.uploads ? data.uploads[pid] : null;
    const withChanges = !!uncommitted[pid];
    const known = previews[pid];
    const wanted = `${pid}:${withChanges ? 1 : 0}`;
    const shown = known && known.key === wanted ? known.answer : null;
    const wants = action === 'upload' || (action === 'again' && againOpen[pid]);
    if (wants && !(job && job.status === 'running') && (!known || known.key !== wanted || (!known.loading && Date.now() - known.at > 15000))) {
      preview(pid, withChanges, false).then(() => drawPlatform(slot)).catch(() => drawPlatform(slot));
    }
    const sig = JSON.stringify([at, action, !!againOpen[pid], job, withChanges, shown, data && data.upload, data && data.configured, data && data.source && data.source.label]);
    if (slot.dataset.sig === sig) return;
    slot.dataset.sig = sig;
    const parts = [h.node('h4', 'lib-general-title', 'Platform')];
    const line = h.node('div', 'lib-general-line');
    if (!data || !data.configured) {
      line.append(h.node('span', 'lib-general-note', 'No library is connected. '), h.link('lib-general-link', 'Connect one on the Experiments page', null, null), h.node('span', '', ' to upload this experiment to your account.'));
      slot.replaceChildren(...parts, line);
      return;
    }
    if (!at) {
      line.append(h.node('span', 'lib-general-note', data.error ? `${data.source ? data.source.label : 'The library'} is not reachable now.` : 'Checking your library…'));
      slot.replaceChildren(...parts, line);
      return;
    }
    line.append(mark(at, 'lib-chip', true));
    const place = at.place;
    const label = data.source ? data.source.label : 'the platform';
    if (place && place.version) line.append(h.node('span', 'lib-general-meta', `v${place.version}`));
    if (place && place.link) {
      const a = h.node('a', 'lib-general-link', at.key === 'published' ? 'Open the listing' : 'Open on the platform');
      a.href = place.link;
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      line.append(a);
    }
    parts.push(line);
    const explain = {
      local: action ? `Not in your library on ${label}. Upload it to keep it in your account and publish it from there.` : `Not in your library on ${label}.`,
      library: `A private copy in your account on ${label}: only you can see it. Publish it to the marketplace from the platform.`,
      shared: `In your account on ${label}, shared with the people you chose. A new upload updates your copy; publish it on ${label} to update the listing.`,
      published: `On the marketplace of ${label}: everyone there can find it. A new upload updates your copy; publish it on ${label} to update the listing.`,
    }[at.key];
    if (explain) parts.push(h.node('p', 'lib-general-text', explain));
    if (job && job.status === 'running') {
      parts.push(h.node('p', 'lib-general-text ls-busy', job.stage === 'sending' ? `Sending to ${label}…` : 'Packing the files…'));
    } else if (job && job.status === 'failed') {
      parts.push(h.node('p', 'lib-general-text ls-bad', `Upload failed: ${job.message}`));
    } else if (job && job.status === 'done' && job.message) {
      parts.push(h.node('p', 'lib-general-text ls-ok', job.message));
      const left = withheldText(job.withheld);
      if (left) parts.push(h.node('p', 'lib-general-hint', left));
    }
    if (!action && at.key === 'local' && data.upload && !data.upload.available) {
      parts.push(h.node('p', 'lib-general-hint', data.upload.reason || 'Not available with this library.'));
    }
    if (action === 'again' && !againOpen[pid] && !(job && job.status === 'running')) {
      // Uploaded before: the form waits behind one quiet button.
      const open = h.node('button', 'lib-again', 'Upload a new version…');
      open.type = 'button';
      open.addEventListener('click', () => { againOpen[pid] = true; decorate(); slot.querySelector('input, .lib-upload-go')?.focus(); });
      parts.push(open);
    } else if (action && !(job && job.status === 'running')) {
      parts.push(uploadForm(pid, action, shown, withChanges));
    }
    slot.replaceChildren(...parts);
  }

  function uploadForm(pid, action, shown, withChanges) {
    const box = h.node('div', 'lib-upload');
    if (!shown) {
      box.append(h.node('p', 'lib-general-hint', 'Reading the folder…'));
      return box;
    }
    if (shown.error) {
      box.append(h.node('p', 'lib-general-text ls-bad', shown.error));
      return box;
    }
    const commit = shown.commit ? shown.commit.slice(0, 7) : '';
    if (shown.changes || withChanges) {
      const n = shown.changes;
      box.append(h.node('p', 'lib-general-text', `${n} file${n === 1 ? '' : 's'} changed since the last commit${shown.changed && shown.changed.length ? ': ' + shown.changed.slice(0, 5).join(', ') + (n > 5 ? '…' : '') : ''}.`));
      const group = h.node('div', 'lib-choice');
      group.setAttribute('role', 'radiogroup');
      group.setAttribute('aria-label', 'What to upload');
      const option = (value, text) => {
        const wrap = h.node('label', 'lib-choice-item');
        const input = h.node('input', '');
        input.type = 'radio';
        input.name = `lib-upload-${pid}`;
        input.checked = withChanges === value;
        input.addEventListener('change', () => { uncommitted[pid] = value; decorate(); });
        wrap.append(input, h.node('span', '', text));
        return wrap;
      };
      group.append(option(false, `Last commit (${commit})`), option(true, 'Include uncommitted changes'));
      box.append(group);
    }
    const what = shown.kind === 'folder' ? 'The folder’s files' : shown.kind === 'worktree' ? `Commit ${commit} with uncommitted changes` : `Commit ${commit}`;
    box.append(h.node('p', 'lib-general-hint', `${what}: ${sizeText(shown.files, shown.bytes)}.`));
    const left = withheldText(shown.withheld);
    if (left) box.append(h.node('p', 'lib-general-hint', left));
    if (shown.tooLarge) {
      box.append(h.node('p', 'lib-general-text ls-bad', `Too large to upload: the platform takes at most ${Math.round(shown.maxBytes / 1e6)} MB.`));
      return box;
    }
    const go = h.node('button', 'primary lib-upload-go', action === 'again' ? 'Upload a new version' : 'Upload to my account');
    go.type = 'button';
    go.addEventListener('click', async () => {
      go.disabled = true;
      go.textContent = 'Uploading…';
      againOpen[pid] = false;
      await startUpload(pid, withChanges && !!shown.changes);
    });
    const actions = h.node('div', 'lib-upload-actions');
    actions.append(go, h.node('span', 'lib-general-hint', action === 'again' ? 'Adds a version to the same listing.' : 'A private listing only you can see.'));
    box.append(actions);
    return box;
  }

  function draw() {
    const next = JSON.stringify([data, [...kept], refreshing, connectOpen, connecting, connectError]);
    if (next === signature) return;
    // Keep the reader's place: a redraw replaces the buttons.
    const focused = document.activeElement?.closest?.('[data-copy]')?.dataset.copy;
    // A field of the connection form keeps its focus and caret across a redraw.
    const typing = formEl && formEl.contains(document.activeElement) ? document.activeElement : null;
    const caret = typing && typeof typing.selectionStart === 'number' ? [typing.selectionStart, typing.selectionEnd] : null;
    signature = next;
    drawNav();
    drawHome();
    decorate();
    if (focused) document.querySelector(`#library-home [data-copy="${CSS.escape(focused)}"] button`)?.focus({preventScroll: true});
    if (typing && document.activeElement !== typing) {
      typing.focus({preventScroll: true});
      if (caret) { try { typing.setSelectionRange(...caret); } catch (e) { /* not a text field */ } }
    }
  }

  window.WorkspaceLibrary = {
    /** Begin: read the library, ask the platform once, keep both places drawn. */
    start(helpers) {
      h = helpers;
      // A connection read before (the server keeps its list) is asked again
      // once; a new one the server is already reading in the background.
      load().then(() => { if (data && data.configured && !data.refreshing) refresh(); }).catch((e) => { h.error(e.message); schedule(); });
    },
    /** workspace.js redrew the sidebar or the Experiments page: draw ours again. */
    redraw() { signature = ''; if (h && data) draw(); },
    /** The connected library's name, or null (the Shut down panel says it is told). */
    connected() { return data && data.configured && data.source ? data.source.label : null; },
    /** workspace.js or workspace_manage.js drew the experiments again: mark
     *  their places in the library. */
    decorate() { if (h && data) decorate(); },
    /* For tests. */
    _placeOf: placeOf,
    _uploadActionOf: uploadActionOf,
    _withheldText: withheldText,
    _sizeText: sizeText,
    _stateOf: stateOf,
    _actionOf: actionOf,
    _nextPoll: nextPoll,
    _arrived: arrived,
  };
  // workspace.js ran first (deferred scripts run in order): start with its helpers.
  if (typeof pageHelpers === 'function') window.WorkspaceLibrary.start(pageHelpers());
})();
