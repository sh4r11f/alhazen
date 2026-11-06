/* Alhazen experiment workspace — the Servers page (?view=servers).
 *
 *   UploadServers.show(container, {api, node})
 *   UploadServers.hide()
 *
 * Where the Data page uploads sessions to: the upload servers this machine
 * keeps, in step with the account's (its Account page lists the same ones,
 * docs/workspace.md "Servers"). Each server is a name, a protocol (SFTP, rsync
 * over SSH, or a folder on this machine), a host, a port, a remote base path,
 * a login user and the credentials it takes. Credentials are write-only here:
 * the page sees that one is saved and may replace or clear it; an edit that
 * leaves a credential field empty keeps the saved one. One server is the
 * default, which the Data page preselects.
 *
 * The routes are workspace_upload.py's (/api/upload/servers...). Everything
 * shown comes from settings on disk, so text is set with textContent only.
 * The page looks like the Rigs page and uses its classes (workspace_rig.css,
 * workspace_manage.css).
 */
'use strict';

(function () {
  const PROTOCOLS = [
    ['sftp', 'SFTP', 'Any computer; logs in with the saved password or key.'],
    ['rsync', 'rsync over SSH', 'Faster for large first uploads; rides an SSH connection you open in a terminal.'],
    ['local', 'A folder here', 'A mounted share or a backup disk on this machine.'],
  ];
  let h = null;
  let epoch = 0;
  let fieldCount = 0;

  function el(tag, className, text) {
    return h.node(tag, className, text);
  }

  function button(text, className, onClick) {
    const b = el('button', className || 'quiet', text);
    b.type = 'button';
    if (onClick) b.addEventListener('click', onClick);
    return b;
  }

  function lamp(kind, text) {
    const box = el('span', `m-lamp m-lamp-${kind}`);
    box.append(el('span', 'm-lamp-dot'), el('span', '', text));
    return box;
  }

  function message(kind, text) {
    const box = el('div', `m-message m-${kind}`);
    box.setAttribute('role', kind === 'error' ? 'alert' : 'status');
    box.append(el('span', '', text));
    return box;
  }

  function field(labelText, control, hint) {
    const box = el('div', 'm-field');
    if (!control.id) control.id = `sv-field-${++fieldCount}`;
    const label = el('label', '', labelText);
    label.htmlFor = control.id;
    box.append(label, control);
    if (hint) box.append(el('p', 'm-hint', hint));
    return box;
  }

  function input(value, attributes = {}) {
    const box = el('input');
    box.value = value ?? '';
    for (const [k, v] of Object.entries(attributes)) box.setAttribute(k, v);
    return box;
  }

  function when(stamp) {
    if (!stamp) return '';
    const d = new Date(stamp);
    return Number.isNaN(d.getTime()) ? String(stamp) : d.toLocaleString();
  }

  /** Where a server's uploads land, as one line. */
  function destination(s) {
    if (s.protocol === 'local') return s.localPath || '—';
    const port = Number(s.port) && Number(s.port) !== 22 ? `:${s.port}` : '';
    return `${s.username}@${s.host}${port}:${s.basePath}`;
  }

  function protocolName(value) {
    return (PROTOCOLS.find((p) => p[0] === value) || [value, value])[1];
  }

  /** The saved credentials, in words (never their text). */
  function credentials(s) {
    if (s.protocol === 'local') return 'None needed';
    if (s.secretProblem) return s.secretProblem;
    if (s.protocol === 'rsync') return 'Your SSH keys or the connection you open in a terminal';
    const parts = [];
    if (s.hasPassword) parts.push('password');
    if (s.hasPrivateKey) parts.push(s.hasPassphrase ? 'private key with passphrase' : 'private key');
    return parts.length ? `Saved: ${parts.join(', ')}` : 'None saved: the host asks when you connect';
  }

  /** The sync with the account, in a sentence. */
  function syncText(sync) {
    const platform = sync?.platform || 'your library';
    switch (sync?.state) {
      case 'synced': return `In step with your account on ${platform}${sync.at ? `, ${when(sync.at)}` : ''}.`;
      case 'not-synced': return `Connected to ${platform}; syncing…`;
      case 'offline': return `${platform} cannot be reached; changes here are sent when it can (${sync.error}).`;
      case 'unsupported': return `${sync.error || `${platform} keeps no upload servers`}.`.replace(/\.\.$/, '.');
      case 'error': return sync.error || 'The servers could not be synced.';
      default: return 'No library is connected: these servers are kept on this machine only. Connect '
        + 'one on the Experiments page to keep them with your account.';
    }
  }

  function syncLamp(server, sync) {
    if (server.sync?.conflict) return lamp('bad', 'Conflict');
    if (!sync?.connected || sync.state === 'unsupported') return lamp('idle', 'This machine');
    if (server.sync?.dirty) return lamp('warn', 'Not sent yet');
    return lamp('ok', 'On your account');
  }

  /* ---------------------------------------------------------------- */

  function show(container, helpers) {
    h = helpers;
    epoch += 1;
    const mine = epoch;
    const heading = el('div', 'home-heading');
    const titles = el('div');
    titles.append(el('h1', '', 'Servers'));
    const aside = el('div', 'm-panel-actions mrc-page-actions');
    heading.append(titles, aside);
    const intro = el('p', 'm-hint mrc-intro', 'Where the Data page uploads sessions to. They are '
      + 'kept with your account, so every machine connected to it has them; edit them here or on '
      + 'the Account page. Saved passwords and keys are never shown again.');
    const box = el('section', 'm-panel mrc-page');
    box.id = 'sv-servers';
    const body = el('div', 'mrc');
    box.append(body);
    container.replaceChildren(heading, intro, box);
    load(body, aside, mine);
  }

  function hide() {
    epoch += 1;
  }

  async function load(body, aside, mine, notice = null) {
    body.replaceChildren(el('p', 'm-loading', 'Reading the upload servers…'));
    try {
      const answer = await h.api('/api/upload/servers');
      if (mine !== epoch) return;
      draw(body, aside, mine, answer, notice);
    } catch (e) {
      if (mine === epoch) body.replaceChildren(message('error', e.message));
    }
  }

  function draw(body, aside, mine, answer, notice = null) {
    const redraw = (next, text = null, kind = 'ok') => {
      if (mine === epoch) draw(body, aside, mine, next, text ? message(kind, text) : null);
    };
    aside.replaceChildren();
    const sync = button('Sync now', 'quiet', async () => {
      sync.disabled = true;
      sync.textContent = 'Syncing…';
      try {
        redraw(await h.api('/api/upload/servers/sync', {}));
      } catch (e) {
        notices.replaceChildren(message('error', e.message));
        sync.disabled = false;
        sync.textContent = 'Sync now';
      }
    });
    sync.hidden = !answer.sync?.connected;
    const create = el('div', 'mrc-create');
    const add = button('Add a server', 'primary', () => editor(create, null, answer, redraw));
    aside.append(sync, add);
    const line = el('div', 'mrc-connection');
    const kind = answer.sync?.state === 'synced' ? 'ok'
      : ['offline', 'error'].includes(answer.sync?.state) ? 'warn' : 'idle';
    const machine = el('span', 'mrc-connection-machine');
    const light = el('span', `m-lamp m-lamp-${kind}`);
    light.append(el('span', 'm-lamp-dot'));
    machine.append(light, el('strong', 'mrc-machine-name', answer.sync?.connected
      ? (answer.sync.platform || 'Your account') : 'This machine'));
    line.append(machine, el('span', 'mrc-connection-text', syncText(answer.sync)));
    const notices = el('div', 'mrc-notices');
    if (notice) notices.append(notice);
    for (const text of answer.sync?.notices || []) notices.append(message('note', `${text}.`));
    body.replaceChildren(line, notices, create);
    const servers = answer.servers || [];
    if (!servers.length) {
      body.append(message('note', 'No upload server yet. Add one to upload sessions from the Data page.'));
      editor(create, null, answer, redraw);
      return;
    }
    const list = el('div', 'mrc-list');
    for (const server of servers) list.append(row(server, answer, redraw));
    body.append(list);
  }

  function row(s, answer, redraw) {
    const isDefault = answer.default === s.id;
    const article = el('article', 'mrc-config sv-server' + (isDefault ? ' mrc-default' : ''));
    article.dataset.server = s.id;
    const head = el('div', 'mrc-config-head');
    const title = el('div', 'mrc-config-title');
    title.append(el('h3', 'mrc-config-name', s.name));
    if (isDefault) title.append(el('span', 'mrc-default-mark', 'Default'));
    const states = el('div', 'mrc-config-states');
    states.append(syncLamp(s, answer.sync));
    head.append(title, states);
    const facts = el('dl', 'm-facts mrc-facts');
    const add = (term, value) => facts.append(el('dt', '', term), el('dd', '', value || '—'));
    add('Protocol', protocolName(s.protocol));
    add(s.protocol === 'local' ? 'Folder' : 'Uploads to', destination(s));
    add('Credentials', credentials(s));
    if (s.updated) add('Last changed', `${when(s.updated)}${s.updatedBy ? ` from ${s.updatedBy}` : ''}`);
    article.append(head, facts);
    if (s.sync?.conflict) article.append(conflict(s, redraw));
    const work = el('div', 'mrc-config-work');
    const actions = el('div', 'm-row-actions mrc-config-actions');
    actions.append(
      button('Edit', 'quiet', () => editor(work, s, answer, redraw)),
      button('Test connection', 'quiet', () => test(work, s)),
    );
    if (!isDefault) {
      actions.append(button('Make default', 'quiet', async () => {
        try {
          redraw(await h.api('/api/upload/servers/default', {id: s.id}),
            `${s.name} is the default now: the Data page preselects it.`);
        } catch (e) {
          work.replaceChildren(message('error', e.message));
        }
      }));
    }
    actions.append(button('Delete', 'danger', () => confirmDelete(work, s, redraw)));
    if (s.protocol === 'rsync' && s.openCommand) {
      const cmd = el('div', 'up-command');
      cmd.append(el('code', '', s.openCommand));
      article.append(el('p', 'm-hint', 'Open the connection once in a terminal on this machine, then upload:'), cmd);
    }
    article.append(actions, work);
    return article;
  }

  function conflict(s, redraw) {
    const c = s.sync.conflict;
    const box = el('div', 'mrc-conflict');
    box.setAttribute('role', 'group');
    box.setAttribute('aria-label', `Sync conflict for ${s.name}`);
    box.append(el('p', 'mrc-conflict-lead', c.deleted
      ? 'This server was changed here and deleted on your account since they last agreed. Keep one.'
      : 'This server was changed here and on your account since they last agreed. Nothing was '
        + 'overwritten: keep one of the two versions.'));
    const columns = el('div', 'mrc-conflict-columns');
    const column = (heading, server) => {
      const col = el('div', 'mrc-conflict-column');
      col.append(el('h4', 'mrc-conflict-title', heading));
      const dl = el('dl', 'm-facts');
      const add = (term, value) => dl.append(el('dt', '', term), el('dd', '', value || '—'));
      if (server.deleted) {
        add('State', 'Deleted');
      } else {
        add('Name', server.name);
        add('Protocol', protocolName(server.protocol));
        add('Uploads to', destination(server));
      }
      col.append(dl);
      return col;
    };
    columns.append(column('This machine’s version', s),
      column(`Your account’s version${c.updatedBy ? `, from ${c.updatedBy}` : ''}`, c));
    const actions = el('div', 'm-row-actions');
    const where = el('div');
    const keep = (which, text) => button(text, 'quiet', async () => {
      try {
        redraw(await h.api('/api/upload/servers/resolve', {id: s.id, keep: which}),
          which === 'machine' ? `This machine’s ${s.name} is sent to your account.`
            : `Took your account’s version of ${s.name}.`);
      } catch (e) {
        where.replaceChildren(message('error', e.message));
      }
    });
    actions.append(keep('machine', 'Keep this machine’s'),
      keep('account', c.deleted ? 'Delete it here too' : 'Keep the account’s'));
    box.append(columns, actions, where);
    return box;
  }

  function confirmDelete(where, s, redraw) {
    const box = el('div', 'm-message m-note');
    box.setAttribute('role', 'group');
    box.append(el('span', '', `Delete ${s.name}? It is deleted on your account and every machine `
      + 'connected to it. Files already uploaded stay where they are.'));
    const actions = el('div', 'm-row-actions');
    actions.append(
      button(`Delete ${s.name}`, 'danger', async () => {
        try {
          redraw(await h.api('/api/upload/servers/delete', {id: s.id}), `Deleted ${s.name}.`);
        } catch (e) {
          where.replaceChildren(message('error', e.message));
        }
      }),
      button('Cancel', 'quiet', () => where.replaceChildren()),
    );
    box.append(actions);
    where.replaceChildren(box);
  }

  /** Test connection: logs in (with the saved credentials; a host key or a
   *  second factor is asked here) and checks the remote base path. */
  async function test(where, s) {
    where.replaceChildren(el('p', 'm-loading', `Connecting to ${s.protocol === 'local' ? s.localPath : s.host}…`));
    let answer;
    try {
      answer = await h.api('/api/upload/servers/test', {id: s.id});
    } catch (e) {
      where.replaceChildren(message('error', e.message));
      return;
    }
    if (answer.ok) {
      where.replaceChildren(message('ok', answer.message || 'Connected.'));
      return;
    }
    const state = answer.login?.state;
    if (s.protocol === 'sftp' && ['hostkey', 'prompt', 'connecting'].includes(state) && window.ArchiveUpload?.login) {
      const box = el('div');
      where.replaceChildren(box);
      window.ArchiveUpload.login({api: h.api, node: h.node, server: s.id,
        onConnected: () => test(where, s)}, box);
      return;
    }
    where.replaceChildren(message('error', answer.message || answer.login?.message || 'Could not connect.'));
  }

  /** Add (server null) or edit a server, in place. */
  function editor(where, s, answer, redraw) {
    const form = el('form', 'm-form sv-editor');
    form.setAttribute('aria-label', s ? `Edit ${s.name}` : 'Add a server');
    form.append(el('p', 'm-eyebrow', s ? `EDIT · ${s.name.toUpperCase()}` : 'ADD A SERVER'));
    const name = input(s?.name || '', {maxlength: '40', autocomplete: 'off', spellcheck: 'false',
      placeholder: 'e.g. Lab archive', required: ''});
    form.append(field('Name', name, 'What the Data page calls it: “Upload to <name>”.'));
    let protocol = s?.protocol || 'sftp';
    const kinds = el('div', 'segmented up-kind');
    kinds.setAttribute('role', 'group');
    kinds.setAttribute('aria-label', 'Protocol');
    const hint = el('p', 'm-hint');
    const remote = el('div', 'up-fields');
    const local = el('div', 'up-fields');
    const secret = el('div', 'up-fields');
    const choose = (value) => {
      protocol = value;
      for (const b of kinds.children) b.setAttribute('aria-pressed', String(b.dataset.value === value));
      remote.hidden = value === 'local';
      local.hidden = value !== 'local';
      secret.hidden = value !== 'sftp';
      hint.textContent = (PROTOCOLS.find((p) => p[0] === value) || [])[2] || '';
    };
    for (const [value, text] of PROTOCOLS) {
      const b = button(text, '', () => choose(value));
      b.dataset.value = value;
      kinds.append(b);
    }
    const proto = el('div', 'm-field');
    proto.append(el('span', 'm-label', 'Protocol'), kinds, hint);
    const host = input(s?.host || '', {spellcheck: 'false', autocomplete: 'off', placeholder: 'e.g. archive.example.org'});
    const port = input(String(s?.port || 22), {type: 'number', min: '1', max: '65535'});
    const user = input(s?.username || '', {spellcheck: 'false', autocomplete: 'off', placeholder: 'e.g. alice'});
    const base = input(s?.basePath || '', {spellcheck: 'false', autocomplete: 'off', placeholder: '/path/to/remote/data'});
    const pair = el('div', 'up-pair');
    pair.append(field('Host', host), field('Port', port));
    remote.append(pair, field('Login user', user),
      field('Remote base path', base, 'Each experiment gets a folder of its own name here.'));
    const folder = input(s?.localPath || '', {spellcheck: 'false', autocomplete: 'off', placeholder: '/path/to/backup/data'});
    local.append(field('Folder on this machine', folder));
    // Credentials: write-only. Empty keeps what is saved; Clear removes it.
    const cleared = new Set();
    const savedNote = (has, what, key) => {
      if (!has) return null;
      const line = el('p', 'm-hint sv-saved');
      const text = el('span', '', `A ${what} is saved. Leave this empty to keep it. `);
      const clear = button('Clear', 'quiet m-small', () => {
        cleared.add(key);
        text.textContent = `The saved ${what} will be removed when you save. `;
        clear.remove();
      });
      line.append(text, clear);
      return line;
    };
    const password = input('', {type: 'password', autocomplete: 'new-password', spellcheck: 'false'});
    const key = el('textarea');
    key.rows = 4;
    key.spellcheck = false;
    key.setAttribute('autocomplete', 'off');
    key.setAttribute('placeholder', '-----BEGIN OPENSSH PRIVATE KEY-----');
    const phrase = input('', {type: 'password', autocomplete: 'new-password', spellcheck: 'false'});
    const pw = field('Password', password, s?.hasPassword ? null : 'Optional.');
    const kf = field('Private key', key, s?.hasPrivateKey ? null : 'Optional: paste the key file’s text.');
    const pf = field('Key passphrase', phrase, s?.hasPassphrase ? null : 'Only if the key has one.');
    for (const [box, note] of [[pw, savedNote(s?.hasPassword, 'password', 'password')],
      [kf, savedNote(s?.hasPrivateKey, 'private key', 'privateKey')],
      [pf, savedNote(s?.hasPassphrase, 'passphrase', 'passphrase')]]) {
      if (note) box.append(note);
    }
    secret.append(el('p', 'm-eyebrow', 'CREDENTIALS'));
    const vault = answer?.credentials || {};
    if (vault.available === false) {
      // No secure store on this computer: nothing is saved, so nothing can be typed to save.
      for (const box of [password, key, phrase]) box.disabled = true;
      secret.append(message('note', vault.message || 'Credentials are not saved on this computer.'));
    } else if (vault.store) {
      secret.append(el('p', 'm-hint', `Saved encrypted; the key is kept in ${vault.store}. `
        + 'Changing the protocol, host, port or login user removes saved credentials you do '
        + 'not type again.'));
    }
    secret.append(pw, kf, pf);
    choose(protocol);
    const status = el('div');
    const save = el('button', 'primary', s ? 'Save' : 'Add server');
    save.type = 'submit';
    const actions = el('div', 'm-form-actions');
    actions.append(save, button('Cancel', 'quiet', () => where.replaceChildren()));
    form.append(proto, remote, local, secret, status, actions);
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      const server = {
        name: name.value.trim(), protocol, host: host.value.trim(), port: Number(port.value || 22),
        username: user.value.trim(), basePath: base.value.trim(), localPath: folder.value.trim(),
      };
      if (s) server.id = s.id;
      if (protocol === 'sftp') {
        for (const [k, box] of [['password', password], ['privateKey', key], ['passphrase', phrase]]) {
          if (box.value) server[k] = box.value;
          else if (cleared.has(k)) server[k] = null;
        }
      }
      save.disabled = true;
      try {
        const next = await h.api('/api/upload/servers/save', {server});
        password.value = '';
        key.value = '';
        phrase.value = '';
        redraw(next, s ? `Saved ${server.name}.` : `Added ${server.name}. The Data page can upload to it now.`);
      } catch (e) {
        save.disabled = false;
        status.replaceChildren(message('error', e.message));
      }
    });
    where.replaceChildren(form);
    name.focus?.({preventScroll: true});
  }

  window.UploadServers = {show, hide, _destination: destination, _credentials: credentials};
}());
