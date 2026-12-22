/* Component layer for idea 1b: one listbox, menu, popover and dialog, and
 * fields that show their default, say when they were changed and name the
 * rule they break. Opt-in: only a page that loads this file gets it.
 *
 *   U5.enhance(root)            every <select> becomes a listbox (option
 *                               data-desc = second line; optgroup = group)
 *   button[data-menu=ID]        opens the element #menu-ID as a menu
 *   button[data-pop=ID]         opens the element #pop-ID as a popover
 *   U5.open(name, arg, view)    a dialog from U5.dialogs[name](arg)
 *   U5.fields(defs, values)     fields with Default, Changed, Reset, errors
 *   U5.editor({...})            a config editor: Fields | Text (YAML, JSON)
 *
 * Every open state is in the address: dlg, dlgArg, dlgView, menu.
 * Needs kit.js before it. */
(function () {
  'use strict';
  const K = window.K, esc = K.esc;
  const U = (window.U5 = {dialogs: {}, describe: {}});
  const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
  const CHEV = '<svg class="chev" viewBox="0 0 12 12" width="12" height="12" aria-hidden="true" focusable="false"><path d="M2.5 4.5 6 8l3.500-3.500" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  const TICK = '<svg class="tick" viewBox="0 0 12 12" width="12" height="12" aria-hidden="true" focusable="false"><path d="M2 6.500 4.800 9 10 3" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  U.CHEV = CHEV;

  /* ---- The address: open states live in the hash's query ---- */
  const KEYS = (window.Boot && window.Boot.OPEN_KEYS) || ['dlg', 'dlgArg', 'dlgView', 'menu'];
  const hashParts = () => { const raw = (location.hash || '#/').slice(1); const i = raw.indexOf('?'); return [i < 0 ? raw : raw.slice(0, i), new URLSearchParams(i < 0 ? '' : raw.slice(i + 1))]; };
  const setUrl = (changes, push) => {
    const [path, q] = hashParts();
    for (const [k, v] of Object.entries(changes)) { if (v == null || v === '') q.delete(k); else q.set(k, v); }
    const s = q.toString();
    try { history[push ? 'pushState' : 'replaceState'](null, '', '#' + path + (s ? '?' + s : '')); } catch { /* file:// in some browsers */ }
  };
  /* For the shell: take the open-state keys out of a route's query, and give them back after it rendered. */
  U.take = (q) => { const got = {}; for (const k of KEYS) { if (q.has(k)) { got[k] = q.get(k); q.delete(k); } } return got; };
  U.clean = (hash) => { const i = hash.indexOf('?'); if (i < 0) return hash; const q = new URLSearchParams(hash.slice(i + 1)); KEYS.forEach((k) => q.delete(k)); const s = q.toString(); return hash.slice(0, i) + (s ? '?' + s : ''); };
  /* What a page redraw found open is put back, unless the dialog was closed for good meanwhile: its action ended,
   * and the address names it only until the step back over its history entry lands. */
  /* A menu is put back a task later: its key (a listbox above all) only exists once the redraw has finished. */
  U.restoreLater = (got) => { const gone = () => got.dlg && (closing || hashParts()[1].get('dlg') !== got.dlg);
    /* A dialog left as it stands keeps its menu too: the redraw closed that with the page's own. */
    if (stays) { stays = false; if (current && got.dlg === current.name) { if (got.menu) setTimeout(() => { if (!pop && !gone()) U.restore({menu: got.menu}); }, 0); return; } }
    if (gone()) return; if (!got.menu) { U.restore(got); return; }
    /* The dialog itself is put back at once: left closed for that task, its own close event booked a real close and took it out of the address. */
    if (got.dlg) U.restore({dlg: got.dlg, dlgArg: got.dlgArg, dlgView: got.dlgView});
    setTimeout(() => { if (!gone()) U.restore({menu: got.menu}); }, 0); };
  U.restore = (got) => {
    if (got.dlg) U.open(got.dlg, got.dlgArg || '', got.dlgView || '', true);
    if (got.menu) { const root = document.querySelector('dialog[open]') || document; const b = root.querySelector(`[data-menu="${CSS.escape(got.menu)}"], [data-pop="${CSS.escape(got.menu)}"], .lb5-btn[data-name="${CSS.escape(got.menu)}"]`); if (b) { for (let d = b.closest('details:not([open])'); d; d = d.parentElement.closest('details:not([open])')) d.open = true; b.scrollIntoView({block: 'center'}); b.click(); } }
  };

  /* ---- Popup engine: one open popup, anchored, kept inside the window ---- */
  let pop = null;
  function place() {
    if (!pop) return;
    if (!pop.anchor.isConnected) { closePop(false); return; }
    const a = pop.anchor.getBoundingClientRect(), el = pop.el, vw = innerWidth, vh = innerHeight, gap = 6, edge = 8;
    el.style.minWidth = pop.match ? Math.min(a.width, vw - 2 * edge) + 'px' : '';
    el.style.maxWidth = vw - 2 * edge + 'px';
    el.style.maxHeight = '';
    const below = vh - a.bottom - gap - edge, above = a.top - gap - edge, want = Math.min(el.scrollHeight + 2, pop.max || 420);
    const up = below < Math.min(want, 180) && above > below;
    const h = Math.max(120, Math.min(want, up ? above : below));
    el.style.maxHeight = h + 'px';
    const w = el.getBoundingClientRect().width;
    let left = pop.align === 'end' ? a.right - w : a.left;
    left = Math.max(edge, Math.min(left, vw - w - edge));
    el.style.left = left + 'px';
    const eh = Math.min(h, el.getBoundingClientRect().height);
    el.style.top = Math.max(edge, Math.min(up ? a.top - gap - eh : a.bottom + gap, vh - eh - edge)) + 'px';
  }
  function openPop(anchor, el, o = {}) {
    closePop(false);
    const host = anchor.closest('dialog') || document.body;
    pop = Object.assign({anchor, el, home: el.parentNode && !el.dataset.temp ? {parent: el.parentNode, next: el.nextSibling} : null}, o);
    host.append(el); el.hidden = false; el.classList.add('pop5');
    anchor.setAttribute('aria-expanded', 'true');
    place();
    if (o.id) setUrl({menu: o.id});
  }
  function closePop(refocus = true) {
    if (!pop) return;
    const p = pop; pop = null;
    p.el.hidden = true; p.anchor.setAttribute('aria-expanded', 'false');
    if (p.home && p.home.parent.isConnected) p.home.parent.insertBefore(p.el, p.home.next && p.home.next.parentNode === p.home.parent ? p.home.next : null); else p.el.remove();
    if (p.id) setUrl({menu: null});
    if (refocus && p.anchor.isConnected) p.anchor.focus();
    if (p.onClose) p.onClose();
  }
  U.closePop = closePop;
  document.addEventListener('pointerdown', (e) => { if (pop && !pop.el.contains(e.target) && !pop.anchor.contains(e.target)) closePop(false); }, true);
  addEventListener('resize', place);
  document.addEventListener('scroll', (e) => { if (pop && !pop.el.contains(e.target)) place(); }, true);
  document.addEventListener('keydown', (e) => {
    if (!pop) return;
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closePop(); }
    else if (e.key === 'Tab') closePop(false);
  }, true);
  const move = (items, cur, key) => {
    if (!items.length) return null;
    const i = items.indexOf(cur);
    if (key === 'Home' || key === 'PageUp') return items[0];
    if (key === 'End' || key === 'PageDown') return items[items.length - 1];
    if (key === 'ArrowDown') return items[i < 0 ? 0 : (i + 1) % items.length];
    return items[i < 0 ? items.length - 1 : (i - 1 + items.length) % items.length];
  };
  const NAVKEYS = ['ArrowDown', 'ArrowUp', 'Home', 'End', 'PageUp', 'PageDown'];

  /* ---- Listbox: the look and keys of a select, with a second line per option ---- */
  let uid = 0;
  const optText = (o) => o.textContent.trim();
  /* The option a select holds while nothing is chosen: its words are on the button, and the list never shows it. */
  const isPh = (o) => o.dataset.ph != null;
  const optDesc = (sel, o) => o.dataset.desc || (U.describe[sel.name] ? U.describe[sel.name](o.value, o) || '' : '');
  function syncButton(sel) {
    const b = sel._lb; if (!b) return;
    const chosen = [...sel.selectedOptions];
    const val = b.querySelector('.lb5-val'), none = !sel.multiple && (!chosen[0] || isPh(chosen[0]));
    val.textContent = sel.multiple ? (chosen.length ? (chosen.length <= 2 ? chosen.map(optText).join(', ') : `${chosen.length} chosen`) : sel.dataset.none || 'None chosen') : none ? sel.dataset.ph || '' : optText(chosen[0]);
    val.classList.toggle('ph', none && !!sel.dataset.ph);
    b.disabled = sel.disabled;
    /* Why a menu is greyed is said on the button, the part that is seen. */
    if (sel.title) b.title = sel.title; else b.removeAttribute('title');
  }
  U.enhance = (root = document) => {
    $$('select', root).forEach((sel) => {
      if (sel.dataset.native != null) return;
      if (!sel._lb) {
        const b = document.createElement('button');
        b.type = 'button'; b.className = 'lb5-btn' + (sel.classList.contains('mono') ? ' mono' : ''); b.dataset.name = sel.name || '';
        b.id = sel.id ? sel.id + '-lb' : 'lb5-' + ++uid;
        b.setAttribute('aria-haspopup', 'listbox'); b.setAttribute('aria-expanded', 'false');
        const lab = sel.getAttribute('aria-label'); if (lab) b.setAttribute('aria-label', lab);
        b.innerHTML = `<span class="lb5-val"></span>${CHEV}`;
        sel.before(b); sel._lb = b; b._sel = sel;
        sel.classList.add('lb5-native'); sel.tabIndex = -1; sel.setAttribute('aria-hidden', 'true');
      }
      syncButton(sel);
    });
    $$('[data-menu]', root).forEach(syncMenuButton);
  };
  function openList(b) {
    const sel = b._sel, opts = [...sel.options], search = opts.length > 8;
    const el = document.createElement('div'); el.className = 'lb5'; el.dataset.temp = '1';
    const id = 'lb5-list-' + ++uid;
    const row = (o, i) => `<li role="option" id="${id}-${i}" data-i="${i}" aria-selected="${o.selected}"${o.disabled ? ' aria-disabled="true"' : ''}>${TICK}<span class="t"><span class="l">${esc(optText(o))}</span>${optDesc(sel, o) ? `<span class="d">${esc(optDesc(sel, o))}</span>` : ''}</span></li>`;
    let html = '', i = 0;
    for (const c of sel.children) {
      if (c.tagName === 'OPTGROUP') { html += `<li role="presentation" class="g">${esc(c.label)}</li>`; for (const o of c.children) html += row(o, i++); }
      else if (isPh(c)) i++;
      else html += row(c, i++);
    }
    if (!html) html = `<li role="presentation" class="g">${esc(sel.dataset.empty || 'Nothing listed yet.')}</li>`;
    const name = b.getAttribute('aria-label') || (b.closest('label, .f') ? b.closest('label, .f').querySelector('span, .flabel')?.textContent.trim() : '') || 'Options';
    el.innerHTML = `${search ? `<div class="lb5-search"><input type="search" role="combobox" aria-expanded="true" aria-controls="${id}" aria-autocomplete="list" aria-label="Search ${esc(name)}" placeholder="Type to search…" autocomplete="off" spellcheck="false" data-native></div>` : ''}<ul role="listbox" id="${id}" tabindex="-1" aria-label="${esc(name)}"${sel.multiple ? ' aria-multiselectable="true"' : ''}>${html}</ul><p class="lb5-none" hidden>No option matches.</p>`;
    const list = el.querySelector('ul'), input = el.querySelector('input'), focusEl = input || list;
    const rows = () => $$('li[role=option]:not([hidden]):not([aria-disabled])', list);
    let active = null, typed = '', typedAt = 0;
    const setActive = (li) => { if (active) active.classList.remove('on'); active = li; if (li) { li.classList.add('on'); focusEl.setAttribute('aria-activedescendant', li.id); li.scrollIntoView({block: 'nearest'}); } else focusEl.removeAttribute('aria-activedescendant'); };
    const choose = (li) => {
      const o = opts[+li.dataset.i];
      if (sel.multiple) { o.selected = !o.selected; li.setAttribute('aria-selected', String(o.selected)); }
      else sel.value = o.value;
      syncButton(sel);
      sel.dispatchEvent(new Event('input', {bubbles: true})); sel.dispatchEvent(new Event('change', {bubbles: true}));
      if (!sel.multiple) closePop();
    };
    list.addEventListener('click', (e) => { const li = e.target.closest('li[role=option]'); if (li && !li.hasAttribute('aria-disabled')) choose(li); });
    list.addEventListener('pointermove', (e) => { const li = e.target.closest('li[role=option]'); if (li && li !== active && !li.hasAttribute('aria-disabled')) setActive(li); });
    el.addEventListener('keydown', (e) => {
      if (NAVKEYS.includes(e.key) && !(input && ['Home', 'End'].includes(e.key))) { e.preventDefault(); setActive(move(rows(), active, e.key)); }
      else if (e.key === 'Enter' || (e.key === ' ' && !input)) { e.preventDefault(); if (active) choose(active); }
      else if (!input && e.key.length === 1) {
        const now = Date.now(); typed = now - typedAt > 700 ? e.key : typed + e.key; typedAt = now;
        const hit = rows().find((li) => li.querySelector('.l').textContent.toLowerCase().startsWith(typed.toLowerCase())); if (hit) setActive(hit);
      }
    });
    if (input) input.addEventListener('input', () => {
      const q = input.value.trim().toLowerCase(); let n = 0;
      $$('li[role=option]', list).forEach((li) => { li.hidden = !!q && !li.textContent.toLowerCase().includes(q); if (!li.hidden) n++; });
      $$('li.g', list).forEach((g) => { let s = g.nextElementSibling, any = false; while (s && s.getAttribute('role') === 'option') { if (!s.hidden) any = true; s = s.nextElementSibling; } g.hidden = !any; });
      el.querySelector('.lb5-none').hidden = n > 0; setActive(rows()[0] || null); place();
    });
    openPop(b, el, {id: b.dataset.name, match: true, max: 380});
    focusEl.focus();
    setActive(list.querySelector('li[aria-selected=true]:not([aria-disabled])') || rows()[0] || null);
  }
  document.addEventListener('click', (e) => {
    const b = e.target.closest('.lb5-btn');
    if (b) { e.preventDefault(); if (pop && pop.anchor === b) closePop(); else openList(b); }
  });
  document.addEventListener('keydown', (e) => {
    const b = e.target.closest && e.target.closest('.lb5-btn');
    if (b && !pop && ['ArrowDown', 'ArrowUp'].includes(e.key)) { e.preventDefault(); openList(b); }
  });
  document.addEventListener('change', (e) => { if (e.target.tagName === 'SELECT') syncButton(e.target); $$('[data-menu]').forEach(syncMenuButton); });

  /* ---- Menu: one style for the Settings menu, Sort by, filters and row menus ---- */
  const ctl = (name) => document.querySelector(`[name="${CSS.escape(name)}"]`);
  const itemState = (it) => { const c = ctl(it.dataset.ctl); return !!c && (it.dataset.val != null ? c.value === it.dataset.val : c.checked); };
  /* A menu key that carries data-menu-label says what is chosen: "Sort by: Newest first". */
  function syncMenuButton(b) {
    if (!b.dataset.menuLabel) return;
    const m = document.getElementById('menu-' + b.dataset.menu); if (!m) return;
    const on = $$('[data-ctl]', m).filter(itemState).map((it) => it.textContent.trim());
    const t = b.querySelector('.mv'); if (t) t.textContent = on.length ? on.join(', ') : b.dataset.menuNone || 'None';
  }
  function openMenu(b) {
    const m = document.getElementById('menu-' + b.dataset.menu); if (!m) return;
    m.setAttribute('role', 'menu'); m.classList.add('menu5'); m.tabIndex = -1;
    if (!m.getAttribute('aria-label')) m.setAttribute('aria-label', b.getAttribute('aria-label') || b.textContent.trim());
    const items = $$('a, button', m);
    items.forEach((it) => {
      const kind = it.dataset.ctl ? (it.dataset.val != null ? 'menuitemradio' : 'menuitemcheckbox') : it.hasAttribute('aria-pressed') ? 'menuitemradio' : 'menuitem';
      it.setAttribute('role', kind); it.tabIndex = -1;
      if (it.dataset.ctl) it.setAttribute('aria-checked', String(itemState(it)));
      else if (it.hasAttribute('aria-pressed')) it.setAttribute('aria-checked', it.getAttribute('aria-pressed'));
      if (kind !== 'menuitem' && !it.querySelector('.tick')) it.insertAdjacentHTML('afterbegin', TICK);
    });
    openPop(b, m, {id: b.dataset.menu, align: b.dataset.align || 'start', max: 460});
    (m.querySelector('[aria-current], [aria-checked=true]') || items.find((it) => !it.disabled) || m).focus();
  }
  document.addEventListener('click', (e) => {
    const b = e.target.closest('[data-menu]');
    if (b) { e.preventDefault(); if (pop && pop.anchor === b) closePop(); else openMenu(b); return; }
    const it = pop && pop.el.classList.contains('menu5') && e.target.closest('a, button');
    if (!it || !pop.el.contains(it)) return;
    if (it.dataset.ctl) {
      const c = ctl(it.dataset.ctl);
      if (c) { if (it.dataset.val != null) c.value = it.dataset.val; else c.checked = !c.checked; c.dispatchEvent(new Event('change', {bubbles: true})); }
      $$('[data-ctl]', pop.el).forEach((x) => x.setAttribute('aria-checked', String(itemState(x))));
      if (it.dataset.val == null) return; /* a checkbox item keeps the menu open */
    }
    if (it.hasAttribute('aria-pressed')) { requestAnimationFrame(() => { if (pop) $$('[aria-pressed]', pop.el).forEach((x) => x.setAttribute('aria-checked', x.getAttribute('aria-pressed'))); }); return; }
    closePop(it.tagName !== 'A' && it.dataset.act !== 'open');
  });
  document.addEventListener('keydown', (e) => {
    if (!pop || !pop.el.classList.contains('menu5')) return;
    const items = $$('a, button', pop.el).filter((it) => !it.disabled);
    if (NAVKEYS.includes(e.key)) { e.preventDefault(); const n = move(items, document.activeElement, e.key); if (n) n.focus(); }
    else if (e.key.length === 1 && e.key !== ' ') { const hit = items.find((it) => it.textContent.trim().toLowerCase().startsWith(e.key.toLowerCase())); if (hit) hit.focus(); }
  });
  /* A row's menu: "More" with the row's actions. items: [label, attrs] or '-' for a rule. */
  U.rowMenu = (id, label, items) => `<button type="button" class="icon more5" data-menu="${esc(id)}" data-align="end" aria-haspopup="menu" aria-expanded="false" aria-label="More actions for ${esc(label)}" title="More actions"><svg viewBox="0 0 20 20" width="18" height="18" aria-hidden="true" focusable="false"><circle cx="4.500" cy="10" r="1.6" fill="currentColor"/><circle cx="10" cy="10" r="1.6" fill="currentColor"/><circle cx="15.500" cy="10" r="1.6" fill="currentColor"/></svg></button><div id="menu-${esc(id)}" hidden aria-label="Actions for ${esc(label)}">${items.map((it) => (it === '-' ? '<hr>' : it[1].startsWith('href=') ? `<a ${it[1]}>${it[0]}</a>` : `<button type="button" ${it[1]}>${it[0]}</button>`)).join('')}</div>`;
  U.menuKey = (id, label, body, o = {}) => `<button type="button" class="menukey5${o.cls ? ' ' + o.cls : ''}" data-menu="${esc(id)}" aria-haspopup="menu" aria-expanded="false"${o.state ? ` data-menu-label="${esc(label)}" data-menu-none="${esc(o.none || 'None')}"` : ''}${o.align ? ` data-align="${o.align}"` : ''}><span>${esc(label)}${o.state ? ': ' : ''}</span>${o.state ? '<b class="mv"></b>' : ''}${CHEV}</button><div id="menu-${esc(id)}" hidden aria-label="${esc(label)}">${body}</div>`;

  /* ---- Popover: anchored content (an explanation, a small form) ---- */
  U.popover = (b, p, id) => {
    if (pop && pop.anchor === b) { closePop(); return; }
    p.classList.add('popover5'); p.setAttribute('role', 'dialog'); p.tabIndex = -1;
    if (!p.getAttribute('aria-label') && p.querySelector('h3')) p.setAttribute('aria-label', p.querySelector('h3').textContent);
    if (!p.querySelector('.p5-close')) p.insertAdjacentHTML('afterbegin', '<button type="button" class="icon flat p5-close" data-act="u5-popclose" aria-label="Close">×</button>');
    openPop(b, p, {id, align: b.dataset.align || 'start', max: 560});
    U.enhance(p);
    (p.querySelector('input:not([type=hidden]), textarea, .lb5-btn') || p).focus();
  };
  document.addEventListener('click', (e) => {
    const b = e.target.closest('[data-pop]'); if (!b) return;
    e.preventDefault();
    const p = document.getElementById('pop-' + b.dataset.pop); if (p) U.popover(b, p, b.dataset.pop);
  });
  K.acts['u5-popclose'] = () => closePop();
  /* ---- Path: a field to type or paste a path in, and Browse… for the system's own chooser on the computer the dashboard runs on ---- */
  /* What was typed or pasted, as the path it names: Explorer's "Copy as path" puts it in quotes. */
  const cleanPath = (s) => { let t = String(s ?? '').trim(); const q = t[0]; if (t.length > 1 && (q === '"' || q === "'") && t.at(-1) === q) t = t.slice(1, -1).trim(); return t; };
  U.cleanPath = cleanPath;
  /* The path a field holds. One the page wrote (the chooser's answer, a suggestion, the saved value) is that path as it is:
   * a folder's name can end in a space. Only what a person typed or pasted is cleaned. */
  const pathOf = (inp) => (inp.dataset.exact !== undefined && inp.dataset.exact === inp.value ? inp.value : cleanPath(inp.value));
  /* Why this page has no chooser (a page open through Mana, a browser on another computer, no display), once the
   * dashboard has said so: in its state for a page through Mana, else in its answer to the first Browse…. */
  let noChooser = (((window.FX || {}).experiments || {}).remote || {}).no_browse || '';
  const pathNote = (wrap, why = '') => { const note = wrap.querySelector('.path5-why'); note.hidden = !why; note.textContent = why; };
  const chooserOff = (wrap) => { const why = noChooser, b = wrap.querySelector('[data-act=u5-browse]'); if (!why) return; b.disabled = true; b.title = why; pathNote(wrap, why); };
  /* The field is written by the page here (Browse…, a suggestion taken): its suggestions stay shut. */
  let quiet5 = false;
  const usePath = (inp, v, focus) => { quiet5 = true; try { inp.value = v ?? ''; inp.dataset.exact = inp.value; inp.dispatchEvent(new Event('input', {bubbles: true})); inp.dispatchEvent(new Event('change', {bubbles: true})); if (focus) inp.focus(); } finally { quiet5 = false; } };
  /* Suggestions (the interpreters found, the folders in use): a list under the field, open while it has the keyboard. */
  const sugOf = (inp) => (inp && inp.matches && inp.matches('.path5 input[role=combobox]') ? inp.closest('.path5').querySelector('.path5-list') : null);
  const sugMark = (inp, li) => { const list = sugOf(inp); $$('li.on', list).forEach((x) => x.classList.remove('on')); if (li) { li.classList.add('on'); inp.setAttribute('aria-activedescendant', li.id); if (li.scrollIntoView) li.scrollIntoView({block: 'nearest'}); } else inp.removeAttribute('aria-activedescendant'); };
  /* Under the field, or above it where the window has no room below; over the dialog's edge, not cut off by its scrolling body. */
  const sugPlace = (inp, list) => { const r = inp.getBoundingClientRect(), h = Math.min(list.scrollHeight || 0, 240), below = (window.innerHeight || 0) - r.bottom - 12, up = h > below && r.top - 12 > below;
    list.style.left = r.left + 'px'; list.style.width = r.width + 'px'; list.style.top = (up ? Math.max(8, r.top - 6 - h) : r.bottom + 6) + 'px'; };
  const sugClose = (inp) => { const list = sugOf(inp); if (!list) return; list.hidden = true; inp.setAttribute('aria-expanded', 'false'); sugMark(inp, null); };
  /* Every one, as a list of choices is: the one already in the field is among them, marked as the current one.
   * With `typed`, the ones that hold what is in the field. */
  const sugOpen = (inp, typed) => { const list = sugOf(inp); if (!list || quiet5) return; const has = pathOf(inp), q = typed ? has.toLowerCase() : ''; let n = 0;
    for (const li of $$('li[role=option]', list)) { const hit = li.dataset.val.toLowerCase().includes(q); li.hidden = !hit; n += hit; li.setAttribute('aria-selected', String(li.dataset.val === has)); }
    if (!n) { sugClose(inp); return; } list.hidden = false; sugPlace(inp, list); inp.setAttribute('aria-expanded', 'true'); sugMark(inp, null); };
  const sugTake = (inp, li) => { sugClose(inp); usePath(inp, li.dataset.val, true); };
  document.addEventListener('focusin', (e) => sugOpen(e.target, false));
  document.addEventListener('focusout', (e) => sugClose(e.target));
  document.addEventListener('input', (e) => { const inp = e.target; if (!inp.matches || !inp.matches('.path5 input')) return;
    /* A pasted path is shown as the path it is at once; a typed one when the field is left. */
    if (!quiet5) delete inp.dataset.exact;
    if (e.inputType === 'insertFromPaste' && inp.value !== cleanPath(inp.value)) inp.value = cleanPath(inp.value);
    sugOpen(inp, true); }, true);
  document.addEventListener('change', (e) => { const inp = e.target; if (inp.matches && inp.matches('.path5 input') && inp.value !== pathOf(inp)) inp.value = cleanPath(inp.value); }, true);
  document.addEventListener('pointerdown', (e) => { if (e.target.closest && e.target.closest('.path5-list')) e.preventDefault(); });
  /* The page or the dialog scrolled under an open list: it is shut, not left where the field was. */
  const sugShut = (e) => { const list = document.querySelector('.path5-list:not([hidden])'); if (list && !(e.target && e.target.closest && e.target.closest('.path5-list'))) sugClose(list.closest('.path5').querySelector('input')); };
  document.addEventListener('scroll', sugShut, true); window.addEventListener('resize', sugShut);
  document.addEventListener('click', (e) => { if (!e.target.closest) return; const li = e.target.closest('.path5-list li[role=option]');
    if (li) sugTake(li.closest('.path5').querySelector('input'), li);
    else { const list = sugOf(e.target); if (list && list.hidden) sugOpen(e.target, false); } });
  document.addEventListener('keydown', (e) => { const inp = e.target, list = sugOf(inp); if (!list) return;
    const rows = $$('li[role=option]:not([hidden])', list), on = list.querySelector('li.on');
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); if (list.hidden) { sugOpen(inp, false); return; } sugMark(inp, move(rows, on, e.key)); }
    else if (e.key === 'Enter' && !list.hidden && on) { e.preventDefault(); e.stopPropagation(); sugTake(inp, on); }
    else if (e.key === 'Escape' && !list.hidden) { e.preventDefault(); e.stopPropagation(); sugClose(inp); } }, true);
  const BROWSE_HINT_MS = 8000;
  K.acts['u5-browse'] = async (el) => { const wrap = el.closest('.path5'), inp = wrap.querySelector('input'), word = inp.dataset.pick || 'folder', place = el.closest('dialog') || {}; if (el.disabled) return;
    /* What the address says is open, whatever order it says it in (the first refresh may write it again). */
    const open = () => (location.hash.split('?')[1] || '').split('&').sort().join('&'), asked = open();
    el.disabled = true; el.setAttribute('aria-busy', 'true'); el.textContent = 'Choosing…';
    pathNote(wrap);
    /* The chooser opens in front. Only one that has not answered for a while is said to be open, and where to look for it. */
    const slow = setTimeout(() => { if (el.isConnected && el.getAttribute('aria-busy') === 'true') pathNote(wrap, `The ${word} chooser is open on this computer. It can be behind this window.`); }, BROWSE_HINT_MS);
    let a; try { a = await window.Boot.api('/api/manage/choose-path', {kind: word, title: inp.dataset.title || '', start: pathOf(inp)}); } catch (x) { a = {failed: x.message, available: x.status === 404 ? false : undefined}; }
    clearTimeout(slow); el.disabled = false; el.removeAttribute('aria-busy'); el.textContent = 'Browse…'; pathNote(wrap);
    /* No chooser here (the dashboard says why; one too old to have it does not): Browse… is off in every field of this
     * page, and the fields stay to be typed in. */
    if (a && a.available === false) { noChooser = a.reason || `The ${word} chooser is not available here.`; $$('.path5').forEach(chooserOff); }
    if (!el.isConnected) {
      /* The page was redrawn behind the chooser (its first refresh, two seconds after it loads), and the dialog with
       * it: the folder chosen goes to the same field as it is now. Only while the address still names the same dialog:
       * another one opened in its place (another upload server's) is not given this one's folder. */
      const now = a && a.path && open() === asked && place.id && document.getElementById(place.id);
      const to = now && now.open ? $$('.path5 input', now).find((x) => x.name === inp.name) : null;
      if (to) usePath(to, a.path, true);
      return; }
    if (a && a.path) usePath(inp, a.path, true);
    else if (a && a.cancelled) el.focus();
    else { if (a && a.available !== false) pathNote(wrap, `${String(a.failed || 'The chooser did not answer.').replace(/\.?$/, '.')} Type or paste the path instead.`); quiet5 = true; try { inp.focus(); } finally { quiet5 = false; } } };

  /* ---- Dialog: title, what it changes, a body that scrolls, a footer ---- */
  let opener = null, current = null, pushed = false, closing = false;
  const dlgEl = () => {
    let d = document.getElementById('u5dialog');
    if (!d) {
      d = document.createElement('dialog'); d.id = 'u5dialog'; d.className = 'dlg5'; d.setAttribute('aria-labelledby', 'u5d-title'); d.setAttribute('aria-describedby', 'u5d-what'); d.setAttribute('closedby', 'none');
      document.body.append(d);
      d.addEventListener('click', (e) => { if (e.target === d) U.close(); });
      d.addEventListener('cancel', (e) => { if (escaped()) e.preventDefault(); else if (pop) { e.preventDefault(); closePop(); } else if (!passing() && dirtyDialog()) { e.preventDefault(); ask(true, () => U.close()); } });
      /* The bookkeeping of a close is done once, at the moment it closes: the element's own close event comes a task later,
       * and a page redraw in between would otherwise find the address still naming the dialog and open it again. */
      d.addEventListener('close', () => shut(d));
    }
    return d;
  };
  const shut = (d) => {
        if (d.open || !current) return;
        /* Opened from the page: closing goes back over the entry opening made, so Forward reopens it. */
        const back = pushed && hashParts()[1].get('dlg') === (current && current.name); current = null; pushed = false;
        if (back) { closing = true; history.back(); } else setUrl({dlg: null, dlgArg: null, dlgView: null, menu: null});
        const t = opener && (opener.isConnected ? opener : opener.dataset && opener.dataset.name ? document.querySelector(`[data-name="${CSS.escape(opener.dataset.name)}"]`) : null); opener = null;
        if (t) t.focus();
  };
  U.open = (name, arg = '', view = '', fromUrl = false) => {
    const make = U.dialogs[name]; if (!make) return;
    closing = false;
    /* A dialog that cannot be drawn says so in its own place; the page behind it is untouched. */
    let spec; try { spec = make(arg, view); } catch (x) { window.Safe.report(`Dialog ${name}`, x); spec = {title: 'This dialog could not be drawn', what: '', body: window.Safe.html(`Dialog ${name}`, x), right: ['<button type="button" data-act="close">Close</button>']}; }
    if (!spec) return;
    closePop(false);
    const d = dlgEl();
    if (!d.open) { const a = document.activeElement; opener = a && a.closest('.menu5') && pop ? pop.anchor : a; }
    current = {name, arg, spec};
    settled = false;
    /* The element is drawn again: the form of the dialog before is not this one's. */
    window.Forms.drop(d);
    d.className = 'dlg5' + (spec.wide ? ' wide' : '') + (spec.small ? ' small' : '');
    d.innerHTML = `<header class="d5-head"><div class="d5-titles"><h2 id="u5d-title">${esc(spec.title)}</h2><p id="u5d-what" class="d5-what">${spec.what || ''}</p></div><button type="button" class="icon flat" data-act="close" aria-label="Close" title="Close">×</button></header>
      ${spec.top ? `<div class="d5-top">${spec.top}</div>` : ''}<div class="d5-body" tabindex="-1">${spec.body}</div>
      <footer class="d5-foot"><div class="d5-left">${spec.reset ? '<button type="button" data-act="u5-resetall">Reset all</button>' : ''}${(spec.left || []).join('')}</div><div class="d5-right">${(spec.right || []).join('')}${spec.primary || ''}</div></footer>`;
    const fresh = !d.open; if (fresh) d.showModal();
    /* Opening adds a history entry, so Back closes the dialog; changes inside it replace that entry. */
    if (fresh) pushed = !fromUrl;
    setUrl({dlg: name, dlgArg: arg || null, dlgView: view || null}, fresh && !fromUrl);
    /* The dialog gets its own form whatever the page's redraw does: each step is on its own. */
    K.refresh(); window.Safe.each(`Dialog ${name}`, [() => U.enhance(d), () => { if (spec.ready) spec.ready(d); }]);
    const first = d.querySelector('.d5-body [autofocus]') || d.querySelector('.d5-body :is(input:not([type=hidden]):not([disabled]), textarea, .lb5-btn:not([disabled]), button:not([disabled]))') || d.querySelector('.d5-foot button');
    if (first) first.focus({preventScroll: true});
    d.querySelector('.d5-body').scrollTop = 0;
    const stood = stoodIn; stoodIn = null;
    if (stood && stood.name === name && stood.arg === (arg || '')) { const n = d.querySelector(`.d5-body :is(input, textarea)[name="${CSS.escape(stood.field)}"]:not([disabled])`); if (n) { n.focus({preventScroll: true}); try { n.setSelectionRange(stood.a, stood.b); } catch { /* a box without a caret */ } } }
    const was = found, fb = d.querySelector('[data-u5-find]'); found = null;
    if (was && fb && was.name === name && was.arg === (arg || '')) { fb.value = was.text; fb.dispatchEvent(new Event('input', {bubbles: true})); if (was.focus) { fb.focus({preventScroll: true}); try { fb.setSelectionRange(was.a, was.b); } catch { /* a search box without a caret */ } } }
  };
  /* ---- Unsaved edits: leaving a page or a dialog that holds them asks first, in a small dialog of its own (Keep editing / Discard changes) ---- */
  let pass = 0, settled = false;
  const dirtyDialog = () => { const d = document.getElementById('u5dialog'); if (!d || !d.open || settled) return false;
    /* Text that cannot be read yet is not in the form's values, and is an edit all the same. */
    const terr = d.querySelector('[data-terr]'); if (terr && !terr.hidden) return true;
    /* A draft already kept for the run (Use for this run) and opened again is not an edit until it is changed again. */
    const l = window.Forms.of(d), was = l && (l.form.kept || l.form.saved); return !!was && JSON.stringify(l.form.values) !== JSON.stringify(was); };
  const dirtyPage = () => [...document.querySelectorAll('main textarea, main input[type=text][data-keep]')].some((n) => !n.disabled && !n.readOnly && n.value !== n.defaultValue);
  /* A session's notes typed and not saved are kept through a redraw: still unsaved. */
  const drafts = () => (window.K && window.K.noteDrafts) || {};
  U.dirty = () => dirtyDialog() || dirtyPage() || Object.keys(drafts()).length > 0;
  /* The dialog's edits were saved or used: closing it now asks nothing. */
  U.settle = () => { settled = true; };
  /* The question is a modal dialog above whatever is open. Keep editing is the default: Escape, the backdrop and a close
   * nobody answered all mean it. Discard changes lets the leaving through for a moment (pass) and does it. */
  let asking = null, escAt = 0;
  const answer = (go) => { const m = document.getElementById('u5leave'), q = asking; asking = null; if (m && m.open) m.close(); if (!q) return;
    if (go) { pass = Date.now(); if (!q.inDialog) { const d = drafts(); Object.keys(d).forEach((k) => delete d[k]); } q.leave(); }
    else if (q.stay) q.stay(); else if (q.from && q.from.isConnected) q.from.focus(); };
  /* Escape is answered here, on the key: a browser's own Escape lets a dialog's "cancel" be refused only once between two
   * presses of the mouse, so a second Escape would close a dialog over its unsaved edits (closedby="none" turns that off).
   * A browser that still sends "cancel" for the same key press finds it answered already (escaped). */
  const escaped = () => Date.now() - escAt < 150;
  document.addEventListener('keydown', (e) => { if (e.key !== 'Escape' || e.defaultPrevented || e.isComposing) return;
    const m = document.getElementById('u5leave'), d = document.getElementById('u5dialog'), top = m && m.open ? m : d && d.open ? d : null;
    if (!top || (e.target.closest && e.target.closest('dialog') && e.target.closest('dialog') !== top)) return;
    e.preventDefault(); escAt = Date.now(); if (top === m) answer(false); else U.close(); });
  const askEl = () => { let m = document.getElementById('u5leave'); if (m) return m;
    m = document.createElement('dialog'); m.id = 'u5leave'; m.className = 'dlg5 small leave5'; m.setAttribute('role', 'alertdialog'); m.setAttribute('aria-labelledby', 'u5l-title'); m.setAttribute('aria-describedby', 'u5l-text'); m.setAttribute('closedby', 'none');
    document.body.append(m);
    m.addEventListener('click', (e) => { const b = e.target.closest && e.target.closest('[data-leave]'); if (!b && e.target !== m) return; e.stopPropagation(); answer(!!b && b.dataset.leave === 'go'); });
    m.addEventListener('cancel', (e) => { e.preventDefault(); if (!escaped()) answer(false); });
    m.addEventListener('close', () => { if (!m.open) answer(false); });
    return m; };
  const ask = (inDialog, leave, stay) => { const m = askEl(), a = document.activeElement;
    asking = {inDialog, leave, stay, from: asking ? asking.from : a && a !== document.body ? a : null};
    m.innerHTML = `<header class="d5-head"><div class="d5-titles"><h2 id="u5l-title">Unsaved changes</h2></div></header><div class="d5-body"><p id="u5l-text">You have unsaved changes ${inDialog ? 'in this dialog' : 'on this page'}. If you leave now they will be lost.</p></div><footer class="d5-foot"><div class="d5-right"><button type="button" data-leave="stay" autofocus>Keep editing</button><button type="button" class="danger" data-leave="go">Discard changes</button></div></footer>`;
    closePop(false); if (!m.open) m.showModal();
    m.querySelector('[data-leave=stay]').focus(); };
  const passing = () => Date.now() - pass < 1500;
  /* The page an address names, without what it selects on that page.
   * Another experiment's page of the same name is another page. */
  const pageOf = (hash) => { const [path, qs] = hash.split('?'); const id = new URLSearchParams(qs || '').get('project'); return path + (id ? '?project=' + id : ''); };
  /* A link to another page, pressed over unsaved edits: asked before the address changes; "Discard changes" presses it again. */
  window.addEventListener('click', (e) => {
    const a = e.target.closest && e.target.closest('a[href^="#/"]'); if (!a || passing() || e.defaultPrevented || !(dirtyPage() || Object.keys(drafts()).length) || pageOf(a.getAttribute('href')) === pageOf(location.hash)) return;
    if (e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault(); e.stopPropagation(); ask(false, () => a.click(), () => a.focus());
  }, true);
  /* Back, Forward or an address typed over unsaved edits: the address goes back to this page's until the answer. */
  window.addEventListener('hashchange', (e) => {
    if (!e.oldURL || !e.newURL || passing()) return;
    const h = (u) => { const i = u.indexOf('#'); return i < 0 ? '' : u.slice(i); }, was = h(e.oldURL), to = h(e.newURL);
    if (U.clean(was) === U.clean(to) || !document.querySelector('main') || /[#&]token=/.test(to) || !U.dirty()) return;
    const inDialog = dirtyDialog(); if (!inDialog && pageOf(was) === pageOf(to)) return;
    e.stopImmediatePropagation();
    try { history.replaceState(null, '', location.pathname + location.search + was); } catch { return; }
    ask(inDialog, () => { settled = true; location.hash = to; });
  }, true);
  /* A reload or a closed tab: the browser asks, as it does for any page with unsaved edits. */
  window.addEventListener('beforeunload', (e) => { if (U.dirty()) { e.preventDefault(); e.returnValue = ''; } });
  window.addEventListener('hashchange', (e) => {
    if (!e.oldURL || !e.newURL) return;
    const h = (u) => { const i = u.indexOf('#'); return i < 0 ? '' : u.slice(i); };
    if (U.clean(h(e.oldURL)) !== U.clean(h(e.newURL)) || !document.querySelector('main')) return;
    e.stopImmediatePropagation(); closing = false;
    const got = U.take(hashParts()[1]);
    if (got.dlg) { if (!current || current.name !== got.dlg || (current.arg || '') !== (got.dlgArg || '')) { U.restore(got); pushed = true; } }
    else { pushed = false; closePop(false); U.close(); if (got.menu) U.restore(got); }
  }, true);
  /* A page redraw takes the dialog down and puts it back from the address (U.close(true)): only a real close is booked. */
  let stays = false, keepPop = false, found = null, stoodIn = null;
  /* A file chosen in a dialog and not read yet is in no form's values: a dialog opened again in its place would have none. */
  const chosen = (d) => [...d.querySelectorAll('input[type=file]')].some((n) => n.files && n.files.length > 0);
  U.close = (redraw = false) => { const d = document.getElementById('u5dialog'); if (!d || !d.open) return;
    /* A redraw nobody asked for leaves a dialog with unsaved edits as it stands: what was typed in it stays. */
    /* So does one that draws itself (stands): what was chosen in it is in the element, not in the address. */
    /* And one with a menu open in it: closed and opened again, the menu is another element, and a press that
     * began on the first one chooses nothing. The menu is left open as well (K.afterRender). */
    const menu = !!(pop && d.contains(pop.anchor));
    stays = redraw && K._bg === true && (dirtyDialog() || !!(current && current.spec.stands) || menu || chosen(d)); keepPop = stays && menu; if (stays) return;
    /* What is typed in a config editor's search is not an edit, and a redraw keeps it all the same (U.open puts it back). */
    const fb = redraw && current && d.querySelector('[data-u5-find]'); found = fb && fb.value ? {name: current.name, arg: current.arg || '', text: fb.value, focus: fb === document.activeElement, a: fb.selectionStart, b: fb.selectionEnd} : null;
    /* Nor is the field someone stands in: a redraw that opens the dialog again leaves them in it, and what they type next goes there. */
    const at = redraw && current && document.activeElement; stoodIn = at && d.contains(at) && at.name && at.matches('input, textarea') && !at.matches('[data-u5-find]') ? {name: current.name, arg: current.arg || '', field: at.name, a: at.selectionStart, b: at.selectionEnd} : null;
    if (!redraw && !passing() && dirtyDialog()) {
      /* Back took the dialog out of the address: it is named again while the question stands. */
      if (current && hashParts()[1].get('dlg') !== current.name) { setUrl({dlg: current.name, dlgArg: current.arg || null}, true); pushed = true; }
      ask(true, () => U.close()); return; }
    closePop(false); d.close(); if (!redraw) shut(d); };
  U.setView = (view) => setUrl({dlgView: view});
  K.arrived = () => U.arrived();
  /* A dialog that shows something read on demand is drawn again when it arrives. */
  U.arrived = () => { const d = document.getElementById('u5dialog'); if (d && d.open && current && current.spec.waits) { const top = d.querySelector('.d5-body').scrollTop; U.open(current.name, current.arg); d.querySelector('.d5-body').scrollTop = top; } };
  U.current = () => current;
  const oldClose = K.close;
  K.close = (redraw) => { U.close(redraw === true); oldClose(); };
  K.open = (name, arg) => U.open(name, arg);
  /* The kit calls this after a route rendered and after its own dialogs. */
  K.afterRender = (root) => { if (root === document) { if (keepPop && pop && pop.anchor.isConnected) keepPop = false; else closePop(false); } U.enhance(root); };

  /* ---- Fields: default, Changed, Reset, and the rule a value breaks ---- */
  const same = (a, b) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);
  const show = (v, d) => {
    if (d.type === 'present') return (d.choices || ['Not used', 'Used'])[v ? 1 : 0];
    if (d.type === 'bool' && v == null) return 'off (not set)';
    if (v == null || v === '') return d.none || 'not set';
    if (typeof v === 'boolean') return v ? 'on' : 'off';
    if (d.options) { const o = d.options.find((x) => x[0] === v); if (o) return o[1]; }
    if (d.type === 'duration') return v.frames != null ? `${v.frames} frames` : `${v.ms} ms`;
    if (Array.isArray(v)) return v.length ? v.join(', ') : 'none';
    if (typeof v === 'object') return Object.keys(v).length ? JSON.stringify(v) : 'none';
    return v + (d.unit ? ' ' + d.unit : '');
  };
  const getPath = (o, p) => p.split('.').reduce((x, k) => (x == null ? undefined : x[k]), o);
  const setPath = (o, p, v) => { const ks = p.split('.'); let x = o; ks.slice(0, -1).forEach((k) => { if (x[k] == null || typeof x[k] !== 'object') x[k] = {}; x = x[k]; }); if (v === undefined) delete x[ks.at(-1)]; else x[ks.at(-1)] = v; };
  U.getPath = getPath; U.setPath = setPath;
  /* A key the config leaves out has the source's default. */
  const fieldValue = (d, vals) => { const v = getPath(vals, d.path); return v === null && d.nullUsesDefault ? undefined : v; };
  const valOf = (d, vals) => { const v = fieldValue(d, vals); return v === undefined ? (d.def === undefined ? null : d.def) : v; };
  /* The rule a value breaks, in words; '' when it is fine. */
  U.check = (d, v) => {
    if (v == null || v === '' || (d.required && Array.isArray(v) && !v.length)) return d.required ? `${d.label} is required.` : '';
    const says = (t) => d.rule || t;
    if (d.type === 'number' || d.type === 'int') {
      if (typeof v !== 'number' || Number.isNaN(v)) return 'Enter a number.';
      if (d.type === 'int' && !Number.isInteger(v)) return says('Enter a whole number.');
      const u = d.unit ? ' ' + d.unit : '';
      if (d.xmin != null && !(v > d.xmin)) return says(`Must be more than ${d.xmin}${u}.`);
      if (d.min != null && v < d.min) return says(`Must be ${d.min}${u} or more.`);
      if (d.max != null && v > d.max) return says(`Must be ${d.max}${u} or less.`);
      if (d.xmax != null && !(v < d.xmax)) return says(`Must be less than ${d.xmax}${u}.`);
    }
    if (d.pattern && typeof v === 'string' && !new RegExp(d.pattern, 'u').test(v)) return says('Not in the expected form.');
    if (d.maxlength && String(v).length > d.maxlength) return says(`At most ${d.maxlength} characters.`);
    return '';
  };
  const visible = (d, vals) => !d.when || d.when(vals);
  /* The reference a field is compared with: the source's default, else the saved value. */
  /* What a field is compared with: its default, or in a config editor what is saved (the default where the file leaves it out). */
  const savedOf = (d, form) => (form.ref === 'saved' ? fieldValue(d, form.saved) : undefined);
  const refOf = (d, form) => { const s = savedOf(d, form); return s !== undefined ? s : d.def !== undefined ? d.def : getPath(form.saved, d.path); };
  /* A JSON field with nothing in it (no value, or an empty mapping or list) is an empty box, not "{}". */
  const jsonText = (v) => (v == null || (typeof v === 'object' && !Object.keys(v).length) ? '' : JSON.stringify(v));
  /* One row of a list of named values (a subject's other columns): its name, its value, and a key that takes it out. A value the file leaves out is shown as missing and stays so until typed in. */
  const pairRow = ([name, value]) => `<div class="pairs5-row"><input class="mono" data-fpath data-part="k" aria-label="Column" placeholder="column" autocomplete="off" spellcheck="false" value="${esc(name ?? '')}"><input data-fpath data-part="v" aria-label="Value" autocomplete="off" placeholder="${value === null ? '(missing)' : 'value'}"${value === null ? ' data-missing="1"' : ''} value="${esc(value ?? '')}"><button type="button" class="key small icon" data-act="u5-pair-del" aria-label="Remove column${name ? ` ${esc(name)}` : ''}">×</button></div>`;
  const readPairs = (box) => $$('.pairs5-row', box).map((r) => { const k = r.querySelector('[data-part=k]'), c = r.querySelector('[data-part=v]'); return [k.value.trim(), c.dataset.missing === '1' && !c.value ? null : c.value]; }).filter(([k]) => k);
  /* A folder or a file on this computer: a field that shows the whole path and is typed or pasted in, with Browse… beside it
   * (the system's own chooser). An option is [path, text, second line]: a suggestion under the field, never a row for nothing. */
  const pathWord = (d) => (d.pick === 'file' ? 'file' : 'folder');
  function pathControl(d, v, a, id) {
    const opts = (d.options || []).filter((o) => o[0] !== ''), word = pathWord(d), title = d.label.replace(/\s*\(optional\)$/, ''), off = noChooser;
    const list = opts.length ? `<ul role="listbox" class="path5-list" id="${id}-sug" aria-label="${esc(title)}: suggestions" hidden>${opts.map(([val, , desc], i) => `<li role="option" id="${id}-sug-${i}" data-val="${esc(val)}" aria-selected="${val === (v ?? '')}"><span class="l mono">${esc(val)}</span>${desc ? `<span class="d">${esc(desc)}</span>` : ''}<span class="cur">Current</span></li>`).join('')}</ul>` : '';
    return `<span class="path5"><input ${a} class="mono" type="text" autocomplete="off" spellcheck="false" data-pick="${word}" data-title="${esc(title)}" aria-describedby="${id}-why" placeholder="${esc(d.placeholder || `Choose or paste a ${word}…`)}" value="${esc(v ?? '')}" data-exact="${esc(v ?? '')}"${opts.length ? ` role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="${id}-sug"` : ''}><button type="button" data-act="u5-browse"${off ? ` disabled title="${esc(off)}"` : ''}>Browse…</button>${list}<span class="fhint path5-why" id="${id}-why" role="status"${off ? '' : ' hidden'}>${esc(off)}</span></span>`;
  }
  function control(d, v, id) {
    const a = `id="${id}" name="${esc(d.path)}" data-fpath="${esc(d.path)}"`;
    if (d.type === 'present') { const ch = d.choices || ['Not used', 'Used']; return `<div class="seg" role="radiogroup" aria-labelledby="${id}-l">${ch.map((t, i) => `<label><input type="radio" name="${esc(d.path)}" data-fpath="${esc(d.path)}" value="${i}"${!!v === !!i ? ' checked' : ''}>${esc(t)}</label>`).join('')}</div>`; }
    if (d.type === 'bool') return `<label class="sw"><input type="checkbox" role="switch" ${a}${v ? ' checked' : ''}>${esc(d.label)}</label>`;
    if (d.type === 'enum') {
      const opts = (d.nullable ? [['', d.none || 'Not set', d.noneDesc || '']] : []).concat(d.options);
      if (d.seg) return `<div class="seg" role="radiogroup" aria-labelledby="${id}-l">${opts.map(([val, t]) => `<label><input type="radio" name="${esc(d.path)}" data-fpath="${esc(d.path)}" value="${esc(val)}"${(v ?? '') === val ? ' checked' : ''}>${esc(t)}</label>`).join('')}</div>`;
      return `<select ${a}>${opts.map(([val, t, desc]) => `<option value="${esc(val)}"${(v ?? '') === val ? ' selected' : ''}${desc ? ` data-desc="${esc(desc)}"` : ''}>${esc(t)}</option>`).join('')}</select>`;
    }
    if (d.type === 'multi') return `<select ${a} multiple data-none="${esc(d.none || 'None chosen')}">${d.options.map(([val, t]) => `<option value="${esc(val)}"${(v || []).includes(val) ? ' selected' : ''}>${esc(t)}</option>`).join('')}</select>`;
    if (d.type === 'number' || d.type === 'int') {
      const inp = `<input class="num" type="number" ${a} inputmode="${d.type === 'int' ? 'numeric' : 'decimal'}" autocomplete="off"${d.min != null ? ` min="${d.min}"` : d.xmin != null ? ` min="${d.xmin}"` : ''}${d.max != null ? ` max="${d.max}"` : ''} step="${d.step || (d.type === 'int' ? 1 : 'any')}" value="${v ?? ''}"${d.nullable ? ` placeholder="${esc(d.none || 'Not set')}…"` : ''}>`;
      return d.unit ? `<span class="unit5">${inp}<span class="u" aria-hidden="true">${esc(d.unit)}</span></span>` : inp;
    }
    if (d.type === 'duration') { const fr = v && v.frames != null;
      return `<span class="dur5"><input class="num" type="number" ${a} data-part="n" min="0" step="${fr ? 1 : 'any'}" autocomplete="off" value="${v ? (fr ? v.frames : v.ms) ?? '' : ''}" aria-label="${esc(d.label)}, amount"><span class="seg" role="radiogroup" aria-label="${esc(d.label)}, unit">${['ms', 'frames'].map((u) => `<label><input type="radio" name="${esc(d.path)}-u" data-fpath="${esc(d.path)}" data-part="u" value="${u}"${(fr ? 'frames' : 'ms') === u ? ' checked' : ''}>${u}</label>`).join('')}</span></span>`; }
    if (d.type === 'color') return `<span class="color5"><span class="sw5" data-swatch data-css="background:${esc(v || '#000000')}" aria-hidden="true"></span><input class="mono" ${a} autocomplete="off" spellcheck="false" maxlength="7" value="${esc(v ?? '')}"></span>`;
    if (d.type === 'path') return pathControl(d, v, a, id);
    if (d.type === 'list') return `<input class="mono" ${a} autocomplete="off" spellcheck="false" value="${esc((v || []).join(', '))}" placeholder="${esc(d.placeholder || 'Comma separated…')}">`;
    if (d.type === 'json') return `<input class="mono" ${a} autocomplete="off" spellcheck="false" value="${esc(jsonText(v))}" placeholder="None">`;
    if (d.type === 'area') return `<textarea ${a} autocomplete="off"${d.mono ? ' class="mono" spellcheck="false"' : ''} rows="${d.rows || 3}" placeholder="${esc(d.placeholder || '')}">${esc(v ?? '')}</textarea>`;
    if (d.type === 'file') return `<input type="file" ${a}${d.accept ? ` accept="${esc(d.accept)}"` : ''}>`;
    if (d.type === 'pairs') return `<div class="pairs5" ${a} role="group" aria-label="${esc(d.label)}"><div class="pairs5-rows">${(v || []).map(pairRow).join('')}</div><button type="button" class="key small" data-act="u5-pair-add">＋ ${esc(d.add || 'Row')}</button></div>`;
    if (d.type === 'static') return `<p class="static5${d.mono ? ' mono' : ''}" id="${id}">${esc(v ?? '')}</p>`;
    return `<input ${a} type="${d.secret ? 'password' : d.url ? 'url' : 'text'}"${d.mono ? ' class="mono" spellcheck="false"' : ''} autocomplete="off"${d.maxlength ? ` maxlength="${d.maxlength}"` : ''} placeholder="${esc(d.placeholder || '')}" value="${esc(v ?? '')}">`;
  }
  /* One field. A free field (names, notes, extra arguments) has no default line. */
  U.field = (d, vals, saved, prefix = 'f5') => {
    const id = `${prefix}-${d.path.replace(/[^a-z0-9]+/gi, '-')}`, v = valOf(d, vals);
    const chips = (d.chips || []).map(([val, t]) => `<button type="button" class="chip5" data-act="u5-chip" data-fpath="${esc(d.path)}" data-val="${esc(JSON.stringify(val))}">${esc(t)}</button>`).join('');
    const hasRef = !d.free && d.type !== 'static' && d.type !== 'file';
    const req = d.required ? ' <span class="freq">Required</span>' : '', key = d.key ? `<span class="fkey mono">${esc(d.key)}</span>` : '';
    const label = d.type === 'bool' ? '' : d.type === 'enum' && d.seg || d.type === 'duration' || d.type === 'present' ? `<span class="flabel" id="${id}-l">${esc(d.label)}${req}</span>${key}` : `<label class="flabel" for="${d.type === 'enum' || d.type === 'multi' ? id + '-lb' : id}" id="${id}-l">${esc(d.label)}${req}</label>${key}`;
    /* Changed and Reset sit on the label's row, after the label, and wrap under it when the column is narrow. */
    const chg = `<span class="fchg" data-fchg hidden>Changed</span><button type="button" class="link5" data-act="u5-reset" data-fpath="${esc(d.path)}" hidden>Reset</button>`, onLabel = hasRef && d.type !== 'bool';
    return `<div class="fld5${d.wide ? ' wide' : ''}" data-fld="${esc(d.path)}"${visible(d, vals) ? '' : ' hidden'}>${label ? `<div class="lab5">${label}${onLabel ? `<span class="chg5">${chg}</span>` : ''}</div>` : ''}${control(d, v, id)}${d.type === 'bool' ? key : ''}
      ${chips ? `<div class="chips5" role="group" aria-label="${esc(d.label)} presets">${chips}</div>` : ''}${d.hint ? `<p class="fhint">${d.hint}</p>` : ''}
      ${d.status ? '<p class="fhint" data-fnote role="status" hidden></p>' : ''}
      ${hasRef ? `<p class="fmeta"><span data-fref></span>${onLabel ? '' : chg}</p>` : ''}<p class="ferr" data-ferr role="alert" hidden></p></div>`;
  };
  /* A form: sections of fields over one values object. Returns html; U.bind wires it. */
  U.fields = (form) => form.sections.map((s) => { const body = s.fields.map((d) => U.field(d, form.values, form.saved, form.id)).join('');
    return `<section class="d5-sec" data-sec="${esc(s.id || s.title)}"${s.when && !s.when(form.values) ? ' hidden' : ''}>${s.title ? `<h3>${esc(s.title)}</h3>` : ''}${s.note ? `<p class="muted d5-note">${s.note}</p>` : ''}${s.html || ''}<div class="fgrid5${s.cols === 1 ? ' one' : ''}">${body}</div></section>`; }).join('');
  const defsOf = (form) => form.sections.flatMap((s) => s.fields);
  const readControl = (d, box, form) => {
    const el = box.querySelector('[data-fpath]:not([data-part=u]):not(button)'); if (!el) return undefined;
    if (d.type === 'bool') return el.checked;
    if (d.type === 'present') return (box.querySelector('input:checked') || {}).value === '1' ? getPath(form.values, d.path) || JSON.parse(JSON.stringify(d.make)) : null;
    if (d.type === 'enum') { const val = d.seg ? (box.querySelector('input:checked') || {}).value ?? '' : el.value; if (val === '' && d.nullable) return null; const o = d.options.find((x) => String(x[0]) === val); return o ? o[0] : val; }
    if (d.type === 'multi') return [...el.selectedOptions].map((o) => o.value);
    if (d.type === 'number' || d.type === 'int') return el.value.trim() === '' ? null : Number(el.value);
    if (d.type === 'duration') { const n = el.value.trim() === '' ? null : Number(el.value), u = (box.querySelector('[data-part=u]:checked') || {}).value || 'ms'; /* One key, as config.models.Duration is written: a null beside it went into the file, and a value typed back to the saved one still read Changed. */ return u === 'frames' ? {frames: n} : {ms: n}; }
    if (d.type === 'list') { const parts = el.value.split(',').map((x) => x.trim()).filter(Boolean); return d.numbers ? parts.map(Number) : parts; }
    if (d.type === 'json') { if (el.value.trim() === '') return d.def && typeof d.def === 'object' ? (Array.isArray(d.def) ? [] : {}) : null; try { return JSON.parse(el.value); } catch { return el.value; } }
    if (d.type === 'pairs') return readPairs(box);
    if (d.type === 'static' || d.type === 'file') return undefined;
    if (d.type === 'path') { const t = pathOf(el); return t === '' && d.nullable ? null : t; }
    return el.value === '' && d.nullable ? null : el.value;
  };
  const writeControl = (d, box, v) => {
    const el = box.querySelector('[data-fpath]:not([data-part=u]):not(button)'); if (!el) return;
    if (d.type === 'bool') el.checked = !!v;
    else if (d.type === 'present') $$('input[type=radio]', box).forEach((r) => { r.checked = r.value === (v ? '1' : '0'); });
    else if (d.type === 'enum' && d.seg) $$('input[type=radio]', box).forEach((r) => { r.checked = r.value === String(v ?? ''); });
    else if (d.type === 'multi') [...el.options].forEach((o) => { o.selected = (v || []).includes(o.value); });
    else if (d.type === 'duration') { const fr = v && v.frames != null; el.value = v ? (fr ? v.frames : v.ms) ?? '' : ''; $$('[data-part=u]', box).forEach((r) => { r.checked = r.value === (fr ? 'frames' : 'ms'); }); }
    else if (d.type === 'list') el.value = (v || []).join(', ');
    else if (d.type === 'pairs') el.querySelector('.pairs5-rows').innerHTML = (v || []).map(pairRow).join('');
    else if (d.type === 'json') el.value = jsonText(v);
    else el.value = v ?? '';
    if (el.tagName === 'SELECT') syncButton(el);
  };
  /* Bring every field's default line, Changed mark, visibility and error up to date. */
  U.sync = (root, form) => {
    let errors = 0, changed = 0, shown = 0;
    for (const s of form.sections) { const sec = root.querySelector(`[data-sec="${CSS.escape(s.id || s.title)}"]`); if (sec) sec.hidden = !!(s.when && !s.when(form.values)); }
    for (const d of defsOf(form)) {
      const box = root.querySelector(`[data-fld="${CSS.escape(d.path)}"]`); if (!box) continue;
      const vis = visible(d, form.values) && !box.closest('section[hidden]'); box.hidden = !visible(d, form.values);
      const v = valOf(d, form.values), ref = refOf(d, form), err = vis ? (d.check ? d.check(v, form.values) : '') || U.check(d, v) : '';
      /* An empty required field says so only after it was left, or after the primary key was pressed. */
      const empty = v == null || v === '' || (Array.isArray(v) && !v.length), quiet = !!err && empty && !!(d.required || d.soft) && !form.tried && !(form.touched && form.touched.has(d.path));
      if (err) errors++; if (err && !quiet) shown++;
      if (d.status) { const note = box.querySelector('[data-fnote]'), message = d.status(form.values, form); note.hidden = !message; if (note.textContent !== message) note.textContent = message; }
      const e = box.querySelector('[data-ferr]'); if (!e) continue; e.hidden = !err || quiet; e.textContent = quiet ? '' : err; box.classList.toggle('bad', !!err && !quiet);
      const input = box.querySelector('input, textarea'); if (input) { if (err && !quiet) input.setAttribute('aria-invalid', 'true'); else input.removeAttribute('aria-invalid'); }
      const r = box.querySelector('[data-fref]');
      if (r) { const diff = d.type === 'present' ? !!v !== !!ref : !same(v, ref); if (diff && vis) changed++;
        r.textContent = `${d.def !== undefined && savedOf(d, form) === undefined ? 'Default' : 'Saved'}: ${show(ref, d)}`;
        box.querySelector('[data-fchg]').hidden = !diff; box.querySelector('[data-act="u5-reset"]').hidden = !diff; box.classList.toggle('changed', diff); }
      const sw = box.querySelector('[data-swatch]'); if (sw) sw.style.background = /^#[0-9a-f]{6}$/i.test(v || '') ? v : 'transparent';
      $$('.chip5', box).forEach((c) => c.setAttribute('aria-pressed', String(same(JSON.parse(c.dataset.val), v))));
    }
    form.errors = errors; form.changed = changed; form.shown = shown;
    const d = root.closest('dialog') || root;
    const ra = d.querySelector('[data-act="u5-resetall"]'); if (ra) ra.disabled = !changed;
    $$('[data-needs-valid]', d).forEach((b) => { b.disabled = shown > 0; });
    const st = d.querySelector('[data-fstate]'); if (st) st.textContent = shown ? `${shown} ${shown === 1 ? 'field needs' : 'fields need'} fixing` : changed ? `${changed} changed from ${form.refWord || 'the defaults'}` : `Nothing changed from ${form.refWord || 'the defaults'}`;
    if (form.onSync) form.onSync(root, form);
  };
  /* A form belongs to the dialog or pop-out it was drawn in, and is found from the element that was used (workspace_forms.js). */
  U.bind = (root, form) => { window.Forms.bind(root, form); U.sync(root, form); };
  U.formOf = (el) => window.Forms.of(el, (n) => (pop && pop.el === n ? pop.anchor : null));
  const fieldOf = (el, live = U.formOf(el)) => { if (!live) return null; const box = el.closest('[data-fld]'); if (!box || !live.root.contains(box)) return null; const d = defsOf(live.form).find((x) => x.path === box.dataset.fld); return d ? {d, box, live} : null; };
  const onEdit = (e) => {
    const hit = e.target.dataset && e.target.dataset.fpath != null && fieldOf(e.target); if (!hit) return;
    if (e.target.dataset.part === 'v' && e.target.dataset.missing) delete e.target.dataset.missing;
    const live = hit.live, v = readControl(hit.d, hit.box, live.form); if (v === undefined) return;
    if (hit.d.type === 'duration' && e.target.dataset.part === 'u') hit.box.querySelector('[data-part=n]').step = v.frames != null ? 1 : 'any';
    const previous = getPath(live.form.values, hit.d.path);
    setPath(live.form.values, hit.d.path, v);
    if (hit.d.device && v == null) setPath(live.form.values, hit.d.device, undefined);
    if (hit.d.onChange || hit.d.type === 'present' || hit.d.device) { if (hit.d.onChange) hit.d.onChange(live.form.values, live.form, previous); showAll(live, hit.d); }
    U.sync(live.root, live.form);
  };
  document.addEventListener('input', onEdit); document.addEventListener('change', onEdit);
  /* A field left by a press of the mouse says "Required" only once the press is over: its line makes the form taller, and a form
   * that moves between the press and the release puts the release on another element, so the click never reaches what was pressed. */
  let held = false, afterPress = null;
  let pressed = null;
  document.addEventListener('pointerdown', (e) => { held = true; pressed = e.target; }, true);
  const released = () => { held = false; const run = afterPress; afterPress = null; if (run) setTimeout(run, 0); };
  document.addEventListener('pointerup', released, true); document.addEventListener('pointercancel', released, true);
  document.addEventListener('focusout', (e) => { const hit = e.target.closest && fieldOf(e.target); if (!hit || !(hit.d.required || hit.d.soft)) return;
    /* Leaving one of a field's controls for another of its own (the list for Browse…) is not leaving the field, and neither is
     * the window losing the keyboard to the system's chooser while Browse… waits for it: nothing is said to be required yet. */
    const box = hit.box, inBox = (el) => !!el && typeof el.nodeType === 'number' && box.contains(el);
    /* A control that went away under the keyboard (Reset hides itself, a key is disabled) was not left by the person. */
    const gone = e.target.hidden || e.target.disabled || e.target.isConnected === false;
    if (gone || inBox(e.relatedTarget) || (held && inBox(pressed)) || box.querySelector('[aria-busy=true]') || (document.hasFocus && !document.hasFocus())) return;
    const live = hit.live; (live.form.touched = live.form.touched || new Set()).add(hit.d.path);
    const show = () => { if (live.root.isConnected) U.sync(live.root, live.form); };
    if (held) afterPress = show; else show(); });
  /* The primary key was pressed with fields still wrong: show every error and go to the first. */
  U.tryForm = (el) => { const live = U.formOf(el); if (!live) return false; live.form.tried = true; U.sync(live.root, live.form); const te = live.root.querySelector('[data-terr]'); return !!live.form.errors || !!(te && !te.hidden); };
  /* Every control is written again from the form's values: a setting that brings others with it (a part that is
   * there or not, a device's backend) changes what they hold, and a field must show what will be saved. */
  const showAll = (live, but, all) => { for (const d of defsOf(live.form)) { const b = live.root.querySelector(`[data-fld="${CSS.escape(d.path)}"]`); if (b && d !== but && (all || !b.contains(document.activeElement))) writeControl(d, b, valOf(d, live.form.values)); } };
  /* An editor of a saved config goes back to exactly what is saved: a setting the file does not have is taken out
   * again (with the parts left empty by it), not filled with its default, so that a reset config is the saved one. */
  const unset = (form, path) => { const ks = path.split('.'); for (let n = ks.length; n > 0; n--) { const up = ks.slice(0, n - 1).reduce((x, k) => (x == null ? undefined : x[k]), form.values); if (up == null || typeof up !== 'object') continue; const k = ks[n - 1]; if (n < ks.length && (getPath(form.saved, ks.slice(0, n).join('.')) !== undefined || up[k] == null || typeof up[k] !== 'object' || Object.keys(up[k]).length)) break; delete up[k]; } };
  const resetOne = (live, d) => { const form = live.form; const up = d.path.split('.').slice(0, -1).join('.'); if (up && getPath(form.values, up) === null) return;
    if (form.ref === 'saved' && savedOf(d, form) === undefined) unset(form, d.path);
    else { const ref = refOf(d, form); setPath(form.values, d.path, ref === undefined ? undefined : JSON.parse(JSON.stringify(ref ?? null))); }
    const box = live.root.querySelector(`[data-fld="${CSS.escape(d.path)}"]`); if (box) writeControl(d, box, valOf(d, form.values)); };
  Object.assign(K.acts, {
    'u5-reset': (el) => { const hit = fieldOf(el); if (!hit) return; const live = hit.live; resetOne(live, hit.d);
      /* A device's backend brings its own settings: back on the saved backend, the saved device is back whole,
       * with nothing of the backends that were tried left in it. */
      if (hit.d.device && live.form.ref === 'saved') { const was = getPath(live.form.saved, hit.d.device); setPath(live.form.values, hit.d.device, was === undefined ? undefined : JSON.parse(JSON.stringify(was))); }
      else if (hit.d.onChange) hit.d.onChange(live.form.values, live.form);
      showAll(live, hit.d, true); U.sync(live.root, live.form); const c = hit.box.querySelector('input, textarea, .lb5-btn'); if (c) c.focus(); },
    'u5-resetall': (el) => { const live = U.formOf(el); if (!live) return; /* A saved config comes back whole; defaults are set field by field, twice, since a setting inside a part that
       * was taken off is only reset once the part itself is back. */
      if (live.form.ref === 'saved' && live.form.saved) { /* What the file does not hold (a name being typed) stays, unless the part it sits in is not saved either. */ const kept = defsOf(live.form).filter((d) => (d.free || d.type === 'static' || d.type === 'file') && getPath(live.form.saved, d.path) === undefined && (!d.path.includes('.') || getPath(live.form.saved, d.path.split('.').slice(0, -1).join('.')) != null)).map((d) => [d.path, getPath(live.form.values, d.path)]); for (const k of Object.keys(live.form.values)) delete live.form.values[k]; Object.assign(live.form.values, JSON.parse(JSON.stringify(live.form.saved))); kept.forEach(([p, v]) => { if (v !== undefined) setPath(live.form.values, p, v); }); }
      else for (let pass = 0; pass < 2; pass++) defsOf(live.form).filter((d) => !d.free && d.type !== 'static' && d.type !== 'file').forEach((d) => resetOne(live, d)); /* What a field had set aside in the draft (form.aside) goes with the draft. */ delete live.form.aside; if (live.form.afterReset) live.form.afterReset(live.form); showAll(live, null, true); live.form.tried = false; live.form.touched = new Set(); U.sync(live.root, live.form); const tx = live.root.querySelector('#u5-text'); if (tx && live.form.text) { tx.value = live.form.text(); tx.classList.remove('bad'); const te = live.root.querySelector('[data-terr]'); te.hidden = true; te.textContent = ''; } K.toast(`Every field is back to ${live.form.refWord || 'its default'}`); },
    'u5-chip': (el) => { const hit = fieldOf(el); if (!hit) return; const live = hit.live, v = JSON.parse(el.dataset.val); setPath(live.form.values, hit.d.path, v); writeControl(hit.d, hit.box, v); U.sync(live.root, live.form); },
  });
  /* A dialog says what went wrong in one place: a full-width alert at the top of its body, never among the fields. */
  const labels = (form) => { const m = new Map(); for (const s of form.sections) for (const d of s.fields) if (d.path) m.set(d.path, s.title ? `${s.title} > ${d.label}` : d.label); return m; };
  U.say = (el, msg, bad = true, detail = '') => {
    const live = U.formOf(el), d = el && el.closest ? (live && live.root.tagName === 'DIALOG' ? live.root : el.closest('dialog')) : null, body = d && d.querySelector('.d5-body');
    if (!body) return false;
    if (el.closest('.popover5')) closePop(false);
    let n = body.querySelector(':scope > .derr'); if (!n) { n = document.createElement('div'); n.setAttribute('role', 'alert'); body.prepend(n); }
    n.className = `derr banner${bad ? ' bad' : ''}`;
    const known = live ? labels(live.form) : new Map(), at = (p) => { for (let q = String(p); q; q = q.includes('.') ? q.slice(0, q.lastIndexOf('.')) : '') { const k = known.has(q) ? q : [...known.keys()].find((x) => x.startsWith(q + '.')); if (k) return k; } return ''; };
    /* A fault of a whole group of settings is named by its section; Edit goes to the section's first field. */
    const name = (p) => known.get(p) || (at(p) ? `${known.get(at(p)).split(' > ')[0]} > ${p}` : '');
    const inner = window.Problem.read(msg) ? window.Problem.html(msg, {label: name, say: (x) => (x.words === window.Problem.UNKNOWN ? `Unknown setting: ${x.path}` : ''),
      key: (p) => (at(p) ? `<button type="button" class="key small" data-act="u5-goto" data-path="${esc(at(p))}" aria-label="Edit ${esc(known.get(at(p)))}">Edit</button>` : '')}) : `<span class="wrapany">${esc(msg)}</span>${detail ? `<details class="fold derr-more"><summary>Details</summary><pre class="display log wrapany" tabindex="0">${esc(detail)}</pre></details>` : ''}`;
    n.innerHTML = `<span class="lamp ${bad ? 'bad' : 'live'}" aria-hidden="true"></span><div class="derr-in">${inner}</div>`;
    body.scrollTop = 0; if (n.scrollIntoView) n.scrollIntoView({block: 'nearest'});
    return true;
  };
  const pairsChanged = (el) => { const hit = fieldOf(el); if (!hit) return; setPath(hit.live.form.values, hit.d.path, readPairs(hit.box)); U.sync(hit.live.root, hit.live.form); };
  K.acts['u5-pair-add'] = (el) => { const rows = el.closest('.pairs5').querySelector('.pairs5-rows'); rows.insertAdjacentHTML('beforeend', pairRow(['', ''])); rows.lastElementChild.querySelector('input').focus(); };
  K.acts['u5-pair-del'] = (el) => { const box = el.closest('.pairs5'), row = el.closest('.pairs5-row'), next = row.nextElementSibling || row.previousElementSibling; row.remove(); pairsChanged(box); (next ? next.querySelector('input') : box.querySelector('[data-act="u5-pair-add"]')).focus(); };
  /* A field is shown where it is: its view, the folds around it, and the first control in it. */
  U.reveal = (live, path) => { if (!live) return; const d = live.root, fv = d.querySelector('[data-view="fields"]');
    if (fv && fv.hidden) { const tab = d.querySelector('[data-act="u5-view"][data-arg="fields"]'); if (tab) K.acts['u5-view'](tab); if (fv.hidden) return; }
    const box = d.querySelector(`[data-fld="${CSS.escape(path)}"]`); if (!box) return;
    for (let x = box.closest('details:not([open])'); x; x = x.parentElement.closest('details:not([open])')) x.open = true;
    const c = [...box.querySelectorAll('input:not([type=hidden]), select, textarea, button')].find((x) => !x.closest('.chg5') && x.offsetWidth);
    box.scrollIntoView({block: 'center'}); if (c) c.focus({preventScroll: true}); };
  K.acts['u5-goto'] = (el) => U.reveal(U.formOf(el), el.dataset.path);
  U.rewrite = (form, root) => { for (const d of defsOf(form)) { const b = root.querySelector(`[data-fld="${CSS.escape(d.path)}"]`); if (b) writeControl(d, b, valOf(d, form.values)); } U.sync(root, form); };

  /* ---- YAML, the small subset a config uses: maps, lists, scalars ---- */
  const yScalar = (v) => {
    if (v === null || v === undefined) return 'null';
    if (typeof v === 'boolean' || typeof v === 'number') return String(v);
    return v === '' || /^[\s#\-?:,[\]{}&*!|>'"%@`]|: |\s#|\s$|^(true|false|null|yes|no|on|off|~)$|^[-+]?(\d|\.\d)/i.test(v) ? JSON.stringify(v) : v;
  };
  const isMap = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);
  const yFlow = (v) => (Array.isArray(v) ? `[${v.map(yFlow).join(', ')}]` : isMap(v) ? `{${Object.entries(v).map(([k, x]) => `${k}: ${yFlow(x)}`).join(', ')}}` : yScalar(v));
  U.yaml = (v, ind = '') => Object.entries(v).map(([k, x]) => (isMap(x) && Object.keys(x).length ? `${ind}${k}:\n${U.yaml(x, ind + '  ')}` : `${ind}${k}: ${yFlow(x)}`)).join('\n');
  const yValue = (s, n) => {
    s = s.trim();
    if (s === '' || s === 'null' || s === '~') return null;
    if (s === 'true' || s === 'false') return s === 'true';
    if (/^[-+]?(\d+\.?\d*|\.\d+)(e[-+]?\d+)?$/i.test(s)) return Number(s);
    if (s[0] === '"') { try { return JSON.parse(s); } catch { throw new Error(`Line ${n}: the quoted text is not closed.`); } }
    if (s[0] === "'") { if (s.length < 2 || s.at(-1) !== "'") throw new Error(`Line ${n}: the quoted text is not closed.`); return s.slice(1, -1).replace(/''/g, "'"); }
    if (s[0] === '[' || s[0] === '{') {
      const close = s[0] === '[' ? ']' : '}'; if (s.at(-1) !== close) throw new Error(`Line ${n}: “${s[0]}” is not closed.`);
      const parts = []; let depth = 0, cur = '', q = '';
      for (const ch of s.slice(1, -1)) { if (q) { cur += ch; if (ch === q) q = ''; } else if (ch === '"' || ch === "'") { q = ch; cur += ch; } else if ('[{'.includes(ch)) { depth++; cur += ch; } else if (']}'.includes(ch)) { depth--; cur += ch; } else if (ch === ',' && !depth) { parts.push(cur); cur = ''; } else cur += ch; }
      if (cur.trim()) parts.push(cur);
      if (s[0] === '[') return parts.map((p) => yValue(p, n));
      return Object.fromEntries(parts.map((p) => { const i = p.indexOf(':'); if (i < 0) throw new Error(`Line ${n}: “${p.trim()}” needs a key and a value.`); return [p.slice(0, i).trim(), yValue(p.slice(i + 1), n)]; }));
    }
    return s;
  };
  U.parseYaml = (text) => {
    const root = {}, stack = [{ind: -1, obj: root}];
    text.split('\n').forEach((raw, i) => {
      const n = i + 1; let line = raw, qq = '';
      for (let c = 0; c < raw.length; c++) { const ch = raw[c]; if (qq) { if (ch === qq) qq = ''; } else if (ch === '"' || ch === "'") qq = ch; else if (ch === '#' && (c === 0 || /\s/.test(raw[c - 1]))) { line = raw.slice(0, c).replace(/\s+$/, ''); break; } }
      if (!line.trim()) return;
      if (/\t/.test(line.match(/^\s*/)[0])) throw new Error(`Line ${n}: indent with spaces, not tabs.`);
      const ind = line.match(/^ */)[0].length, m = line.trim().match(/^([^:\s][^:]*):(?:\s+(.*))?$/);
      if (!m) throw new Error(`Line ${n}: expected “key: value”.`);
      while (stack.length > 1 && ind <= stack.at(-1).ind) stack.pop();
      const parent = stack.at(-1).obj;
      if (m[2] === undefined || m[2].trim() === '') { const o = {}; parent[m[1].trim()] = o; stack.push({ind, obj: o}); }
      else parent[m[1].trim()] = yValue(m[2], n);
    });
    return root;
  };

  /* The config as it would be written: no field its device or backend ignores, no device that is not there. */
  U.prune = (form) => {
    const out = JSON.parse(JSON.stringify(form.values));
    for (const d of defsOf(form)) { if (!visible(d, form.values) && getPath(out, d.path) !== undefined) setPath(out, d.path, undefined); if (d.device && getPath(out, d.path) == null) setPath(out, d.device, undefined); }
    const tidy = (o) => { for (const [k, v] of Object.entries(o)) { if (isMap(v)) { tidy(v); if (!Object.keys(v).length && k !== 'devices' && k !== 'event_lines' && k !== 'target') delete o[k]; } } return o; };
    return tidy(out);
  };

  /* ---- Config editor: Fields is the first view, Text (YAML | JSON) the second, kept in sync ---- */
  /* A figure or image at full size, with its name under it: a click or Enter on the small one opens it; Escape or the × closes it. */
  const large = (img) => { let d = document.getElementById('image5');
    if (!d) { d = document.createElement('dialog'); d.id = 'image5'; d.className = 'image5'; d.setAttribute('aria-labelledby', 'image5-cap');
      d.innerHTML = '<button type="button" class="key small icon" data-image5-close aria-label="Close image">×</button><img alt=""><p id="image5-cap" class="mono small"></p>'; document.body.append(d);
      d.addEventListener('click', (e) => { if (e.target === d || e.target.closest('[data-image5-close]')) d.close(); });
      d.addEventListener('close', () => { const back = d.from; d.from = null; if (back && back.isConnected) back.focus(); }); }
    d.querySelector('img').src = img.currentSrc || img.src; d.querySelector('img').alt = img.alt; d.querySelector('p').textContent = img.dataset.large; d.from = img; d.showModal(); };
  document.addEventListener('click', (e) => { const img = e.target.closest && e.target.closest('img[data-large]'); if (img) large(img); });
  document.addEventListener('keydown', (e) => { if ((e.key === 'Enter' || e.key === ' ') && e.target.matches && e.target.matches('img[data-large]')) { e.preventDefault(); large(e.target); } });
  /* A config editor's search: as it is typed, only the fields whose name, key, help or section holds every word stay; a section left with none goes too. */
  const find5 = (root, q) => { const words = q.toLowerCase().split(/\s+/).filter(Boolean); let shown = 0;
    $$('[data-view="fields"] .d5-sec', root).forEach((sec) => { const head = (sec.querySelector('h3') || {}).textContent || ''; let any = false;
      $$('.fld5', sec).forEach((f) => { const hay = `${head} ${f.dataset.fld} ${f.textContent}`.toLowerCase(), ok = words.every((w) => hay.includes(w)); f.toggleAttribute('data-miss', !ok); if (ok && !f.hidden) any = true; });
      sec.toggleAttribute('data-miss', !any && words.length > 0); if (any) shown++; });
    const none = root.querySelector('[data-u5-none]'); if (none) none.hidden = !words.length || shown > 0; };
  document.addEventListener('input', (e) => { const t = e.target; if (t && t.dataset && t.dataset.u5Find != null) find5(t.closest('dialog, .popover5') || document, t.value); });
  U.editor = (form, view, fmt = 'yaml', search = '') => {
    const shape = () => (form.toText ? form.toText(U.prune(form)) : U.prune(form));
    const text = () => (form.fmt === 'json' ? JSON.stringify(shape(), null, 2) : U.yaml(shape()));
    form.fmt = fmt; form.text = text; form.ref = 'saved'; form.refWord = form.refWord || 'the saved config';
    return {
      top: `<div class="d5-views"><div class="ftabs" role="tablist" aria-label="Edit as">${[['fields', 'Fields'], ['text', 'Text']].map(([v, t]) => `<button type="button" role="tab" aria-selected="${v === view}" data-act="u5-view" data-arg="${v}">${t}</button>`).join('')}</div><span class="fstate" data-fstate aria-live="polite"></span></div>`,
      body: `<div data-view="fields"${view === 'fields' ? '' : ' hidden'}>${search ? `<label class="f find find5"><span class="sr">${esc(search.replace(/…$/, ''))}</span><input type="search" data-u5-find name="u5-find" autocomplete="off" spellcheck="false" placeholder="${esc(search)}"></label><p class="muted" data-u5-none role="status" hidden>No setting matches. Clear the search to see them all.</p>` : ''}${U.fields(form)}</div>
        <div data-view="text" class="d5-text"${view === 'text' ? '' : ' hidden'}><div class="row"><div class="seg" role="radiogroup" aria-label="Text format">${[['yaml', 'YAML'], ['json', 'JSON']].map(([v, t]) => `<label><input type="radio" name="u5-fmt" value="${v}"${v === fmt ? ' checked' : ''}>${t}</label>`).join('')}</div><span class="muted">The same settings as text; what you type here changes the fields.</span></div>
        <label class="sr" for="u5-text">Config as text</label><textarea id="u5-text" class="code" name="config-text" spellcheck="false" autocomplete="off" autocapitalize="off" data-native></textarea><p class="ferr" data-terr role="alert" hidden></p></div>`,
      ready: (d) => { U.bind(d, form); d.querySelector('#u5-text').value = text(); },
    };
  };
  const textOf = (live) => live && live.root.querySelector('#u5-text');
  K.acts['u5-view'] = (el) => {
    const live = U.formOf(el); if (!live) return; const d = live.root, v = el.dataset.arg, t = textOf(live);
    if (v === 'fields' && t && !d.querySelector('[data-terr]').hidden) { K.toast('Fix the text first: it cannot be read yet'); return; }
    $$('[data-act="u5-view"]', d).forEach((b) => b.setAttribute('aria-selected', String(b === el)));
    $$('[data-view]', d).forEach((p) => { p.hidden = p.dataset.view !== v; });
    if (v === 'text') t.value = live.form.text(); else U.rewrite(live.form, d);
    U.setView(v); d.querySelector('.d5-body').scrollTop = 0;
  };
  document.addEventListener('change', (e) => { const live = e.target.name === 'u5-fmt' && U.formOf(e.target); if (live) { const t = textOf(live); if (!live.root.querySelector('[data-terr]').hidden) { e.target.checked = false; live.root.querySelector(`[name="u5-fmt"][value="${live.form.fmt}"]`).checked = true; K.toast('Fix the text first: it cannot be read yet'); return; } live.form.fmt = e.target.value; t.value = live.form.text(); } });
  let asked = 0;
  document.addEventListener('input', (e) => {
    const live = e.target.id === 'u5-text' && U.formOf(e.target); if (!live) return;
    const err = live.root.querySelector('[data-terr]'); let parsed = null, msg = '';
    try { parsed = live.form.fmt === 'json' ? JSON.parse(e.target.value) : U.parseYaml(e.target.value); if (!isMap(parsed)) throw new Error('The text must be a mapping of settings.'); }
    catch (x) { msg = live.form.fmt === 'json' ? 'Not valid JSON: ' + x.message : x.message; }
    const show = (m) => { err.hidden = !m; err.textContent = m; e.target.classList.toggle('bad', !!m); };
    const take = (v) => { live.form.values = live.form.fromText ? live.form.fromText(v) : v; U.sync(live.root, live.form); };
    show(msg);
    if (!msg) { take(parsed); return; }
    /* YAML this page's reader does not know (anchors, block text, …) is read by the server's own (POST /api/parameters). */
    if (live.form.fmt === 'json' || !window.Boot) return;
    const text = e.target.value, here = () => { const now = U.formOf(e.target); return !!now && now.form === live.form; }; clearTimeout(asked);
    asked = setTimeout(() => window.Boot.api('/api/parameters', {text}).then((a) => { if (!here() || e.target.value !== text) return; if (!isMap(a.values)) throw new Error('The text must be a mapping of settings.'); show(''); take(a.values); }).catch((x) => { if (here() && e.target.value === text) show(x.message); }), 400);
  });
})();
