/* A path field (Register an experiment's folder and interpreter, Project settings' interpreter, a local upload server's
 * folder): a field that is typed or pasted in, with Browse… beside it. Browse… asks the dashboard for the system's own
 * chooser and fills the same field; where there is no chooser it is off and says why, and the field is still typed in.
 * Known paths (the interpreters found) are suggestions under the field. */
import test from 'node:test';
import assert from 'node:assert/strict';
import {loadWorkspace, answersFrom, fixture} from './load_workspace.mjs';

async function load(choose = () => ({available: true, cancelled: true}), change = () => {}) {
  const fx = fixture('current'), posts = []; change(fx);
  const page = await loadWorkspace({answer: answersFrom(fx, (path, body) => {
    if (path === '/api/manage/choose-path') { posts.push(body); return choose(body); }
    if (body !== undefined) return {ok: true};
    throw Object.assign(new Error('Not found'), {status: 404});
  })});
  const $ = (q) => page.document.querySelector(q), $$ = (q) => [...page.document.querySelectorAll(q)];
  const fld = (name) => $(`#u5dialog [data-fld="${name}"]`);
  const ev = (el, type, more = {}) => el.dispatchEvent({type, preventDefault() {}, stopPropagation() {}, ...more});
  /* What a person does in a field: types (or pastes) text, and leaves it. */
  const type = (inp, text, how = 'insertText') => { inp.value = text; ev(inp, 'input', {inputType: how}); };
  const leave = (inp) => { ev(inp, 'change'); ev(inp, 'focusout', {relatedTarget: null}); };
  const into = (inp) => { inp.focus(); ev(inp, 'focusin'); };
  /* The suggestions showing under a field, as their paths. */
  const shown = (name) => { const list = fld(name).querySelector('.path5-list'); return !list || list.hidden ? [] : [...list.querySelectorAll('li[role=option]')].filter((li) => !li.hidden).map((li) => li.dataset.val); };
  /* The one of them marked as the one the field holds. */
  const current = (name) => { const list = fld(name).querySelector('.path5-list'); return !list ? [] : [...list.querySelectorAll('li[role=option]')].filter((li) => li.getAttribute('aria-selected') === 'true').map((li) => li.dataset.val); };
  return {page, fx, posts, $, $$, fld, ev, type, leave, into, shown, current, values: () => page.window.Forms.of($('#u5dialog')).form.values};
}
const clean = (t) => assert.deepEqual(t.page.problems(), []);

test('Register: the experiment folder is a plain field with Browse… beside it: no list, no "Type a path"', async () => {
  const t = await load(); await t.page.open('register');
  const box = t.fld('folder'), inp = box.querySelector('.path5 input');
  assert.equal(inp.getAttribute('type'), 'text'); assert.equal(inp.value, '');
  assert.equal(inp.getAttribute('placeholder'), 'Choose or paste a folder…');
  assert.equal(inp.disabled, false); assert.equal(inp.readOnly, false);
  assert.equal(box.querySelector('[data-act="u5-browse"]').textContent, 'Browse…');
  assert.equal(box.querySelector('select'), null); assert.equal(box.querySelector('.lb5-btn'), null);
  assert.equal(box.querySelector('.path5-list'), null, 'no registered folders are offered');
  assert.equal(inp.hasAttribute('role'), false);
  assert.equal(box.querySelector('[data-act="u5-type"]'), null); assert.equal(box.querySelector('.path5-type'), null);
  assert.equal(t.page.window.K.acts['u5-type'], undefined); assert.equal(t.page.window.K.acts['u5-path'], undefined);
  assert.equal(box.querySelector('.path5-why').hidden, true);
  assert.ok(t.$(`#u5dialog label[for="${inp.id}"]`), 'the label names the field');
  clean(t);
});

test('Register: a folder is still required, and said so when Register is pressed with none', async () => {
  const t = await load(); await t.page.open('register');
  await t.page.act(t.$('#u5dialog [data-do="register"]'));
  assert.equal(t.fld('folder').querySelector('[data-ferr]').textContent, 'Experiment folder is required.');
  assert.equal(t.fld('folder').querySelector('[data-ferr]').hidden, false);
  assert.ok(t.page.dialog(), 'the dialog stays open');
});

test('typing in the field is the edit: the form holds it, the dialog has unsaved changes, and nothing is said to be required', async () => {
  const t = await load(); await t.page.open('register');
  const box = t.fld('folder'), inp = box.querySelector('input'), err = box.querySelector('[data-ferr]');
  assert.equal(t.page.U.dirty(), false);
  t.into(inp); t.type(inp, 'C:\\lab\\Experiments ü\\picker test'); await t.page.settle();
  assert.equal(t.values().folder, 'C:\\lab\\Experiments ü\\picker test', 'spaces and ü as typed');
  assert.equal(t.page.U.dirty(), true);
  assert.equal(err.hidden, true);
  /* Emptied and left: now it is required. */
  t.type(inp, ''); assert.equal(err.hidden, true, 'not while typing'); t.leave(inp); await t.page.settle();
  assert.equal(t.values().folder, ''); assert.equal(err.hidden, false); assert.equal(err.textContent, 'Experiment folder is required.');
  assert.deepEqual(t.posts, [], 'the chooser was never asked');
  clean(t);
});

test('a pasted path loses the quotes of Explorer’s "Copy as path" and the space around it', async () => {
  const t = await load(); await t.page.open('register');
  const inp = t.fld('folder').querySelector('input');
  t.type(inp, '  "C:\\alhazen-test\\Experiments ü\\pickertest"\n', 'insertFromPaste'); await t.page.settle();
  assert.equal(inp.value, 'C:\\alhazen-test\\Experiments ü\\pickertest', 'the field shows the path itself');
  assert.equal(t.values().folder, 'C:\\alhazen-test\\Experiments ü\\pickertest');
  /* Typed with quotes: the form never holds them, and the field drops them when it is left. */
  t.type(inp, " '/lab/my folder' "); await t.page.settle();
  assert.equal(inp.value, " '/lab/my folder' ", 'not rewritten under the caret');
  assert.equal(t.values().folder, '/lab/my folder');
  t.leave(inp); assert.equal(inp.value, '/lab/my folder');
  /* A quote that is part of the name stays. */
  const c = t.page.U.cleanPath;
  assert.equal(c('/lab/it"s'), '/lab/it"s'); assert.equal(c('"/lab/a'), '"/lab/a'); assert.equal(c('"'), '"'); assert.equal(c('""'), ''); assert.equal(c(null), '');
  clean(t);
});

test('Register sends the folder typed, and an empty interpreter as ""', async () => {
  const sent = []; const fx = fixture('current');
  const page = await loadWorkspace({answer: answersFrom(fx, (path, body) => { if (body !== undefined) { sent.push([path, body]); return {ok: true}; } throw Object.assign(new Error('Not found'), {status: 404}); })});
  await page.open('register');
  const d = page.document.querySelector('#u5dialog'), inp = d.querySelector('[data-fld="folder"] input');
  inp.value = '"C:\\lab\\Experiments ü\\pickertest"'; inp.dispatchEvent({type: 'input', inputType: 'insertFromPaste'});
  await page.act(d.querySelector('[data-do="register"]'));
  const post = sent.find(([path]) => path === '/api/manage/register');
  assert.ok(post, 'a register request went out');
  assert.equal(post[1].path, 'C:\\lab\\Experiments ü\\pickertest'); assert.equal(post[1].python, '');
});

test('Register: the interpreter is an empty field that reads "Find it in the folder", with the interpreters found as suggestions', async () => {
  const t = await load(); await t.page.open('register');
  const box = t.fld('python'), inp = box.querySelector('input'), list = box.querySelector('.path5-list');
  assert.equal(inp.value, ''); assert.equal(inp.getAttribute('placeholder'), 'Find it in the folder'); assert.equal(t.values().python, '');
  assert.equal(inp.getAttribute('role'), 'combobox'); assert.equal(inp.getAttribute('aria-expanded'), 'false'); assert.equal(inp.getAttribute('aria-controls'), list.id);
  assert.equal(list.hidden, true);
  const rows = [...list.querySelectorAll('li')];
  assert.ok(rows.length >= 1, 'the fixture has an interpreter');
  assert.ok(rows.every((li) => li.dataset.val !== ''), 'no empty row');
  assert.ok(rows.every((li) => li.getAttribute('aria-selected') === 'false' && !li.querySelector('.tick')), 'none is the current one: the field is empty');
  assert.equal(box.querySelector('select'), null);
  /* An explicit path overrides the default; Reset brings the empty field back. */
  t.type(inp, '/opt/py/bin/python'); await t.page.settle();
  assert.equal(t.values().python, '/opt/py/bin/python');
  await t.page.act(box.querySelector('[data-act="u5-reset"]'));
  assert.equal(t.values().python, ''); assert.equal(box.querySelector('input').value, '');
  clean(t);
});

test('suggestions open when the field takes the keyboard, narrow as it is typed in, and are taken with the arrows and Enter', async () => {
  const t = await load(undefined, (fx) => { fx.servers.servers = [{id: 'a', name: 'A', protocol: 'local', localPath: '/data/alpha'}, {id: 'b', name: 'B', protocol: 'local', localPath: '/data/beta'}, {id: 'c', name: 'C', protocol: 'local', localPath: '/mnt/gamma'}]; });
  await t.page.go('#/settings/servers'); await t.page.open('server');
  const live = t.page.window.Forms.of(t.$('#u5dialog')); live.form.values.protocol = 'local'; t.page.U.sync(live.root, live.form);
  const box = t.fld('localPath'), inp = box.querySelector('input'), list = box.querySelector('.path5-list');
  assert.deepEqual(t.shown('localPath'), [], 'shut until the field is used');
  t.into(inp);
  assert.equal(inp.value, '/data/alpha', 'a new one starts with the first folder in use');
  assert.deepEqual(t.shown('localPath'), ['/data/alpha', '/data/beta', '/mnt/gamma'], 'every one, the one in the field among them'); assert.equal(inp.getAttribute('aria-expanded'), 'true');
  assert.deepEqual(t.current('localPath'), ['/data/alpha'], 'which is marked as the current one');
  assert.equal(list.querySelector('li.on'), null, 'none is marked until an arrow is pressed');
  t.type(inp, '/DATA'); assert.deepEqual(t.shown('localPath'), ['/data/alpha', '/data/beta'], 'the ones that hold what is typed, in any case');
  assert.deepEqual(t.current('localPath'), [], 'what is typed is none of them');
  t.type(inp, '/nowhere'); assert.deepEqual(t.shown('localPath'), []); assert.equal(inp.getAttribute('aria-expanded'), 'false');
  /* Enter with no suggestion marked is not taken by the list. */
  let stopped = 0; t.ev(inp, 'keydown', {key: 'Enter', stopPropagation() { stopped += 1; }}); assert.equal(stopped, 0);
  t.type(inp, '/data');
  t.ev(inp, 'keydown', {key: 'ArrowDown'}); assert.equal(list.querySelector('li.on').dataset.val, '/data/alpha');
  assert.equal(inp.getAttribute('aria-activedescendant'), list.querySelector('li.on').id);
  t.ev(inp, 'keydown', {key: 'ArrowDown'}); assert.equal(list.querySelector('li.on').dataset.val, '/data/beta');
  t.ev(inp, 'keydown', {key: 'ArrowUp'}); t.ev(inp, 'keydown', {key: 'ArrowDown'});
  t.ev(inp, 'keydown', {key: 'Enter', stopPropagation() { stopped += 1; }}); await t.page.settle();
  assert.equal(stopped, 1, 'Enter takes the suggestion and does not press the dialog’s key');
  assert.equal(inp.value, '/data/beta'); assert.equal(t.values().localPath, '/data/beta');
  assert.deepEqual(t.shown('localPath'), [], 'shut once one is taken'); assert.equal(inp.hasAttribute('aria-activedescendant'), false);
  assert.equal(t.page.document.activeElement, inp);
  /* ArrowDown opens it again, whole, with the one now in the field marked; Escape shuts it and leaves the dialog open. */
  t.ev(inp, 'keydown', {key: 'ArrowDown'}); assert.deepEqual(t.shown('localPath'), ['/data/alpha', '/data/beta', '/mnt/gamma']); assert.deepEqual(t.current('localPath'), ['/data/beta']);
  t.ev(inp, 'keydown', {key: 'Escape', stopPropagation() { stopped += 1; }}); assert.deepEqual(t.shown('localPath'), []); assert.equal(stopped, 2);
  assert.ok(t.page.dialog());
  /* A press on a suggestion takes it; leaving the field shuts the list. */
  t.into(inp); const row = [...list.querySelectorAll('li')].find((li) => li.dataset.val === '/mnt/gamma');
  t.ev(row, 'click'); await t.page.settle();
  assert.equal(t.values().localPath, '/mnt/gamma'); assert.deepEqual(t.shown('localPath'), []);
  t.into(inp); assert.equal(t.shown('localPath').length, 3); assert.deepEqual(t.current('localPath'), ['/mnt/gamma']); t.leave(inp); assert.deepEqual(t.shown('localPath'), []);
  clean(t);
});

test('a local upload server with no folder known is a plain field with no suggestions', async () => {
  const t = await load(undefined, (fx) => { fx.servers.servers = []; }); await t.page.go('#/settings/servers'); await t.page.open('server');
  const live = t.page.window.Forms.of(t.$('#u5dialog')); live.form.values.protocol = 'local'; t.page.U.sync(live.root, live.form);
  const box = t.fld('localPath'), inp = box.querySelector('input');
  assert.equal(inp.getAttribute('placeholder'), 'Choose or paste a folder…'); assert.equal(box.querySelector('.path5-list'), null); assert.equal(box.querySelector('select'), null);
  t.type(inp, '/srv/uploads'); await t.page.settle(); assert.equal(t.values().localPath, '/srv/uploads');
  clean(t);
});

test('Project settings: the interpreter in use is in the field, and can be typed over', async () => {
  const t = await load(); await t.page.open('project');
  const box = t.fld('python'), inp = box.querySelector('.path5 input'), was = t.values().python;
  assert.ok(was, 'the fixture has an interpreter'); assert.equal(inp.value, was);
  assert.equal(box.querySelector('select'), null); assert.equal(box.querySelector('[data-act="u5-browse"]').textContent, 'Browse…');
  /* A list of choices shows the one chosen: the field's own interpreter is listed, marked as the current one, not an empty list. */
  t.into(inp); assert.deepEqual(t.shown('python'), [was], 'the list is whole on focus'); assert.deepEqual(t.current('python'), [was], 'and the one in the field is marked');
  assert.equal(inp.getAttribute('aria-expanded'), 'true'); assert.equal(box.querySelector('.path5-list li[aria-selected=true] .cur').textContent, 'Current');
  assert.equal(t.page.U.dirty(), false);
  t.type(inp, 'C:\\PyOrg312\\python.exe'); await t.page.settle();
  assert.equal(t.values().python, 'C:\\PyOrg312\\python.exe'); assert.equal(t.page.U.dirty(), true);
  assert.deepEqual(t.shown('python'), [], 'typing narrows the list'); t.type(inp, ''); assert.deepEqual(t.shown('python'), [was], 'emptied: the one found is offered'); assert.deepEqual(t.current('python'), [], 'and is no longer the current one');
  t.type(inp, was.slice(0, -1)); assert.deepEqual(t.shown('python'), [was]); assert.deepEqual(t.current('python'), []);
  t.type(inp, was); assert.deepEqual(t.current('python'), [was], 'typed in full: marked again');
  clean(t);
});

test('Browse… asks for the system’s folder chooser, is busy while it is open, and fills the field', async () => {
  const t = await load(() => ({available: true, path: 'C:\\lab\\Experiments ü\\pickertest'})); await t.page.open('register');
  const box = t.fld('folder'), key = box.querySelector('[data-act="u5-browse"]'), inp = box.querySelector('input');
  const events = []; inp.addEventListener('input', () => events.push('input')); inp.addEventListener('change', () => events.push('change'));
  const going = t.page.window.K.acts['u5-browse'](key);
  assert.equal(key.disabled, true); assert.equal(key.getAttribute('aria-busy'), 'true'); assert.equal(key.textContent, 'Choosing…');
  assert.equal(inp.disabled, false, 'the field is not locked');
  assert.equal(box.querySelector('.path5-why').hidden, true, 'the chooser opens in front: nothing is said about it');
  await going; await t.page.settle();
  assert.deepEqual(t.posts, [{kind: 'folder', title: 'Experiment folder', start: ''}]);
  assert.equal(key.disabled, false); assert.equal(key.hasAttribute('aria-busy'), false); assert.equal(key.textContent, 'Browse…');
  assert.equal(inp.value, 'C:\\lab\\Experiments ü\\pickertest');
  assert.deepEqual(events, ['input', 'change']);
  assert.equal(t.values().folder, 'C:\\lab\\Experiments ü\\pickertest', 'the form holds it');
  assert.equal(t.page.U.dirty(), true);
  assert.equal(box.querySelector('.path5-why').hidden, true); assert.equal(t.page.document.activeElement, inp);
  clean(t);
});

test('a path the chooser returned is never changed: a folder whose name ends in a space lands exactly; a pasted one is still cleaned', async () => {
  const sent = []; const fx = fixture('current');
  const page = await loadWorkspace({answer: answersFrom(fx, (path, body) => {
    if (path === '/api/manage/choose-path') return {available: true, path: '/Users/x/Data '};
    if (body !== undefined) { sent.push([path, body]); return {ok: true}; }
    throw Object.assign(new Error('Not found'), {status: 404});
  })});
  await page.open('register');
  const d = page.document.querySelector('#u5dialog'), box = d.querySelector('[data-fld="folder"]'), inp = box.querySelector('input');
  const ev = (type, more = {}) => inp.dispatchEvent({type, preventDefault() {}, stopPropagation() {}, ...more});
  const values = () => page.window.Forms.of(d).form.values;
  await page.window.K.acts['u5-browse'](box.querySelector('[data-act="u5-browse"]')); await page.settle();
  assert.equal(inp.value, '/Users/x/Data ', 'the field shows the chooser’s path as it is');
  assert.equal(values().folder, '/Users/x/Data ', 'the form holds it with its space');
  ev('change'); ev('focusout', {relatedTarget: null}); await page.settle();
  const now = d.querySelector('[data-fld="folder"] input');
  assert.equal(now.value, '/Users/x/Data ', 'leaving the field does not cut it'); assert.equal(values().folder, '/Users/x/Data ');
  await page.act(d.querySelector('[data-do="register"]'));
  const post = sent.find(([path]) => path === '/api/manage/register');
  assert.ok(post, 'a register request went out'); assert.equal(post[1].path, '/Users/x/Data ');
});

test('a path pasted over the chooser’s is cleaned as any pasted path is', async () => {
  const t = await load(() => ({available: true, path: '/Users/x/Data '})); await t.page.open('register');
  const box = t.fld('folder'), inp = box.querySelector('input');
  await t.page.window.K.acts['u5-browse'](box.querySelector('[data-act="u5-browse"]')); await t.page.settle();
  assert.equal(inp.value, '/Users/x/Data ');
  t.type(inp, '"/Users/x/Data"', 'insertFromPaste'); await t.page.settle();
  assert.equal(inp.value, '/Users/x/Data'); assert.equal(t.values().folder, '/Users/x/Data');
  t.type(inp, '/Users/x/Data '); await t.page.settle(); assert.equal(t.values().folder, '/Users/x/Data', 'the same text typed is typed text: trimmed');
  t.leave(inp); assert.equal(inp.value, '/Users/x/Data');
  clean(t);
});

/* The system's chooser takes the keyboard from the browser's window, and the key is disabled while it waits: both take the
 * focus out of the field, which is not the person leaving it. */
test('Browse… does not say the folder is required: not while the chooser is open, not after it is cancelled', async () => {
  let answer; const t = await load(() => new Promise((done) => { answer = done; })); await t.page.open('register');
  const box = t.fld('folder'), key = box.querySelector('[data-act="u5-browse"]'), inp = box.querySelector('input'), err = box.querySelector('[data-ferr]');
  const quiet = (why) => { assert.equal(err.hidden, true, why); assert.equal(err.textContent, '', why); };
  const out = (from, to = null) => from.dispatchEvent({type: 'focusout', relatedTarget: to});
  quiet('as the dialog opens');
  /* From the field to Browse…: one of the field's controls for another. */
  inp.focus(); out(inp, key); key.focus(); quiet('from the field to Browse…');
  /* The same where a pressed key takes no focus (Safari): the press is in the field. */
  key.dispatchEvent({type: 'pointerdown'}); out(inp); key.dispatchEvent({type: 'pointerup'});
  await t.page.settle(); quiet('a press on Browse…');
  const going = t.page.window.K.acts['u5-browse'](key);
  assert.equal(key.getAttribute('aria-busy'), 'true');
  out(key); await t.page.settle(); quiet('while the chooser is open');
  answer({available: true, cancelled: true}); await going; await t.page.settle();
  quiet('after it is cancelled'); assert.equal(t.page.document.activeElement, key);
  /* Leaving the field after that is leaving it: now it says so. */
  out(key, t.fld('python').querySelector('input')); await t.page.settle();
  assert.equal(err.hidden, false); assert.equal(err.textContent, 'Experiment folder is required.');
  clean(t);
});

/* The chooser opens in front, so nothing says where it is; only one that has not answered for some seconds is said to be open. */
test('Browse… says the chooser is open only when it has not answered for a while', async () => {
  let answer; const t = await load(() => new Promise((done) => { answer = done; })); await t.page.open('register');
  const box = t.fld('folder'), key = box.querySelector('[data-act="u5-browse"]'), why = box.querySelector('.path5-why');
  const waits = [], set = t.page.window.setTimeout;
  t.page.window.setTimeout = (fn, ms) => { if (ms >= 3000) { waits.push({fn, ms}); return -1; } return set(fn, ms); };
  const going = t.page.window.K.acts['u5-browse'](key);
  assert.equal(why.hidden, true); assert.equal(why.textContent, '');
  assert.equal(waits.length, 1, 'one wait of some seconds');
  await t.page.settle(); waits[0].fn();
  assert.equal(why.hidden, false); assert.match(why.textContent, /folder chooser is open on this computer/);
  answer({available: true, cancelled: true}); await going; await t.page.settle();
  assert.equal(why.hidden, true); assert.equal(why.textContent, '');
  /* Answered before the wait is over: the wait says nothing afterwards. */
  const again = t.page.window.K.acts['u5-browse'](key);
  await t.page.settle(); answer({available: true, cancelled: true}); await again; await t.page.settle();
  waits[1].fn();
  assert.equal(why.hidden, true); assert.equal(why.textContent, '');
  t.page.window.setTimeout = set;
  clean(t);
});

/* Reset hides itself while it has the keyboard: the browser takes the focus from it with nowhere to go, which is not
 * the person leaving the field. Seen on a Mac: a folder chosen, Reset, and the field said it was required. */
test('a folder chosen and then Reset does not say the folder is required, nor does Browse… after it', async () => {
  let answer; const t = await load(() => new Promise((done) => { answer = done; })); await t.page.open('register');
  const box = t.fld('folder'), key = box.querySelector('[data-act="u5-browse"]'), inp = box.querySelector('input'), err = box.querySelector('[data-ferr]'), reset = box.querySelector('[data-act="u5-reset"]');
  const quiet = (why) => { assert.equal(err.hidden, true, why); assert.equal(err.textContent, '', why); };
  let going = t.page.window.K.acts['u5-browse'](key);
  await t.page.settle(); answer({available: true, path: '/lab/new-experiment'}); await going; await t.page.settle();
  assert.equal(reset.hidden, false);
  inp.dispatchEvent({type: 'focusout', relatedTarget: reset}); reset.focus();
  await t.page.act(reset);
  assert.equal(reset.hidden, true); assert.equal(t.values().folder, ''); assert.equal(inp.value, '');
  reset.dispatchEvent({type: 'focusout', relatedTarget: null}); await t.page.settle();
  quiet('after Reset');
  going = t.page.window.K.acts['u5-browse'](key);
  key.dispatchEvent({type: 'focusout', relatedTarget: null}); await t.page.settle(); quiet('while the chooser is open again');
  answer({available: true, cancelled: true}); await going; await t.page.settle(); quiet('after it is cancelled');
  clean(t);
});

test('a window that loses the keyboard does not make its fields say they are required', async () => {
  const t = await load(); await t.page.open('register');
  const box = t.fld('folder'), inp = box.querySelector('input'), err = box.querySelector('[data-ferr]');
  t.page.document.hasFocus = () => false;
  inp.focus(); inp.dispatchEvent({type: 'focusout', relatedTarget: null}); await t.page.settle();
  assert.equal(err.hidden, true);
  t.page.document.hasFocus = () => true;
  inp.dispatchEvent({type: 'focusout', relatedTarget: null}); await t.page.settle();
  assert.equal(err.hidden, false, 'leaving it for another part of the page does');
  clean(t);
});

test('Browse… for the interpreter asks for a file, starting from the one in the field', async () => {
  const t = await load(() => ({available: true, path: '/opt/py/bin/python3'})); await t.page.open('register');
  const box = t.fld('python');
  await t.page.act(box.querySelector('[data-act="u5-browse"]'));
  assert.deepEqual(t.posts, [{kind: 'file', title: 'Python interpreter', start: ''}]);
  assert.equal(t.values().python, '/opt/py/bin/python3'); assert.equal(box.querySelector('input').value, '/opt/py/bin/python3');
  assert.deepEqual(t.shown('python'), [], 'the suggestions stay shut when Browse… fills the field');
  /* What was typed since, quotes and all, is where the chooser starts. */
  t.type(box.querySelector('input'), ' "/opt/other/python" ');
  await t.page.act(box.querySelector('[data-act="u5-browse"]'));
  assert.equal(t.posts[1].start, '/opt/other/python');
  clean(t);
});

test('a cancelled chooser changes nothing', async () => {
  const t = await load(() => ({available: true, cancelled: true})); await t.page.open('register');
  const box = t.fld('folder'), inp = box.querySelector('input'), key = box.querySelector('[data-act="u5-browse"]');
  t.type(inp, '/lab/typed'); await t.page.settle();
  await t.page.act(key);
  assert.equal(inp.value, '/lab/typed'); assert.equal(t.values().folder, '/lab/typed');
  assert.equal(key.disabled, false); assert.equal(key.textContent, 'Browse…');
  assert.equal(box.querySelector('.path5-why').hidden, true); assert.equal(box.querySelector('[data-ferr]').hidden, true);
  clean(t);
});

test('where the chooser cannot open, Browse… is off with the dashboard’s reason, in every path field, and the field is still typed in', async () => {
  const why = 'The dashboard runs without a display, so no window can be opened.';
  const t = await load(() => ({available: false, reason: why})); await t.page.open('register');
  const box = t.fld('folder'), key = box.querySelector('[data-act="u5-browse"]'), inp = box.querySelector('input');
  assert.equal(key.disabled, false, 'not known until it is asked');
  await t.page.act(key);
  assert.equal(key.disabled, true); assert.equal(key.getAttribute('title'), why); assert.equal(key.textContent, 'Browse…'); assert.equal(key.hasAttribute('aria-busy'), false);
  assert.equal(box.querySelector('.path5-why').hidden, false); assert.equal(box.querySelector('.path5-why').textContent, why);
  assert.equal(inp.getAttribute('aria-describedby'), box.querySelector('.path5-why').id);
  assert.equal(inp.disabled, false); assert.equal(t.page.document.activeElement, inp, 'the keyboard goes to the field');
  assert.equal(box.querySelector('[data-ferr]').hidden, true, 'and it is not said to be required');
  t.type(inp, '  /lab/typed  '); await t.page.settle();
  assert.equal(t.values().folder, '/lab/typed');
  /* The interpreter's Browse… is off as well, without being pressed. */
  const other = t.fld('python');
  assert.equal(other.querySelector('[data-act="u5-browse"]').disabled, true); assert.equal(other.querySelector('.path5-why').textContent, why);
  assert.equal(other.querySelector('input').disabled, false);
  /* And in a dialog opened afterwards. */
  await t.page.act(t.$('#u5dialog .d5-foot [data-act="close"]')); const stay = t.$('[data-act="u5-discard"]'); if (stay) await t.page.act(stay);
  await t.page.open('project');
  const later = t.fld('python');
  assert.equal(later.querySelector('[data-act="u5-browse"]').disabled, true); assert.equal(later.querySelector('[data-act="u5-browse"]').getAttribute('title'), why);
  assert.equal(later.querySelector('.path5-why').hidden, false); assert.equal(later.querySelector('input').disabled, false);
  assert.equal(t.posts.length, 1, 'asked once');
  clean(t);
});

test('a dashboard that has no chooser route (an older one) turns Browse… off too', async () => {
  const t = await load(() => { throw Object.assign(new Error('Not found'), {status: 404}); }); await t.page.open('register');
  const box = t.fld('folder');
  await t.page.act(box.querySelector('[data-act="u5-browse"]'));
  assert.equal(box.querySelector('[data-act="u5-browse"]').disabled, true);
  assert.match(box.querySelector('.path5-why').textContent, /chooser is not available here/);
  assert.equal(box.querySelector('input').disabled, false);
});

test('a chooser that fails for another reason says so and leaves Browse… on', async () => {
  const t = await load(() => { throw Object.assign(new Error('The dashboard did not answer'), {status: 500}); }); await t.page.open('register');
  const box = t.fld('folder');
  await t.page.act(box.querySelector('[data-act="u5-browse"]'));
  assert.equal(box.querySelector('[data-act="u5-browse"]').disabled, false);
  assert.equal(box.querySelector('.path5-why').textContent, 'The dashboard did not answer. Type or paste the path instead.');
  assert.equal(t.page.document.activeElement, box.querySelector('input'));
});
