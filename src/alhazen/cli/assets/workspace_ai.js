/* Alhazen experiment workspace — the AI support chat (docs/experiment-platform/
 * accounts-and-ai.md): a side panel opened from the top bar's Ask AI button.
 *
 * Served beside workspace.js (dashboard.py; GET /api/ai, POST /api/ai/chat,
 * workspace_library.py). The dashboard relays each exchange to the connected
 * library's platform with its machine token, where the owner's own AI key is
 * kept; this page never sees the key. Without a connected library, or with
 * no key saved on the platform, the panel says so instead of a prompt box.
 *
 * It loads after workspace.js (both deferred, in order) and starts itself with
 * that page's helpers (pageHelpers()); it owns #ai-panel and the #ai-open
 * button. Replies are Markdown-ish text drawn as paragraphs, lists and code
 * blocks through DOM nodes (never innerHTML of model output).
 */
'use strict';

(function () {
  let h = null;                 // the page's helpers (pageHelpers() in workspace.js)
  let status = undefined;       // the last /api/ai answer; null when it failed
  let messages = [];            // [{role, text, note}] of this tab's conversation
  let pending = false;
  let lastError = '';

  function $(id) { return document.getElementById(id); }

  /** What the assistant is told about the page: the open experiment and view,
   *  and the error banner's text when one shows. Facts only; the server bounds it. */
  function context() {
    const params = new URLSearchParams(location.search || '');
    const facts = { page: params.get('view') || 'experiments', surface: 'dashboard' };
    const crumb = $('breadcrumb');
    if (params.get('project') && crumb && crumb.textContent) facts.experiment = crumb.textContent.trim();
    const banner = $('error');
    if (banner && !banner.hidden && banner.textContent.trim()) facts.lastError = banner.textContent.trim().slice(0, 500);
    const state = h && h.state ? h.state() : null;
    if (state && state.active) facts.sessionRunning = true;
    return facts;
  }

  /** Append `text` to `node` with its inline marks: `**bold**` becomes <strong>,
   *  `` `code` `` becomes <code>; everything else is a text node. */
  function inline(node, text) {
    const parts = String(text).split(/(\*\*[^*]+\*\*|`[^`]+`)/);
    for (const part of parts) {
      if (!part) continue;
      if (part.startsWith('**') && part.endsWith('**') && part.length > 4) {
        const b = document.createElement('strong'); b.textContent = part.slice(2, -2); node.appendChild(b);
      } else if (part.startsWith('`') && part.endsWith('`') && part.length > 2) {
        const c = document.createElement('code'); c.textContent = part.slice(1, -1); node.appendChild(c);
      } else {
        const t = document.createElement('span'); t.textContent = part; node.appendChild(t);
      }
    }
  }

  /** Draw a reply's text as blocks: fenced code, bullet lists, paragraphs. A
   *  small subset of Markdown, built with DOM nodes so model output is text. */
  function renderReply(text) {
    const root = document.createElement('div');
    root.className = 'ai-md';
    const lines = String(text || '').split('\n');
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      if (/^```/.test(line)) {
        const code = [];
        i++;
        while (i < lines.length && !/^```/.test(lines[i])) code.push(lines[i++]);
        i++;
        const pre = document.createElement('pre');
        pre.textContent = code.join('\n');
        root.appendChild(pre);
      } else if (/^\s*[-*] /.test(line)) {
        const ul = document.createElement('ul');
        while (i < lines.length && /^\s*[-*] /.test(lines[i])) {
          const li = document.createElement('li');
          inline(li, lines[i].replace(/^\s*[-*] /, ''));
          ul.appendChild(li);
          i++;
        }
        root.appendChild(ul);
      } else if (/^\s*\d+[.)] /.test(line)) {
        const ol = document.createElement('ol');
        while (i < lines.length && /^\s*\d+[.)] /.test(lines[i])) {
          const li = document.createElement('li');
          inline(li, lines[i].replace(/^\s*\d+[.)] /, ''));
          ol.appendChild(li);
          i++;
        }
        root.appendChild(ol);
      } else if (!line.trim()) {
        i++;
      } else if (/^#{1,3} /.test(line)) {
        // A heading is its own block, even when the next line follows at once.
        const p = document.createElement('p');
        p.className = 'ai-heading';
        inline(p, line.replace(/^#{1,3} /, ''));
        root.appendChild(p);
        i++;
      } else {
        const para = [];
        while (i < lines.length && lines[i].trim() && !/^```|^\s*[-*] |^\s*\d+[.)] |^#{1,3} /.test(lines[i])) para.push(lines[i++]);
        const p = document.createElement('p');
        inline(p, para.join(' '));
        root.appendChild(p);
      }
    }
    return root;
  }

  function draw() {
    const panel = $('ai-panel');
    if (!panel) return;
    const list = $('ai-messages');
    const compose = $('ai-compose');
    const input = $('ai-input');
    const send = $('ai-send');
    const title = $('ai-title');
    list.replaceChildren();
    const available = !!(status && status.available);
    if (title) title.textContent = available && status.model ? `Ask AI · ${status.model}` : 'Ask AI';
    if (status === undefined) {
      list.appendChild(note('Checking the connected library…', 'muted'));
    } else if (status === null) {
      list.appendChild(note('The AI assistant could not be reached.', 'bad'));
    } else if (!available) {
      list.appendChild(note(status.reason || 'The AI assistant is not available.', 'muted'));
    } else if (!messages.length) {
      list.appendChild(note('Ask about this dashboard, the open experiment, a rig config, or an error in the console.', 'muted'));
    }
    for (const m of messages) {
      const row = document.createElement('div');
      row.className = 'ai-msg ' + (m.role === 'user' ? 'is-user' : 'is-assistant');
      if (m.role === 'user') { const p = document.createElement('p'); p.textContent = m.text; row.appendChild(p); }
      else {
        row.appendChild(renderReply(m.text));
        if (m.note) { const n = document.createElement('p'); n.className = 'ai-note'; n.textContent = m.note; row.appendChild(n); }
      }
      list.appendChild(row);
    }
    if (pending) list.appendChild(note('Thinking…', 'muted'));
    if (lastError) list.appendChild(note(lastError, 'bad'));
    compose.hidden = !available;
    input.disabled = !available || pending;
    send.disabled = !available || pending || !input.value.trim();
    $('ai-new').hidden = !messages.length;
    list.scrollTop = list.scrollHeight;
  }

  function note(text, kind) {
    const p = document.createElement('p');
    p.className = 'ai-' + kind;
    p.textContent = text;
    if (kind === 'bad') p.setAttribute('role', 'alert');
    return p;
  }

  async function load() {
    try { status = await h.api('/api/ai'); }
    catch (e) { status = null; }
    draw();
  }

  async function send() {
    const input = $('ai-input');
    const text = input.value.trim();
    if (!text || pending) return;
    input.value = '';
    messages = [...messages, { role: 'user', text }];
    pending = true; lastError = '';
    draw();
    try {
      const res = await h.api('/api/ai/chat', { messages: messages.map((m) => ({ role: m.role, text: m.text })), context: context() });
      const note = res.truncated ? 'The answer was cut short by the model’s output limit.' : res.refused ? 'The provider declined to answer this.' : '';
      messages = [...messages, { role: 'assistant', text: res.text || '', note }];
    } catch (e) {
      lastError = e.message || String(e);
    }
    pending = false;
    draw();
  }

  function open(show) {
    const panel = $('ai-panel');
    const button = $('ai-open');
    if (!panel || !button) return;
    panel.hidden = !show;
    button.setAttribute('aria-pressed', show ? 'true' : 'false');
    document.body.classList.toggle('ai-open', show);
    if (show) { load(); const input = $('ai-input'); if (input && !input.disabled) input.focus(); }
  }

  window.WorkspaceAI = {
    /** Wire the button and the panel; the status is asked when the panel opens. */
    start(helpers) {
      h = helpers;
      const button = $('ai-open');
      if (!button) return;
      button.addEventListener('click', () => open($('ai-panel').hidden));
      $('ai-close').addEventListener('click', () => open(false));
      $('ai-new').addEventListener('click', () => { messages = []; lastError = ''; draw(); });
      $('ai-send').addEventListener('click', () => send());
      $('ai-compose').addEventListener('submit', (e) => { e.preventDefault(); send(); });
      const input = $('ai-input');
      input.addEventListener('input', () => { $('ai-send').disabled = !(status && status.available) || pending || !input.value.trim(); });
      input.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); } });
      document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !$('ai-panel').hidden) open(false); });
    },
    /* For tests. */
    _renderReply: renderReply,
    _context: context,
    _setStatus(s) { status = s; draw(); },
    _messages() { return messages; },
  };
  // workspace.js ran first (deferred scripts run in order): start with its helpers.
  if (typeof pageHelpers === 'function') window.WorkspaceAI.start(pageHelpers());
})();
