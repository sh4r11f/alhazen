/* Alhazen experiment workspace — Upload sessions to a server.
 *
 * One module, one upload at a time (the server's rule too):
 *
 *   ArchiveUpload.mountBatch(container, ctx, selection)
 *       the Data page's upload bar under its list of sessions: the server
 *       to upload to (the default preselected), and Upload for the checked
 *       sessions. `selection()` answers {groups: [{root, runs}], count}.
 *   ArchiveUpload.login(ctx, where)
 *       an SFTP login in `where`: the host key on first contact, then any
 *       question the host asks that the saved credentials do not answer (a
 *       second factor). The Servers page's Test connection uses it too.
 *   ArchiveUpload.stateCell(ctx, upload)
 *       a session's upload state as a lamp (its newest receipt).
 *
 * ctx = {api, node, project, link?, server?}: the page's JSON fetcher (adds
 * the token), element helper, the experiment's id, the page's link helper
 * (to the Servers page) and, for a login, the server's id. Everything shown
 * comes from files and settings on disk, so text is set with textContent
 * only.
 *
 * The servers are the Servers page's (workspace_servers.js, kept with the
 * account); the routes are workspace_upload.py's (/api/upload/...). While an
 * upload runs, the module polls its job once a second and redraws every
 * mounted view; nothing polls when none is running. Uploads start from the
 * Data page only.
 */
'use strict';

(function () {
  const POLL_MS = 1000;
  const ACTIVE = ['starting', 'copying', 'verifying'];
  const SERVER_KEY = 'alhazen-upload-server';
  const LAMPS = {
    verified: ['ok', 'UPLOADED'],
    conflict: ['bad', 'DIFFERS THERE'],
    incomplete: ['bad', 'INCOMPLETE'],
    failed: ['bad', 'UPLOAD FAILED'],
    cancelled: ['off', 'UPLOAD STOPPED'],
    unreadable: ['bad', 'RECEIPT UNREADABLE'],
  };
  let job = null;
  let timer = null;
  let lastPhase = null;
  /* The servers (no credentials) and the default, as /api/upload/servers
   * answers; null until read. */
  let servers = null;
  let serversRead = null;
  let serversProblem = null;
  const views = new Set();
  function el(ctx, tag, className, text) {
    return ctx.node(tag, className, text);
  }

  function button(ctx, text, className, onClick) {
    const b = el(ctx, 'button', className, text);
    b.type = 'button';
    b.addEventListener('click', onClick);
    return b;
  }

  function size(bytes) {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    if (bytes < 1024 ** 3) return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
    return `${(bytes / 1024 ** 3).toFixed(2)} GB`;
  }

  /** A status lamp: a dot and a word, the dashboard's status language. */
  function lamp(ctx, kind, text) {
    const box = el(ctx, 'span', `up-lamp up-lamp-${kind}`);
    box.append(el(ctx, 'span', 'up-lamp-dot'), el(ctx, 'span', '', text));
    return box;
  }

  function stateLamp(ctx, upload) {
    if (!upload) return lamp(ctx, 'off', 'NOT UPLOADED');
    const [kind, text] = LAMPS[upload.status] || ['off', String(upload.status).toUpperCase()];
    return lamp(ctx, kind, text);
  }

  function message(ctx, kind, text) {
    const box = el(ctx, 'div', `up-message up-${kind}`);
    box.setAttribute('role', kind === 'error' ? 'alert' : 'status');
    box.textContent = text;
    return box;
  }

  /* -- the job, shared by every mounted view -------------------------- */

  function redraw() {
    for (const view of views) {
      if (!view.container.isConnected) views.delete(view);
      else view.draw();
    }
  }

  async function poll(ctx) {
    clearTimeout(timer);
    timer = null;
    try {
      job = (await ctx.api('/api/upload/job')).job;
    } catch (e) {
      job = job ? {...job, pollError: e.message} : null;
    }
    const finished = lastPhase && ACTIVE.includes(lastPhase) && !running();
    lastPhase = job?.phase || null;
    redraw();
    // An upload that just ended wrote receipts: the views that show a
    // session's state read it again.
    if (finished) for (const view of views) view.refresh?.();
    if (running()) timer = setTimeout(() => poll(ctx), POLL_MS);
  }

  function running() {
    return job && ACTIVE.includes(job.phase);
  }

  /** The progress line of the running (or last) upload, for any view. */
  function progressBlock(ctx, keys) {
    if (!job || job.project !== ctx.project) return null;
    const mine = !keys || job.groups.some((g) => g.runs.some((r) => keys.has(`${g.root}:${r}`)));
    if (!mine) return null;
    const box = el(ctx, 'div', 'up-progress');
    const p = job.progress || {};
    const fraction = p.bytes_total ? p.bytes_done / p.bytes_total : 0;
    const phase = {
      starting: 'Checking what is already on the server…',
      copying: `Copying ${size(p.bytes_done || 0)} of ${size(p.bytes_total || 0)}`,
      verifying: 'Verifying every file by content…',
      done: 'Last upload finished',
      failed: 'Upload failed',
      cancelled: 'Upload stopped — the next upload resumes it',
    }[job.phase] || job.phase;
    const head = el(ctx, 'div', 'up-progress-head');
    head.append(el(ctx, 'span', 'up-progress-phase', phase));
    if (running()) {
      head.append(button(ctx, 'Stop', 'quiet up-stop', async () => {
        try {
          await ctx.api('/api/upload/cancel', {});
        } catch (e) {
          box.append(message(ctx, 'error', e.message));
        }
      }));
    }
    const bar = el(ctx, 'div', 'up-bar');
    bar.setAttribute('role', 'progressbar');
    bar.setAttribute('aria-valuemin', '0');
    bar.setAttribute('aria-valuemax', '100');
    const percent = Math.round((job.phase === 'done' ? 1 : fraction) * 100);
    bar.setAttribute('aria-valuenow', String(percent));
    const fill = el(ctx, 'div', 'up-bar-fill');
    fill.style.width = `${percent}%`;
    bar.append(fill);
    box.append(head, bar);
    if (job.error) box.append(message(ctx, 'error', job.error));
    if (job.pollError) box.append(message(ctx, 'error', job.pollError));
    const results = Object.values(job.results || {});
    if (results.length && !running()) {
      const count = (s) => results.filter((r) => r.status === s).length;
      const parts = [];
      if (count('verified')) parts.push(`${count('verified')} verified`);
      if (count('conflict')) parts.push(`${count('conflict')} with files that differ on the server`);
      if (count('incomplete')) parts.push(`${count('incomplete')} incomplete`);
      if (count('failed')) parts.push(`${count('failed')} failed`);
      if (count('cancelled')) parts.push(`${count('cancelled')} stopped`);
      box.append(el(ctx, 'p', 'up-note', `${parts.length ? `${parts.join(' · ')}. ` : ''}A receipt is kept with each session.`));
      // Each session's result, by name (the other files and the registry are counted above).
      const list = el(ctx, 'ul', 'up-results');
      for (const [key, result] of Object.entries(job.results || {})) {
        const item = key.slice(key.indexOf(':') + 1);
        if (item.startsWith('_')) continue;
        const li = el(ctx, 'li', 'up-result');
        li.append(stateLamp(ctx, result), el(ctx, 'span', 'up-mono', item));
        list.append(li);
      }
      if (list.children.length) box.append(list);
    }
    for (const reason of job.skipped || []) box.append(message(ctx, 'note', `Skipped ${reason}`));
    return box;
  }

  /* -- the SFTP login ------------------------------------------------------ */

  /** The SFTP login on the page: the host key on first contact, then each
   *  question the host asks (a password, a second factor), relayed to the
   *  server, which holds the connection for the dashboard's lifetime. */
  async function login(ctx, where, action = null, body = {}, polling = false) {
    let state;
    try {
      state = action
        ? await ctx.api('/api/upload/login', {action, server: ctx.server || null, ...body})
        : await ctx.api('/api/upload/login');
    } catch (e) {
      where.replaceChildren(message(ctx, 'error', e.message));
      return;
    }
    drawLogin(ctx, where, state);
    if (state.state === 'connected' && ((action && action !== 'disconnect') || polling)) {
      ctx.onConnected?.();
    }
  }

  function drawLogin(ctx, where, state) {
    const box = el(ctx, 'div', 'up-login');
    const host = state.host ? `${state.user}@${state.host}` : 'the remote host';
    const actions = el(ctx, 'div', 'up-actions');
    if (state.state === 'connected') {
      box.append(lamp(ctx, 'ok', `CONNECTED · ${host.toUpperCase()}`));
      if (state.message) box.append(el(ctx, 'p', 'up-note', state.message));
      actions.append(button(ctx, 'Disconnect', 'quiet', () => login(ctx, where, 'disconnect')));
    } else if (state.state === 'connecting') {
      box.append(lamp(ctx, 'run', 'CONNECTING'),
        el(ctx, 'p', 'up-note', state.message || 'Working…'));
      setTimeout(() => { if (where.isConnected) login(ctx, where, null, {}, true); }, 1000);
    } else if (state.state === 'hostkey') {
      box.append(el(ctx, 'p', 'up-summary', `First connection to ${state.host}`),
        el(ctx, 'p', 'up-note', 'Check this fingerprint with whoever runs the host (or a '
          + 'computer that already trusts it) before trusting it.'),
        el(ctx, 'code', 'up-fingerprint', `${state.key_type}  ${state.fingerprint}`));
      actions.append(
        button(ctx, 'Trust this host', 'primary',
          () => login(ctx, where, 'trust', {fingerprint: state.fingerprint})),
        button(ctx, 'Cancel', 'quiet', () => login(ctx, where, 'disconnect')));
    } else if (state.state === 'prompt') {
      const form = el(ctx, 'form', 'up-fields');
      if (state.name) form.append(el(ctx, 'p', 'up-summary', state.name));
      if (state.instructions) form.append(el(ctx, 'p', 'up-note', state.instructions));
      const inputs = state.prompts.map((p, i) => {
        const field = el(ctx, 'div', 'up-field');
        const input = el(ctx, 'input');
        input.id = `up-answer-${i}`;
        input.type = p.echo ? 'text' : 'password';
        input.autocomplete = 'off';
        input.spellcheck = false;
        const l = el(ctx, 'label', '', p.text.trim() || 'Answer');
        l.htmlFor = input.id;
        field.append(l, input);
        form.append(field);
        return input;
      });
      const go = el(ctx, 'button', 'primary', 'Continue');
      go.type = 'submit';
      const row = el(ctx, 'div', 'up-actions');
      row.append(go, button(ctx, 'Cancel', 'quiet', () => login(ctx, where, 'disconnect')));
      form.append(row);
      form.addEventListener('submit', (event) => {
        event.preventDefault();
        go.disabled = true;
        login(ctx, where, 'answer', {answers: inputs.map((i) => i.value)});
      });
      box.append(el(ctx, 'p', 'up-eyebrow', `LOG IN · ${host.toUpperCase()}`), form);
      where.replaceChildren(box);
      where.scrollIntoView({block: 'nearest'});
      inputs[0]?.focus({preventScroll: true});
      return;
    } else {
      if (state.message) {
        box.append(message(ctx, state.state === 'failed' ? 'error' : 'note', state.message));
      }
      actions.append(button(ctx, `Connect to ${state.host || 'the host'}`, 'primary',
        () => login(ctx, where, 'connect')));
    }
    box.append(actions);
    where.replaceChildren(box);
    where.scrollIntoView({block: 'nearest'});
  }

  /** Can an upload start? Says why not, and offers what fixes it: the
   *  login (SFTP), or the terminal line that opens the connection (rsync). */
  async function connection(ctx, where) {
    where.replaceChildren(el(ctx, 'p', 'up-note', 'Checking the connection…'));
    let answer;
    try {
      answer = await ctx.api(`/api/upload/check?server=${encodeURIComponent(ctx.server || '')}`);
    } catch (e) {
      answer = {ok: false, message: e.message};
    }
    where.replaceChildren();
    if (answer.ok) {
      where.append(lamp(ctx, 'ok', answer.message));
      return true;
    }
    if (answer.login) {
      // Logs in with the server's saved credentials; the page asks only what
      // they do not answer (a new host key, a second factor).
      await login(ctx, where, 'connect');
      return false;
    }
    where.append(message(ctx, 'error', answer.message));
    if (answer.command) {
      const row = el(ctx, 'div', 'up-command');
      const code = el(ctx, 'code', '', answer.command);
      row.append(code, button(ctx, 'Copy', 'quiet', async () => {
        try {
          await navigator.clipboard.writeText(answer.command);
        } catch (e) {
          // Clipboard refused (an http page in some browsers): select the
          // text instead, and say so, so the operator copies it by hand.
          const range = document.createRange();
          range.selectNodeContents(code);
          window.getSelection().removeAllRanges();
          window.getSelection().addRange(range);
          row.append(message(ctx, 'note', `The browser refused to copy (${e.message}); `
            + 'the line is selected: copy it with the keyboard.'));
        }
      }), button(ctx, 'Check again', 'quiet', () => connection(ctx, where)));
      where.append(row);
    }
    return false;
  }

  /* -- preview and start ------------------------------------------------- */

  const ITEM_NAMES = {_shared: 'Other files in the data folder', _people: 'People registry'};

  function previewTable(ctx, preview) {
    const box = el(ctx, 'div', 'up-preview');
    for (const group of preview.groups) {
      box.append(el(ctx, 'p', 'up-dest', group.destination));
      const table = el(ctx, 'table', 'up-table');
      const head = el(ctx, 'tr');
      for (const c of ['What', 'To copy', 'Already there', 'New versions', 'Differs there',
        'State']) {
        head.append(el(ctx, 'th', '', c));
      }
      table.append(head);
      for (const r of group.items) {
        const tr = el(ctx, 'tr');
        const state = el(ctx, 'td');
        if (r.kind === 'session') state.append(stateLamp(ctx, r.upload));
        tr.append(
          el(ctx, 'td', 'up-mono', ITEM_NAMES[r.item] || r.item),
          el(ctx, 'td', 'up-mono', r.new ? `${r.new} · ${size(r.new_bytes)}` : '—'),
          el(ctx, 'td', 'up-mono', r.present ? `${r.present} (checked by content)` : '—'),
          el(ctx, 'td', 'up-mono', r.version ? `${r.version}: ${r.versions.join(', ')}` : '—'),
          el(ctx, 'td', r.conflict ? 'up-mono up-bad' : 'up-mono',
            r.conflict ? `${r.conflict}: ${r.conflicts.join(', ')}` : '—'),
          state,
        );
        table.append(tr);
      }
      box.append(table);
      for (const reason of group.skipped) box.append(message(ctx, 'note', `Skipped ${reason}`));
    }
    return box;
  }

  function totals(preview) {
    const t = {files: 0, bytes: 0, versions: 0, conflicts: 0, incomplete: 0};
    for (const g of preview.groups) {
      for (const r of g.items) {
        t.files += r.new + r.version;
        t.bytes += r.new_bytes;
        t.versions += r.version;
        t.conflicts += r.conflict;
      }
      t.incomplete += g.skipped.filter((s) => s.includes('no manifest')).length;
    }
    return t;
  }

  /** The preview, then a confirm. `where` holds it; `selection` the request. */
  async function previewThenConfirm(ctx, where, selection, onStarted, include = false) {
    where.replaceChildren(el(ctx, 'p', 'up-note', `Comparing with ${ctx.serverName || 'the server'} (dry run)…`));
    const ready = el(ctx, 'div');
    let preview;
    try {
      preview = await ctx.api('/api/upload/preview',
        {project: ctx.project, selection, include_incomplete: include, server: ctx.server || null});
    } catch (e) {
      where.replaceChildren(message(ctx, 'error', e.message), ready);
      connection(ctx, ready);
      return;
    }
    const t = totals(preview);
    const box = el(ctx, 'div', 'up-confirm');
    box.append(previewTable(ctx, preview));
    let summary = t.files
      ? `${t.files} file${t.files === 1 ? '' : 's'} (${size(t.bytes)}) to copy.`
      : 'Everything is already there; uploading again checks it by content.';
    if (t.versions) {
      summary += t.versions === 1
        ? ' 1 changed file will be kept as a new version beside the old one.'
        : ` ${t.versions} changed files will be kept as new versions beside the old ones.`;
    }
    if (t.conflicts) {
      summary += ` ${t.conflicts} file${t.conflicts === 1 ? '' : 's'} in sessions differ on the `
        + 'server and will be left as they are (never overwritten).';
    }
    box.append(el(ctx, 'p', 'up-summary', summary));
    if (t.incomplete || include) {
      const label = el(ctx, 'label', 'up-check');
      const tick = el(ctx, 'input');
      tick.type = 'checkbox';
      tick.checked = include;
      tick.addEventListener('change', () => previewThenConfirm(ctx, where, selection, onStarted,
        tick.checked));
      label.append(tick, el(ctx, 'span', '', 'Also upload sessions without a manifest (they never '
        + 'finished, or are still being written)'));
      box.append(label);
    }
    const status = el(ctx, 'div');
    const actions = el(ctx, 'div', 'up-actions');
    const go = button(ctx, '⇪ Upload now', 'primary', async () => {
      go.disabled = true;
      try {
        await ctx.api('/api/upload/start', {project: ctx.project, selection,
          include_incomplete: include, server: ctx.server || null});
      } catch (e) {
        go.disabled = false;
        status.replaceChildren(message(ctx, 'error', e.message));
        connection(ctx, status);
        return;
      }
      where.replaceChildren();
      if (onStarted) onStarted();
      poll(ctx);
    });
    actions.append(go, button(ctx, 'Cancel', 'quiet', () => where.replaceChildren()));
    box.append(status, actions);
    where.replaceChildren(box);
    go.focus({preventScroll: true});
  }


  /* -- the servers -------------------------------------------------------- */

  /** Read the servers (again when `again`); every view redraws with them. */
  function readServers(ctx, again = false) {
    if (!serversRead || again) {
      serversRead = ctx.api('/api/upload/servers').then((answer) => {
        servers = answer;
        serversProblem = null;
        redraw();
      }).catch((e) => {
        serversProblem = `The upload servers cannot be read: ${e.message}`;
        redraw();
      });
    }
    return serversRead;
  }

  /** The server the next upload goes to: the one chosen on this page before
   *  (kept in this browser), else the default. */
  function chosenServer() {
    const list = servers?.servers || [];
    let wanted = null;
    try { wanted = localStorage.getItem(SERVER_KEY); } catch (e) { wanted = null; }
    return list.find((s) => s.id === wanted) || list.find((s) => s.id === servers?.default) || list[0] || null;
  }

  function serverPicker(ctx, onChange) {
    const list = servers?.servers || [];
    const wrap = el(ctx, 'label', 'up-server');
    const select = el(ctx, 'select', 'up-server-select');
    select.setAttribute('aria-label', 'Upload to');
    for (const s of list) {
      const o = el(ctx, 'option', '', s.id === servers.default ? `${s.name} (default)` : s.name);
      o.value = s.id;
      select.append(o);
    }
    select.value = chosenServer()?.id || '';
    select.addEventListener('change', () => {
      try { localStorage.setItem(SERVER_KEY, select.value); } catch (e) { /* kept for this view only */ }
      onChange();
    });
    wrap.append(el(ctx, 'span', 'up-eyebrow', 'UPLOAD TO'), select);
    return wrap;
  }

  /* -- the Data page: the checked sessions --------------------------------- */

  function mountBatch(container, ctx, selection) {
    const view = {container, ctx};
    const box = el(ctx, 'div', 'up-box');
    view.draw = () => {
      const chosen = selection();
      const parts = [];
      const bar = el(ctx, 'div', 'up-batch');
      if (servers === null && !serversProblem) {
        bar.append(el(ctx, 'span', 'up-note', 'Reading the upload servers…'));
        container.replaceChildren(bar);
        return;
      }
      const list = servers?.servers || [];
      if (!list.length) {
        const note = el(ctx, 'p', 'up-note up-none');
        note.append(el(ctx, 'span', '', 'No upload server is set up. '));
        if (ctx.link) note.append(ctx.link('up-link', 'Add one on the Servers page', null, 'servers'));
        else note.append(el(ctx, 'span', '', 'Add one on the Servers page.'));
        container.replaceChildren(note, ...(serversProblem ? [message(ctx, 'error', serversProblem)] : []));
        return;
      }
      const server = chosenServer();
      const scoped = {...ctx, server: server?.id, serverName: server?.name};
      bar.append(serverPicker(ctx, () => { box.replaceChildren(); view.draw(); }));
      const busy = running();
      const go = button(ctx, busy ? 'An upload is running'
        : chosen.count ? `⇪ Upload ${chosen.count} session${chosen.count === 1 ? '' : 's'}`
          : 'Select sessions to upload', 'primary up-go', async () => {
        if (server.protocol !== 'sftp') {
          previewThenConfirm(scoped, box, chosen.groups);
          return;
        }
        // SFTP: logged in first, with the saved credentials; what they do not
        // answer (a new host key, a second factor) is asked in the box, and
        // the preview follows once connected.
        const ready = el(ctx, 'div');
        box.replaceChildren(ready);
        let started = false;
        const next = () => {
          if (started) return;
          started = true;
          previewThenConfirm(scoped, box, chosen.groups);
        };
        if (await connection({...scoped, onConnected: next}, ready)) next();
      });
      go.disabled = busy || !chosen.count;
      bar.append(go);
      if (server) {
        bar.append(el(ctx, 'span', 'up-dest up-where', server.protocol === 'local' ? server.localPath
          : `${server.username}@${server.host}:${server.basePath}`));
      }
      parts.push(bar);
      if (serversProblem) parts.push(message(ctx, 'error', serversProblem));
      const progress = progressBlock(ctx, null);
      if (progress) parts.push(progress);
      parts.push(box);
      container.replaceChildren(...parts);
    };
    view.refresh = () => selection().after?.();
    views.add(view);
    readServers(ctx, true);
    view.draw();
    poll(ctx);
    return view;
  }

  /** A session's state cell: its newest receipt as a lamp, with where it went. */
  function stateCell(ctx, upload) {
    const cell = stateLamp(ctx, upload);
    if (upload?.server) cell.title = `${upload.server}${upload.finished ? ', ' + new Date(upload.finished).toLocaleString() : ''}`;
    return cell;
  }

  /** One upload from a page that draws its own server select and Upload
   *  key: the login an SFTP server asks for, the dry-run preview and its
   *  confirm, all in `where`. `ctx.server` names the server, `ctx.protocol`
   *  its kind. */
  async function begin(ctx, where, groups) {
    if (ctx.protocol !== 'sftp') {
      previewThenConfirm(ctx, where, groups);
      return;
    }
    const ready = el(ctx, 'div');
    where.replaceChildren(ready);
    let started = false;
    const next = () => {
      if (started) return;
      started = true;
      previewThenConfirm(ctx, where, groups);
    };
    if (await connection({...ctx, onConnected: next}, ready)) next();
  }

  /** The running (or last) upload's progress line in `container`, redrawn
   *  with the job; `after()` runs when an upload ends. */
  /** Another experiment's upload, said in this one's Upload block with the key that stops
   * it: uploads go one at a time, and its own progress line is on that experiment's pages. */
  function elsewhere(ctx) {
    if (!running() || job.project === ctx.project) return null;
    const box = el(ctx, 'div', 'up-progress');
    const head = el(ctx, 'div', 'up-progress-head');
    head.append(el(ctx, 'span', 'up-progress-phase',
      'An upload of another experiment is running. Uploads go one at a time.'));
    const stop = el(ctx, 'button', 'quiet up-stop', 'Cancel upload');
    stop.type = 'button';
    stop.dataset.act = 'do';
    stop.dataset.do = 'upload-cancel';
    head.append(stop);
    box.append(head);
    return box;
  }

  function watch(container, ctx, after) {
    const view = {container, ctx};
    view.draw = () => {
      const progress = progressBlock(ctx, null) || elsewhere(ctx);
      container.replaceChildren(...(progress ? [progress] : []));
    };
    view.refresh = after;
    views.add(view);
    view.draw();
    if (!timer) poll(ctx);
    return view;
  }

  window.ArchiveUpload = {mountBatch, login, stateCell, poll, begin, watch,
    _chosenServer: chosenServer};
}());
