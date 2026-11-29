/* A small page for the workspace dashboard's own scripts (load_workspace.mjs).
 *
 * The dashboard draws by writing HTML into elements and finding its nodes
 * again with selectors, so this is what stands in for the browser: an HTML
 * reader that builds a tree, and enough of Element and of the selector
 * language to run the page's code against that tree. No layout, no CSS, no
 * event dispatch (a test calls the page's own action for a click).
 *
 * Like fake_dom.mjs it is strict where leniency would hide a bug: a selector
 * it cannot read throws by name instead of matching nothing.
 */

const VOID = new Set(['input', 'br', 'img', 'hr', 'meta', 'link', 'source', 'col', 'wbr', 'area', 'base', 'embed', 'track', 'param']);
const RAW = new Set(['script', 'style', 'textarea', 'title']);
const BOOL = ['hidden', 'disabled', 'checked', 'selected', 'open', 'required', 'multiple', 'readOnly'];
const ENT = {amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: '\u00a0'};
const decode = (s) => s.replace(/&(#x?[0-9a-f]+|[a-z]+);/gi, (m, e) => (e[0] === '#' ? String.fromCodePoint(e[1].toLowerCase() === 'x' ? parseInt(e.slice(2), 16) : Number(e.slice(1))) : ENT[e] ?? m));
const encode = (s) => String(s).replace(/[&<>"]/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
const camel = (s) => s.replace(/-([a-z])/g, (m, c) => c.toUpperCase());
const dash = (s) => s.replace(/[A-Z]/g, (c) => '-' + c.toLowerCase());

/* ---- Selectors ---- */
const cache = new Map();
function splitTop(s, sep) {
  const out = []; let depth = 0, cur = '', q = '';
  for (const ch of s) {
    if (q) { cur += ch; if (ch === q) q = ''; continue; }
    if (ch === '"' || ch === "'") { q = ch; cur += ch; continue; }
    if (ch === '(' || ch === '[') depth++;
    if (ch === ')' || ch === ']') depth--;
    if (depth === 0 && ch === sep) { out.push(cur); cur = ''; } else cur += ch;
  }
  out.push(cur);
  return out;
}
function compound(src) {
  const tests = []; let s = src, m;
  if ((m = /^(\*|[a-zA-Z][\w-]*)/.exec(s))) { if (m[1] !== '*') { const t = m[1].toLowerCase(); tests.push((e) => e.localName === t); } s = s.slice(m[0].length); }
  while (s) {
    if ((m = /^#([\w-]+)/.exec(s))) { const id = m[1]; tests.push((e) => e.id === id); }
    else if ((m = /^\.([\w-]+)/.exec(s))) { const c = m[1]; tests.push((e) => e.classList.contains(c)); }
    else if ((m = /^\[\s*([\w:-]+)\s*(?:([~^$*|]?=)\s*(?:"([^"]*)"|'([^']*)'|([^\]\s]*)))?\s*\]/.exec(s))) {
      const [, name, op] = m, val = m[3] ?? m[4] ?? m[5];
      tests.push((e) => { const v = e.getAttribute(name); if (v === null) return false; if (!op) return true;
        return op === '=' ? v === val : op === '^=' ? v.startsWith(val) : op === '$=' ? v.endsWith(val) : op === '*=' ? v.includes(val) : op === '~=' ? v.split(/\s+/).includes(val) : v === val || v.startsWith(val + '-'); });
    } else if ((m = /^:(not|is|where|has)\(/.exec(s))) {
      let depth = 0, i = m[0].length - 1; for (; i < s.length; i++) { if (s[i] === '(') depth++; else if (s[i] === ')' && --depth === 0) break; }
      const inner = s.slice(m[0].length, i), kind = m[1], list = parse(inner);
      if (kind === 'has') tests.push((e) => e.querySelector(inner) !== null);
      else tests.push((e, scope) => (kind === 'not') !== list.some((c) => matchComplex(e, c, scope)));
      s = s.slice(i + 1); continue;
    } else if ((m = /^:([\w-]+)/.exec(s))) {
      const p = m[1];
      if (p === 'checked') tests.push((e) => !!e.checked || !!e.selected);
      else if (p === 'disabled') tests.push((e) => !!e.disabled);
      else if (p === 'enabled') tests.push((e) => !e.disabled);
      else if (p === 'scope') tests.push((e, scope) => e === scope);
      else if (p === 'first-child') tests.push((e) => !!e.parentNode && e.parentNode.children[0] === e);
      else if (p === 'last-child') tests.push((e) => !!e.parentNode && e.parentNode.children[e.parentNode.children.length - 1] === e);
      else if (p === 'empty') tests.push((e) => e.childNodes.length === 0);
      else if (p === 'focus' || p === 'focus-visible' || p === 'hover' || p === 'active') tests.push(() => false);
      else throw new Error(`soft_dom: the pseudo-class :${p} in "${src}" is not supported`);
    } else throw new Error(`soft_dom: cannot read the selector "${src}" at "${s}"`);
    s = s.slice(m[0].length);
  }
  return (e, scope) => tests.every((t) => t(e, scope));
}
function complex(src) {
  /* steps: [{test, comb}] where comb joins a step to the one before it */
  const toks = []; let depth = 0, cur = '', q = '';
  const s = src.trim();
  for (let i = 0; i < s.length; i++) {
    const ch = s[i];
    if (q) { cur += ch; if (ch === q) q = ''; continue; }
    if (ch === '"' || ch === "'") { q = ch; cur += ch; continue; }
    if (ch === '(' || ch === '[') depth++;
    if (ch === ')' || ch === ']') depth--;
    if (depth === 0 && (ch === ' ' || ch === '>' || ch === '+' || ch === '~')) { if (cur) { toks.push(cur); cur = ''; } if (ch !== ' ') toks.push(ch); else if (toks.length && !'>+~'.includes(toks[toks.length - 1])) toks.push(' '); continue; }
    cur += ch;
  }
  if (cur) toks.push(cur);
  const steps = []; let comb = null;
  for (const t of toks) { if (t === ' ' || t === '>' || t === '+' || t === '~') { if (t !== ' ' || comb === null || comb === ' ') comb = t; continue; } steps.push({test: compound(t), comb: steps.length ? comb || ' ' : null}); comb = null; }
  if (!steps.length) throw new Error(`soft_dom: empty selector in "${src}"`);
  return steps;
}
function parse(src) { let c = cache.get(src); if (!c) { c = splitTop(src, ',').map(complex); cache.set(src, c); } return c; }
function matchComplex(e, steps, scope, i = steps.length - 1) {
  if (!steps[i].test(e, scope)) return false;
  if (i === 0) return true;
  const comb = steps[i].comb;
  if (comb === '>') return !!e.parentNode && e.parentNode.nodeType === 1 && matchComplex(e.parentNode, steps, scope, i - 1);
  if (comb === ' ') { for (let p = e.parentNode; p && p.nodeType === 1; p = p.parentNode) if (matchComplex(p, steps, scope, i - 1)) return true; return false; }
  if (comb === '+') { const p = e.previousElementSibling; return !!p && matchComplex(p, steps, scope, i - 1); }
  for (let p = e.previousElementSibling; p; p = p.previousElementSibling) if (matchComplex(p, steps, scope, i - 1)) return true;
  return false;
}
export const matches = (e, sel, scope = e) => parse(sel).some((c) => matchComplex(e, c, scope));

/* ---- Nodes ---- */
class Text { constructor(text) { this.nodeType = 3; this.data = text; this.parentNode = null; } get textContent() { return this.data; } set textContent(v) { this.data = String(v); } remove() { if (this.parentNode) this.parentNode.removeChild(this); } cloneNode() { return new Text(this.data); } get isConnected() { return !!this.parentNode && this.parentNode.isConnected; } }

export class Element {
  constructor(doc, name) {
    this.ownerDocument = doc; this.nodeType = 1; this.localName = name.toLowerCase(); this.tagName = name.toUpperCase(); this.nodeName = this.tagName;
    this.attrs = new Map(); this.childNodes = []; this.parentNode = null; this.listeners = {}; this._style = {}; this._props = {};
    this.scrollTop = 0; this.scrollLeft = 0; this.offsetWidth = 0; this.offsetHeight = 0; this.clientWidth = 0; this.clientHeight = 0; this.scrollWidth = 0; this.scrollHeight = 0; this.offsetTop = 0; this.offsetLeft = 0;
    const el = this;
    this.dataset = new Proxy({}, {
      get: (t, k) => (typeof k === 'string' ? el.attrs.get('data-' + dash(k)) : undefined),
      set: (t, k, v) => { el.attrs.set('data-' + dash(k), String(v)); return true; },
      has: (t, k) => el.attrs.has('data-' + dash(k)),
      deleteProperty: (t, k) => { el.attrs.delete('data-' + dash(k)); return true; },
      ownKeys: () => [...el.attrs.keys()].filter((k) => k.startsWith('data-')).map((k) => camel(k.slice(5))),
      getOwnPropertyDescriptor: (t, k) => (el.attrs.has('data-' + dash(k)) ? {value: el.attrs.get('data-' + dash(k)), enumerable: true, configurable: true, writable: true} : undefined),
    });
    this.classList = {
      list: () => (el.attrs.get('class') || '').split(/\s+/).filter(Boolean),
      contains: (c) => this.classList.list().includes(c),
      add: (...cs) => { const l = this.classList.list(); for (const c of cs) if (!l.includes(c)) l.push(c); el.attrs.set('class', l.join(' ')); },
      remove: (...cs) => { el.attrs.set('class', this.classList.list().filter((c) => !cs.includes(c)).join(' ')); },
      toggle: (c, on) => { const has = this.classList.contains(c), want = on === undefined ? !has : !!on; if (want) this.classList.add(c); else this.classList.remove(c); return want; },
    };
    this.style = new Proxy(this._style, {get: (t, k) => (k === 'setProperty' ? (n, v) => { t[n] = v; } : k === 'removeProperty' ? (n) => { delete t[n]; } : k === 'getPropertyValue' ? (n) => t[n] ?? '' : t[k] ?? ''), set: (t, k, v) => { t[k] = v; return true; }});
  }
  /* attributes */
  getAttribute(n) { return this.attrs.has(n) ? this.attrs.get(n) : null; }
  setAttribute(n, v) { this.attrs.set(n, String(v)); }
  removeAttribute(n) { this.attrs.delete(n); }
  hasAttribute(n) { return this.attrs.has(n); }
  toggleAttribute(n, on) { const want = on === undefined ? !this.attrs.has(n) : !!on; if (want) this.attrs.set(n, ''); else this.attrs.delete(n); return want; }
  get id() { return this.attrs.get('id') || ''; } set id(v) { this.attrs.set('id', String(v)); }
  get className() { return this.attrs.get('class') || ''; } set className(v) { this.attrs.set('class', String(v)); }
  get name() { return this.attrs.get('name') || ''; } set name(v) { this.attrs.set('name', String(v)); }
  get type() { return this.attrs.get('type') || (this.localName === 'input' ? 'text' : this.localName === 'select' ? 'select-one' : this.localName === 'button' ? 'submit' : ''); } set type(v) { this.attrs.set('type', String(v)); }
  get title() { return this.attrs.get('title') || ''; } set title(v) { this.attrs.set('title', String(v)); }
  get href() { return this.attrs.get('href') || ''; } set href(v) { this.attrs.set('href', String(v)); }
  get src() { return this.attrs.get('src') || ''; } set src(v) { this.attrs.set('src', String(v)); }
  get placeholder() { return this.attrs.get('placeholder') || ''; } set placeholder(v) { this.attrs.set('placeholder', String(v)); }
  get tabIndex() { return Number(this.attrs.get('tabindex') ?? -1); } set tabIndex(v) { this.attrs.set('tabindex', String(v)); }
  get step() { return this.attrs.get('step') || ''; } set step(v) { this.attrs.set('step', String(v)); }
  get min() { return this.attrs.get('min') || ''; } set min(v) { this.attrs.set('min', String(v)); }
  get max() { return this.attrs.get('max') || ''; } set max(v) { this.attrs.set('max', String(v)); }
  get files() { return []; }
  get form() { return this.closest('form'); }
  get labels() { return []; }
  /* form state */
  /* What the markup gave the field, whatever was typed since. */
  get defaultValue() { return this.localName === 'textarea' ? this.textContent : (this.attrs.get('value') ?? ''); }
  set defaultValue(v) { if (this.localName === 'textarea') { const typed = this.value; this.textContent = String(v ?? ''); this._props.value = typed; } else this.attrs.set('value', String(v ?? '')); }
  get value() {
    if (this.localName === 'select') { const o = this.options.find((x) => x.selected) || this.options[0]; return o ? o.value : ''; }
    if ('value' in this._props) return this._props.value;
    if (this.localName === 'textarea') return this.textContent;
    if (this.localName === 'option') return this.attrs.has('value') ? this.attrs.get('value') : this.textContent;
    return this.attrs.get('value') ?? (this.type === 'checkbox' || this.type === 'radio' ? 'on' : '');
  }
  set value(v) {
    if (this.localName === 'select') { for (const o of this.options) o.selected = o.value === String(v); return; }
    this._props.value = String(v ?? '');
  }
  get options() { return this.localName === 'select' ? this.querySelectorAll('option') : []; }
  get selectedOptions() { return this.options.filter((o) => o.selected); }
  get selectedIndex() { const o = this.options; const i = o.findIndex((x) => x.selected); return i < 0 && o.length ? 0 : i; }
  set selectedIndex(i) { this.options.forEach((o, k) => { o.selected = k === i; }); }
  add(o) { this.append(o); }
  get text() { return this.textContent; }
  get label() { return this.attrs.get('label') || this.textContent; }
  /* tree */
  get children() { return this.childNodes.filter((n) => n.nodeType === 1); }
  get childElementCount() { return this.children.length; }
  get firstChild() { return this.childNodes[0] || null; }
  get lastChild() { return this.childNodes[this.childNodes.length - 1] || null; }
  get firstElementChild() { return this.children[0] || null; }
  get lastElementChild() { const c = this.children; return c[c.length - 1] || null; }
  get parentElement() { return this.parentNode && this.parentNode.nodeType === 1 ? this.parentNode : null; }
  sib(d, elements) { if (!this.parentNode) return null; const l = elements ? this.parentNode.children : this.parentNode.childNodes; return l[l.indexOf(this) + d] || null; }
  get nextElementSibling() { return this.sib(1, true); }
  get previousElementSibling() { return this.sib(-1, true); }
  get nextSibling() { return this.sib(1, false); }
  get previousSibling() { return this.sib(-1, false); }
  get isConnected() { for (let n = this; n; n = n.parentNode) if (n === this.ownerDocument.documentElement) return true; return false; }
  contains(n) { for (let x = n; x; x = x.parentNode) if (x === this) return true; return false; }
  node(x) { return x && typeof x === 'object' ? x : new Text(String(x)); }
  adopt(x) { const n = this.node(x); if (n.parentNode) n.parentNode.removeChild(n); n.parentNode = this; return n; }
  append(...xs) { for (const x of xs) this.childNodes.push(this.adopt(x)); }
  appendChild(x) { this.append(x); return x; }
  prepend(...xs) { xs.reverse().forEach((x) => this.childNodes.unshift(this.adopt(x))); }
  insertBefore(x, ref) { const n = this.adopt(x); const i = ref ? this.childNodes.indexOf(ref) : -1; if (i < 0) this.childNodes.push(n); else this.childNodes.splice(i, 0, n); return x; }
  removeChild(x) { const i = this.childNodes.indexOf(x); if (i >= 0) { this.childNodes.splice(i, 1); x.parentNode = null; } return x; }
  replaceChildren(...xs) { for (const c of this.childNodes) c.parentNode = null; this.childNodes = []; this.append(...xs); }
  remove() { if (this.parentNode) this.parentNode.removeChild(this); }
  before(...xs) { const p = this.parentNode; if (p) for (const x of xs) p.insertBefore(x, this); }
  after(...xs) { const p = this.parentNode; if (!p) return; let ref = this.nextSibling; for (const x of xs) p.insertBefore(x, ref); }
  replaceWith(...xs) { this.before(...xs); this.remove(); }
  cloneNode(deep) { const c = new Element(this.ownerDocument, this.localName); for (const [k, v] of this.attrs) c.attrs.set(k, v); if (deep) for (const n of this.childNodes) c.append(n.cloneNode(true)); return c; }
  /* content */
  get textContent() { return this.childNodes.map((n) => n.textContent).join(''); }
  set textContent(v) { this.replaceChildren(); if (v !== '' && v != null) this.append(new Text(String(v))); }
  get innerText() { return this.textContent; } set innerText(v) { this.textContent = v; }
  get innerHTML() { return this.childNodes.map(serialize).join(''); }
  set innerHTML(html) { this.replaceChildren(); parseInto(this, String(html)); }
  get outerHTML() { return serialize(this); }
  insertAdjacentHTML(where, html) {
    const box = new Element(this.ownerDocument, 'div'); parseInto(box, String(html)); const nodes = [...box.childNodes];
    if (where === 'beforeend') this.append(...nodes); else if (where === 'afterbegin') this.prepend(...nodes); else if (where === 'beforebegin') this.before(...nodes); else if (where === 'afterend') this.after(...nodes);
    else throw new Error(`soft_dom: insertAdjacentHTML("${where}")`);
  }
  insertAdjacentElement(where, el) { if (where === 'beforeend') this.append(el); else if (where === 'afterbegin') this.prepend(el); else if (where === 'beforebegin') this.before(el); else this.after(el); return el; }
  /* finding */
  matches(sel) { return matches(this, sel); }
  closest(sel) { for (let n = this; n && n.nodeType === 1; n = n.parentNode) if (matches(n, sel)) return n; return null; }
  walk(out, test, first) { for (const c of this.childNodes) { if (c.nodeType !== 1) continue; if (test(c)) { out.push(c); if (first) return true; } if (c.walk(out, test, first)) return true; } return false; }
  querySelectorAll(sel) { const list = parse(sel), out = []; this.walk(out, (e) => list.some((c) => matchComplex(e, c, this))); return out; }
  querySelector(sel) { const list = parse(sel), out = []; this.walk(out, (e) => list.some((c) => matchComplex(e, c, this)), true); return out[0] || null; }
  getElementsByTagName(t) { return this.querySelectorAll(t); }
  /* behaviour the page asks for and a test does not need */
  addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); }
  removeEventListener(type, fn) { this.listeners[type] = (this.listeners[type] || []).filter((f) => f !== fn); }
  dispatchEvent(ev) { ev.target = ev.target || this; for (let n = this; n; n = n.parentNode) for (const f of (n.listeners && n.listeners[ev.type]) || []) f(ev); for (const f of this.ownerDocument.listeners[ev.type] || []) f(ev); return true; }
  focus() { this.ownerDocument.activeElement = this; }
  blur() { if (this.ownerDocument.activeElement === this) this.ownerDocument.activeElement = this.ownerDocument.body; }
  click() {} select() {} scrollIntoView() {} scrollTo() {} setSelectionRange() {} setCustomValidity() {} reportValidity() { return true; } checkValidity() { return true; }
  setPointerCapture() {} releasePointerCapture() {} animate() { return {finished: Promise.resolve(), cancel() {}}; }
  getBoundingClientRect() { return {x: 0, y: 0, top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0}; }
  getClientRects() { return []; }
  showModal() { this.attrs.set('open', ''); } show() { this.attrs.set('open', ''); }
  close() { if (!this.attrs.has('open')) return; this.attrs.delete('open'); /* As in a browser, the close event comes after the script that closed it has run on. */ queueMicrotask(() => { for (const f of this.listeners.close || []) f({type: 'close', target: this}); }); }
  showPopover() {} hidePopover() {}
  getContext() { throw new Error('soft_dom: no canvas'); }
}
for (const p of BOOL) Object.defineProperty(Element.prototype, p, {
  get() { return this.attrs.has(p.toLowerCase()); },
  set(v) { if (v) this.attrs.set(p.toLowerCase(), ''); else this.attrs.delete(p.toLowerCase()); },
});

function serialize(n) {
  if (n.nodeType === 3) return encode(n.data);
  const a = [...n.attrs].map(([k, v]) => ` ${k}="${encode(v)}"`).join('');
  return VOID.has(n.localName) ? `<${n.localName}${a}>` : `<${n.localName}${a}>${n.childNodes.map(serialize).join('')}</${n.localName}>`;
}

const ATTR = /\s*([^\s"'<>/=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?/y;
export function parseInto(root, html) {
  const doc = root.ownerDocument; let cur = root, i = 0;
  const text = (t) => { if (t) cur.childNodes.push(Object.assign(new Text(decode(t)), {parentNode: cur})); };
  while (i < html.length) {
    const lt = html.indexOf('<', i);
    if (lt < 0) { text(html.slice(i)); break; }
    text(html.slice(i, lt));
    if (html.startsWith('<!--', lt)) { const e = html.indexOf('-->', lt + 4); i = e < 0 ? html.length : e + 3; continue; }
    if (html[lt + 1] === '!') { const e = html.indexOf('>', lt); i = e < 0 ? html.length : e + 1; continue; }
    if (html[lt + 1] === '/') {
      const e = html.indexOf('>', lt), name = html.slice(lt + 2, e).trim().toLowerCase();
      for (let n = cur; n && n !== root.parentNode; n = n.parentNode) if (n.localName === name && n !== root) { cur = n.parentNode; break; }
      i = e + 1; continue;
    }
    const m = /^<([a-zA-Z][\w:-]*)/.exec(html.slice(lt, lt + 60));
    if (!m) { text('<'); i = lt + 1; continue; }
    const el = new Element(doc, m[1]); let j = lt + m[0].length, selfClose = false;
    for (;;) {
      while (/\s/.test(html[j] || '')) j++;
      if (html[j] === '>') { j++; break; }
      if (html[j] === '/' && html[j + 1] === '>') { selfClose = true; j += 2; break; }
      if (j >= html.length) break;
      ATTR.lastIndex = j; const a = ATTR.exec(html);
      if (!a || a[0].length === 0) { j++; continue; }
      el.attrs.set(a[1].toLowerCase() === a[1] ? a[1] : a[1], decode(a[2] ?? a[3] ?? a[4] ?? ''));
      j = ATTR.lastIndex;
    }
    el.parentNode = cur; cur.childNodes.push(el);
    if (RAW.has(el.localName)) {
      const close = html.toLowerCase().indexOf(`</${el.localName}`, j), body = html.slice(j, close < 0 ? html.length : close);
      if (body) el.childNodes.push(Object.assign(new Text(el.localName === 'textarea' || el.localName === 'title' ? decode(body) : body), {parentNode: el}));
      i = close < 0 ? html.length : html.indexOf('>', close) + 1; continue;
    }
    if (!VOID.has(el.localName) && !selfClose) cur = el;
    i = j;
  }
}

export class Document {
  constructor(html = '') {
    this.nodeType = 9; this.listeners = {}; this.hidden = false; this.title = ''; this.readyState = 'complete'; this.cookie = '';
    this.documentElement = new Element(this, 'html');
    this.head = new Element(this, 'head'); this.body = new Element(this, 'body');
    this.documentElement.append(this.head, this.body);
    this.activeElement = this.body; this.onScript = null;
    if (html) parseInto(this.body, html);
    /* A script element put on the page is run by whoever made the page (load_workspace.mjs). */
    const doc = this, append = this.body.append.bind(this.body);
    this.body.append = (...xs) => { append(...xs); for (const x of xs) if (x && x.localName === 'script' && doc.onScript) doc.onScript(x); };
  }
  createElement(name) { return new Element(this, name); }
  createElementNS(ns, name) { return new Element(this, name); }
  createTextNode(t) { return new Text(String(t)); }
  createDocumentFragment() { return new Element(this, 'fragment'); }
  createRange() { return {selectNodeContents() {}, setStart() {}, setEnd() {}, getBoundingClientRect: () => ({top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0})}; }
  getElementById(id) { return this.documentElement.querySelector(`[id="${id}"]`); }
  querySelector(sel) { return matches(this.documentElement, sel) ? this.documentElement : this.documentElement.querySelector(sel); }
  querySelectorAll(sel) { return (matches(this.documentElement, sel) ? [this.documentElement] : []).concat(this.documentElement.querySelectorAll(sel)); }
  addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); }
  removeEventListener(type, fn) { this.listeners[type] = (this.listeners[type] || []).filter((f) => f !== fn); }
  dispatchEvent() { return true; }
  contains(n) { return this.documentElement.contains(n); }
  execCommand() { return false; }
  getSelection() { return {removeAllRanges() {}, addRange() {}}; }
}
