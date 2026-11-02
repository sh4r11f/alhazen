/* Alhazen experiment workspace — the Account page (?view=account).
 *
 *   WorkspaceAccount.show(container, {api, node})
 *   WorkspaceAccount.hide()
 *
 * The account behind this dashboard's library, read only: the library
 * connection (which platform, whether it answers and when it last did), who
 * the account is, this machine as the account knows it, and what the account
 * holds by name (upload servers, AI providers, GitHub tokens, rig configs,
 * copies and listings). Nothing here changes anything: each section links to
 * the platform page where it is changed, in a new tab. A password, key or
 * token never reaches this page (workspace_account.py cleans the platform's
 * answer field by field).
 *
 * The routes are workspace_account.py's (GET /api/account, POST
 * /api/account/refresh). Text is set with textContent only. The page looks
 * like the Rigs and Servers pages and uses their classes (workspace_rig.css,
 * workspace_manage.css).
 */
'use strict';

(function () {
  let h = null;
  let epoch = 0;

  const PROTOCOLS = {sftp: 'SFTP', rsync: 'rsync over SSH', local: 'A folder on the machine'};
  const KINDS = {server: 'Experiment Platform server', local: 'Local platform', mana: 'Mana'};
  const PROVIDERS = {anthropic: 'Anthropic', openai: 'OpenAI', google: 'Google'};
  const STATES = {
    connected: ['ok', 'Connected'],
    unreachable: ['warn', 'Cannot be reached'],
    'signed-out': ['bad', 'Signed out'],
    expired: ['bad', 'Token expired'],
    unsupported: ['warn', 'Connected, no account details'],
    error: ['bad', 'Not readable'],
    'not-read': ['idle', 'Not read yet'],
  };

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

  function when(ms) {
    if (!ms) return '';
    const d = new Date(ms);
    return Number.isNaN(d.getTime()) ? '' : d.toLocaleString();
  }

  function plural(n, one, many) {
    return `${n} ${n === 1 ? one : many}`;
  }

  /** "Change on the platform": the platform page where this section is changed,
   *  in a new tab; nothing when the page is not known. */
  function change(href) {
    if (!href) return null;
    const p = el('p', 'ac-change');
    const a = el('a', '', 'Change on the platform');
    a.href = href;
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
    p.append(a);
    return p;
  }

  function facts(rows) {
    const dl = el('dl', 'm-facts mrc-facts');
    for (const [term, value] of rows) {
      if (value === null || value === undefined || value === '') continue;
      dl.append(el('dt', '', term), el('dd', '', String(value)));
    }
    return dl;
  }

  function section(key, title, body, href) {
    const article = el('article', 'mrc-config ac-section');
    article.dataset.section = key;
    const head = el('div', 'mrc-config-head');
    const t = el('div', 'mrc-config-title');
    t.append(el('h3', 'mrc-config-name', title));
    head.append(t);
    article.append(head, ...body.filter(Boolean));
    const link = change(href);
    if (link) article.append(link);
    return article;
  }

  /** A list of named things, each with its details; `empty` when none. */
  function list(items, empty) {
    if (!items.length) return el('p', 'm-hint ac-none', empty);
    const ul = el('ul', 'ac-list');
    for (const [name, detail, isDefault] of items) {
      const li = el('li');
      li.append(el('strong', 'ac-name', name || '—'));
      if (detail) li.append(el('span', 'ac-detail', detail));
      if (isDefault) li.append(el('span', 'mrc-default-mark', 'Default'));
      ul.append(li);
    }
    return ul;
  }

  /** The connection in a sentence. */
  function stateText(answer) {
    const lib = answer.library || {};
    const label = lib.label || 'The library';
    if (answer.state === 'connected') {
      return `Connected to ${label}${lib.readAt ? `. Last synced ${when(lib.readAt)}` : ''}.`;
    }
    const earlier = answer.stale && lib.readAt ? ` Showing what it said on ${when(lib.readAt)}.` : '';
    if (answer.state === 'unsupported') return `${answer.message}. Showing the connection only.`.replace(/\.\./g, '.');
    return `${answer.message || 'The account could not be read.'}${earlier}`;
  }

  /* ---------------------------------------------------------------- */

  function show(container, helpers) {
    h = helpers;
    epoch += 1;
    const mine = epoch;
    const heading = el('div', 'home-heading');
    const titles = el('div');
    titles.append(el('h1', '', 'Account'));
    const aside = el('div', 'm-panel-actions mrc-page-actions');
    heading.append(titles, aside);
    const intro = el('p', 'm-hint mrc-intro', 'The account this dashboard’s library belongs to, as '
      + 'this machine sees it. Read only: change anything on the platform. Passwords, keys and tokens '
      + 'are never shown.');
    const box = el('section', 'm-panel mrc-page');
    box.id = 'ac-account';
    const body = el('div', 'mrc');
    box.append(body);
    container.replaceChildren(heading, intro, box);
    load(body, aside, mine, false);
  }

  function hide() {
    epoch += 1;
  }

  async function load(body, aside, mine, refresh) {
    if (!body.childNodes?.length && !body.children?.length) {
      body.replaceChildren(el('p', 'm-loading', 'Reading the account…'));
    }
    try {
      const answer = refresh ? await h.api('/api/account/refresh', {}) : await h.api('/api/account');
      if (mine !== epoch) return;
      draw(body, aside, mine, answer);
    } catch (e) {
      if (mine === epoch) body.replaceChildren(message('error', e.message));
    }
  }

  function draw(body, aside, mine, answer) {
    aside.replaceChildren();
    if (answer.configured) {
      const again = button('Check again', 'quiet', async () => {
        again.disabled = true;
        again.textContent = 'Checking…';
        await load(body, aside, mine, true);
      });
      aside.append(again);
    }
    if (!answer.configured || !answer.library) {
      body.replaceChildren(
        connection('idle', 'Not connected', answer.message
          || 'No library is connected, so there is no account to show.'),
      );
      return;
    }
    const lib = answer.library;
    const [kind, word] = STATES[answer.state] || ['bad', answer.state];
    const nodes = [connection(kind, lib.label || 'Library', stateText(answer), word)];
    const s = answer.summary;
    const links = answer.links || {};
    const mana = lib.kind === 'mana';
    if (mana) {
      nodes.push(message('note', 'Account settings live on the Mana platform page (Alhazen Experiment '
        + 'Platform in Mana). Mana’s library shares who you are and what you keep there; upload servers '
        + 'stay on this machine (Servers page).'));
    }
    const sections = el('div', 'mrc-list ac-sections');
    sections.append(section('library', 'Library', [facts([
      ['Platform', lib.label],
      ['Kind', KINDS[lib.kind] || lib.kind],
      ['Address', lib.address],
      ['Connection', word],
      ['Last synced', lib.readAt ? when(lib.readAt) : 'Not yet'],
      ['Copies read', lib.copiesReadAt ? when(lib.copiesReadAt) : null],
      ['Link expires', lib.expires ? when(lib.expires) : null],
      ['Copies folder', lib.copies],
    ])], links.library));
    if (s) {
      const a = s.account || {};
      sections.append(section('account', 'Account', [facts([
        ['Name', a.name],
        ['Username', a.username],
        ['Email', a.email],
        ['Lab', a.affiliation],
        ['Account id', a.uid],
        ['Created', a.created ? when(a.created) : null],
        ['Role', a.role],
      ])], links.account));
      const m = s.machine;
      sections.append(section('machine', 'This machine', [m ? facts([
        ['Name', m.name],
        ['Machine id', m.id],
        ['Added', m.created ? when(m.created) : null],
        ['Token', m.token?.name],
        ['Token used', m.token?.lastUsed ? when(m.token.lastUsed) : null],
      ]) : facts([
        ['Name', lib.machine || null],
        ['As the account sees it', lib.kind === 'local'
          ? 'The local platform’s own machine; it has no machine token'
          : 'Not named by the platform'],
      ])], links.machine));
      const servers = s.uploadServers || {};
      sections.append(section('servers', 'Upload servers', [servers.kept
        ? list((servers.servers || []).map((x) => [x.name,
          [PROTOCOLS[x.protocol] || x.protocol, x.host].filter(Boolean).join(' · '), x.default]),
        'None on the account.')
        : el('p', 'm-hint ac-none', mana ? 'Not kept in Mana: this machine keeps its own (Servers page).'
          : 'This platform keeps no upload servers.')], servers.kept ? links.servers : null));
      const ai = s.ai || {};
      sections.append(section('ai', 'AI providers', [ai.kept
        ? list((ai.providers || []).map((x) => [PROVIDERS[x.provider] || x.provider, x.model, x.default]), 'No provider key saved.')
        : el('p', 'm-hint ac-none', mana ? 'Not kept in Mana.' : 'This platform keeps no AI provider keys.')],
      ai.kept ? links.ai : null));
      const gh = s.githubTokens || {};
      sections.append(section('github', 'GitHub tokens', [gh.kept
        ? list((gh.tokens || []).map((x) => [x.repo, x.updated ? `Saved ${when(x.updated)}` : '', false]),
          'No GitHub token saved.')
        : el('p', 'm-hint ac-none', mana ? 'Not kept in Mana.' : 'This platform keeps no GitHub tokens.')],
      gh.kept ? links.github : null));
      const rigs = s.rigConfigs || {};
      const listed = s.listings || {};
      const shared = [
        listed.public ? `${listed.public} public` : '',
        listed.people ? `${listed.people} shared with people` : '',
        listed.private ? `${listed.private} only you` : '',
      ].filter(Boolean).join(', ');
      sections.append(section('experiments', 'Rigs and experiments', [facts([
        ['Rig configs', rigs.kept ? `${plural(rigs.configs || 0, 'config', 'configs')} on ${plural(rigs.machines || 0, 'machine', 'machines')}` : 'Not kept'],
        ['My experiments', plural(s.copies || 0, 'copy', 'copies')],
        ['Listings', `${listed.total || 0}${shared ? ` (${shared})` : ''}`],
      ])], links.experiments));
    } else if (answer.state === 'connected' || answer.state === 'unsupported') {
      sections.append(section('account', 'Account', [el('p', 'm-hint ac-none',
        'This platform does not describe the account to a dashboard yet.')], links.account));
    }
    nodes.push(sections);
    body.replaceChildren(...nodes);
  }

  function connection(kind, label, text, word) {
    const line = el('div', 'mrc-connection');
    const machine = el('span', 'mrc-connection-machine');
    const light = el('span', `m-lamp m-lamp-${kind}`);
    light.append(el('span', 'm-lamp-dot'));
    if (word) light.setAttribute('title', word);
    machine.append(light, el('strong', 'mrc-machine-name', label));
    line.append(machine, el('span', 'mrc-connection-text', text));
    return line;
  }

  window.WorkspaceAccount = {show, hide};
})();
