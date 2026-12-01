/* workspace_forms.js: a key acts on the form of its own dialog, never on the one bound last. */
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import vm from 'node:vm';

const ASSETS = new URL('../../src/alhazen/cli/assets/', import.meta.url);
const read = (name) => readFileSync(new URL(name, ASSETS), 'utf8');
const context = vm.createContext({});
vm.runInContext(`${read('workspace_forms.js')}\nglobalThis.Forms = Forms;`, context);
const F = context.Forms;

/* The least of an element that the lookup uses: a tag, classes, a parent and closest(). */
function el(tag, { cls = '', parent = null } = {}) {
  const n = { tagName: tag.toUpperCase(), classes: cls.split(' ').filter(Boolean), parentElement: parent };
  const hit = (x) => x.tagName === 'DIALOG' || x.classes.includes('popover5');
  n.closest = () => { for (let x = n; x; x = x.parentElement) if (hit(x)) return x; return null; };
  return n;
}

test('a key answers with the form bound to its own dialog', () => {
  const dialog = el('dialog'), key = el('button', { parent: el('footer', { parent: dialog }) });
  const rig = { id: 'rig', values: { monitor: { width_px: 2056 } } };
  F.bind(dialog, rig);
  const got = F.of(key);
  assert.equal(got.form, rig);
  assert.equal(got.root, dialog);
});

test('the dialog drawn again without a form does not answer with the form before it', () => {
  const dialog = el('dialog'), key = el('button', { parent: dialog });
  F.bind(dialog, { id: 'add', values: { from: 'alhazen/mac', name: 'mac', default: true } });
  F.drop(dialog); /* U.open draws the next dialog in the same element */
  assert.equal(F.of(key), null);
  const rig = { id: 'rig', values: {} };
  F.bind(dialog, rig);
  assert.equal(F.of(key).form, rig);
});

test('two dialogs keep their own forms whichever was bound last', () => {
  const a = el('dialog'), b = el('dialog');
  const fa = { id: 'a' }, fb = { id: 'b' };
  F.bind(a, fa); F.bind(b, fb);
  assert.equal(F.of(el('button', { parent: a })).form, fa);
  assert.equal(F.of(el('button', { parent: b })).form, fb);
});

test('a pop-out without a form answers with its opener\'s dialog', () => {
  const dialog = el('dialog'), opener = el('button', { parent: dialog });
  const form = { id: 'rig' };
  F.bind(dialog, form);
  const inside = el('div', { cls: 'popover5', parent: dialog });
  assert.equal(F.of(el('button', { parent: inside })).form, form);
  const moved = el('div', { cls: 'popover5', parent: el('body') });
  const save = el('button', { parent: moved });
  assert.equal(F.of(save), null);
  assert.equal(F.of(save, (n) => (n === moved ? opener : null)).form, form);
});

test('a pop-out with a form of its own answers with that one', () => {
  const dialog = el('dialog'), pop = el('div', { cls: 'popover5', parent: dialog });
  const outer = { id: 'outer' }, own = { id: 'own' };
  F.bind(dialog, outer); F.bind(pop, own);
  assert.equal(F.of(el('input', { parent: pop })).form, own);
});

test('a key outside any dialog has no form', () => {
  assert.equal(F.of(el('button', { parent: el('main') })), null);
  assert.equal(F.of(null), null);
});

test('no dialog action reads a shared last form', () => {
  for (const name of ['workspace_dialogs.js', 'workspace_actions.js', 'workspace_ui.js']) {
    const src = read(name);
    assert.ok(!/U5?\.live\(/.test(src), `${name} reads U.live()`);
    assert.ok(!/^\s*let live\b/m.test(src), `${name} keeps a shared live form`);
  }
  assert.match(read('workspace_dialogs.js'), /window\.A\.ctx\(el, /);
  assert.match(read('workspace_actions.js'), /window\.U5\.formOf\(el\)/);
});
