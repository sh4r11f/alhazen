/* Validation errors, as a person reads them.
 *
 * The backend reports a config that does not validate with pydantic's own
 * text: field paths, the input it was given and a documentation address.
 * That text is for a log. Problem.read turns it into what the page shows:
 * how many settings are wrong, and for each its path and the fault in plain
 * words. The text itself stays available behind "Show the full error".
 *
 *   Problem.read(text)                 -> {count, items: [{path, words}], raw} | null
 *   Problem.line(text, subject)        -> one sentence, whatever the text is
 *   Problem.html(text, {subject, label, key, say}) -> the summary, the list and the disclosure
 */
'use strict';

const Problem = (() => {
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const WORDS = {
    missing: 'missing',
    extra_forbidden: 'not a setting alhazen knows',
    int_parsing: 'not a whole number', int_type: 'not a whole number', int_from_float: 'not a whole number',
    float_parsing: 'not a number', float_type: 'not a number',
    bool_parsing: 'not on or off', bool_type: 'not on or off',
    string_type: 'not text', dict_type: 'not a group of settings', model_type: 'not a group of settings', list_type: 'not a list',
  };
  function words(message, type) {
    if (WORDS[type]) return WORDS[type];
    const m = String(message).replace(/^Value error, /, '').replace(/^Assertion failed, /, '').replace(/^Input should be /, 'should be ').replace(/\.$/, '');
    return m ? m[0].toLowerCase() + m.slice(1) : 'invalid';
  }
  function read(text) {
    const t = String(text == null ? '' : text), head = /(\d+) validation errors? for ([^\n]+)/.exec(t);
    if (!head) return null;
    const lines = t.slice(head.index + head[0].length).split('\n'), items = [];
    for (let i = 0; i < lines.length; i++) {
      const l = lines[i];
      if (!l.trim() || /^\s/.test(l)) continue;
      const next = (lines[i + 1] || '');
      if (!/^\s+\S/.test(next)) continue;
      const m = /^(.*?)\s*\[type=([\w.]+)[^\]]*\]?\s*$/.exec(next.trim()) || [null, next.trim(), ''];
      items.push({path: l.trim(), words: words(m[1], m[2])}); i++;
    }
    return {count: items.length || Number(head[1]), items, raw: t, at: head.index};
  }
  const firstLine = (t) => String(t == null ? '' : t).split('\n').find((l) => l.trim()) || '';
  function line(text, subject) {
    const p = read(text);
    if (!p) return firstLine(text);
    const n = p.count, what = `${n} setting${n === 1 ? ' is' : 's are'} missing or invalid`;
    if (subject) return `${subject} does not load: ${what}`;
    /* What the backend said before the list ("booth does not load, so it cannot be measured:") leads; the file path does not. */
    /* A check run in the experiment's interpreter fails with a traceback, the list at its end: the frames are for the full error. */
    const lead = p.raw.slice(0, p.at).replace(/Traceback \(most recent call last\):[\s\S]*$/, '').replace(/invalid config in [^\n]*\s*$/i, '').trim();
    return lead ? `${lead} ${what}` : `${what[0].toUpperCase()}${what.slice(1)}`;
  }
  let serial = 0;
  /* label(path) gives the field's name in the form ("Display > Width"), key(path) the button that opens it. */
  function html(text, o = {}) {
    const p = read(text);
    if (!p) return `<span class="wrapany">${esc(String(text == null ? '' : text))}</span>`;
    const id = `prob5-${++serial}`;
    const item = (x) => { const own = o.say && o.say(x); if (own) return `<li><span>${esc(own)}</span></li>`; const name = o.label && o.label(x.path); return `<li><span>${name ? esc(name) : `<span class="mono">${esc(x.path)}</span>`}: ${esc(x.words)}</span>${o.key ? o.key(x.path) || '' : ''}</li>`; };
    return `<div class="prob5"><p class="flush"><b>${esc(line(text, o.subject))}</b></p><ul class="probs5">${p.items.map(item).join('')}</ul>`
      + `<details class="fold"><summary>Show the full error</summary><pre class="display log prob5-raw" id="${id}" tabindex="0">${esc(p.raw)}</pre><div class="row"><button type="button" class="key small" data-act="copy-from" data-from="${id}">Copy</button></div></details></div>`;
  }
  return {read, line, html, words, UNKNOWN: WORDS.extra_forbidden};
})();

if (typeof window !== 'undefined') window.Problem = Problem;
