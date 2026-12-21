/* A press on a control that a redraw replaced between the button going down and coming up still acts: the browser
 * sends no click for it, which is how typing a seed and pressing Start started nothing. */
import test from 'node:test';
import assert from 'node:assert/strict';
import {loadWorkspace, answersFrom, fixture} from './load_workspace.mjs';

async function load() {
  const page = await loadWorkspace({hash: '#/overview', answer: answersFrom(fixture('current'))});
  const doc = page.document, calls = [];
  page.window.K.acts['t-press'] = (el) => calls.push(el.dataset.arg);
  const button = (arg) => { const b = doc.createElement('button'); b.dataset.act = 't-press'; b.dataset.arg = arg; doc.body.append(b); return b; };
  const send = (el, type) => el.dispatchEvent({type, target: el, button: 0, preventDefault() {}});
  return {calls, button, send};
}

test('a control redrawn under the pointer takes the press', async () => {
  const t = await load(), down = t.button('start');
  t.send(down, 'mousedown'); down.remove();
  const up = t.button('start'); t.send(up, 'mouseup');
  assert.deepEqual(t.calls, ['start']);
});

test('a control still on the page is left to its click', async () => {
  const t = await load(), b = t.button('start');
  t.send(b, 'mousedown'); t.send(b, 'mouseup');
  assert.deepEqual(t.calls, []);
  t.send(b, 'click');
  assert.deepEqual(t.calls, ['start']);
});

test('another control in its place, or a disabled one, takes nothing', async () => {
  const t = await load(), down = t.button('delete-a');
  t.send(down, 'mousedown'); down.remove();
  t.send(t.button('delete-b'), 'mouseup');
  const again = t.button('start'); t.send(again, 'mousedown'); again.remove();
  const off = t.button('start'); off.disabled = true; t.send(off, 'mouseup');
  assert.deepEqual(t.calls, []);
});
