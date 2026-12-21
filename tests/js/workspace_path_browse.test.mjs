/* A path field (Register an experiment's folder and interpreter, a local upload server's folder): nothing chosen is a
 * placeholder on the button and never an empty row to tick; Browse… asks the dashboard for the system's own chooser and
 * takes what it gives; the line to type a path opens when the chooser cannot, and from its own "Type a path" key. */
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
  /* The list a field's button opens, as its rows: [text, ticked]; and its group labels. */
  const list = (name) => { fld(name).querySelector('.lb5-btn').dispatchEvent({type: 'click', preventDefault() {}});
    const rows = $$('.lb5 li[role=option]').map((li) => [li.querySelector('.l').textContent, li.getAttribute('aria-selected') === 'true']), groups = $$('.lb5 li.g').map((li) => li.textContent);
    fld(name).querySelector('.lb5-btn').dispatchEvent({type: 'click', preventDefault() {}});
    return {rows, groups}; };
  return {page, fx, posts, $, $$, fld, list, values: () => page.window.Forms.of($('#u5dialog')).form.values};
}
const clean = (t) => assert.deepEqual(t.page.problems(), []);

test('Register: with no folder chosen the button shows a placeholder and the list has no empty, ticked row', async () => {
  const t = await load(); await t.page.open('register');
  const box = t.fld('folder'), sel = box.querySelector('select'), val = box.querySelector('.lb5-val');
  assert.equal(val.textContent, 'Choose a folder…'); assert.ok(val.classList.contains('ph'), 'muted');
  assert.equal(sel.value, '');
  const {rows, groups} = t.list('folder');
  assert.ok(rows.length >= 1, 'the registered folders are listed');
  assert.ok(rows.every(([text]) => text !== ''), 'no empty row');
  assert.ok(rows.every(([, ticked]) => !ticked), 'nothing is ticked');
  assert.deepEqual(groups, ['Registered here'], 'the registered folders are under their own label');
  assert.deepEqual(rows.map(([text]) => text), t.page.K.projects.map((x) => x.path));
  clean(t);
});

test('Register: a folder is still required, and said so when Register is pressed with none', async () => {
  const t = await load(); await t.page.open('register');
  await t.page.act(t.$('#u5dialog [data-do="register"]'));
  assert.equal(t.fld('folder').querySelector('[data-ferr]').textContent, 'Experiment folder is required.');
  assert.equal(t.fld('folder').querySelector('[data-ferr]').hidden, false);
  assert.ok(t.page.dialog(), 'the dialog stays open');
});

test('Register: the interpreter’s own empty choice, "Find it in the folder", is listed and ticked', async () => {
  const t = await load(); await t.page.open('register');
  assert.equal(t.fld('python').querySelector('.lb5-val').textContent, 'Find it in the folder');
  assert.equal(t.fld('python').querySelector('.lb5-val').classList.contains('ph'), false);
  const {rows} = t.list('python');
  assert.deepEqual(rows[0], ['Find it in the folder', true]);
  assert.equal(rows.filter(([, ticked]) => ticked).length, 1);
  /* Another interpreter chosen, then Reset: the empty choice is ticked again, with no second empty row. */
  await t.page.act(t.fld('python').querySelector('[data-act="u5-type"]'));
  t.fld('python').querySelector('.path5-type input').value = '/opt/py/bin/python';
  await t.page.act(t.fld('python').querySelector('[data-act="u5-path"]'));
  assert.equal(t.values().python, '/opt/py/bin/python');
  await t.page.act(t.fld('python').querySelector('[data-act="u5-reset"]'));
  assert.equal(t.values().python, '');
  const after = t.list('python').rows;
  assert.deepEqual(after.filter(([text]) => text === 'Find it in the folder'), [['Find it in the folder', true]]);
  assert.ok(after.every(([text]) => text !== ''));
  clean(t);
});

test('Browse… asks for the system’s folder chooser, is busy while it is open, and takes the folder it gives', async () => {
  const t = await load(() => ({available: true, path: '/lab/new-experiment'})); await t.page.open('register');
  const box = t.fld('folder'), key = box.querySelector('[data-act="u5-browse"]'), sel = box.querySelector('select');
  const events = []; sel.addEventListener('input', () => events.push('input')); sel.addEventListener('change', () => events.push('change'));
  const going = t.page.window.K.acts['u5-browse'](key);
  assert.equal(key.disabled, true); assert.equal(key.getAttribute('aria-busy'), 'true'); assert.equal(key.textContent, 'Choosing…');
  assert.match(box.querySelector('.path5-why').textContent, /folder chooser is open on this computer/);
  await going; await t.page.settle();
  assert.deepEqual(t.posts, [{kind: 'folder', title: 'Experiment folder', start: ''}]);
  assert.equal(key.disabled, false); assert.equal(key.hasAttribute('aria-busy'), false); assert.equal(key.textContent, 'Browse…');
  assert.equal(sel.value, '/lab/new-experiment'); assert.equal(box.querySelector('.lb5-val').textContent, '/lab/new-experiment');
  assert.equal(box.querySelector('.lb5-val').classList.contains('ph'), false);
  assert.deepEqual(events, ['input', 'change']);
  assert.equal(t.values().folder, '/lab/new-experiment', 'the form holds it');
  assert.equal(box.querySelector('.path5-type').hidden, true, 'no line to type in'); assert.equal(box.querySelector('.path5-why').hidden, true);
  const {rows} = t.list('folder');
  assert.deepEqual(rows.filter(([, ticked]) => ticked), [['/lab/new-experiment', true]]);
  assert.deepEqual(rows[0], ['/lab/new-experiment', true], 'above "Registered here", which it is not');
  assert.equal(sel.querySelector('optgroup option[value="/lab/new-experiment"]'), null);
  clean(t);
});

test('Browse… for the interpreter asks for a file, starting from the one chosen', async () => {
  const t = await load(() => ({available: true, path: '/opt/py/bin/python3'})); await t.page.open('register');
  await t.page.act(t.fld('python').querySelector('[data-act="u5-browse"]'));
  assert.deepEqual(t.posts, [{kind: 'file', title: 'Python interpreter', start: ''}]);
  assert.equal(t.values().python, '/opt/py/bin/python3');
  await t.page.act(t.fld('python').querySelector('[data-act="u5-browse"]'));
  assert.equal(t.posts[1].start, '/opt/py/bin/python3');
  clean(t);
});

test('a cancelled chooser changes nothing', async () => {
  const t = await load(() => ({available: true, cancelled: true})); await t.page.open('register');
  const box = t.fld('folder');
  await t.page.act(box.querySelector('[data-act="u5-browse"]'));
  assert.equal(box.querySelector('select').value, ''); assert.equal(box.querySelector('.lb5-val').textContent, 'Choose a folder…');
  assert.equal(box.querySelector('.path5-type').hidden, true); assert.equal(box.querySelector('.path5-why').hidden, true);
  assert.equal(t.values().folder, '');
  clean(t);
});

test('when the chooser cannot open, the line to type a path opens with the dashboard’s reason', async () => {
  const t = await load(() => ({available: false, reason: 'The dashboard runs without a display, so no window can be opened.'})); await t.page.open('register');
  const box = t.fld('folder');
  await t.page.act(box.querySelector('[data-act="u5-browse"]'));
  assert.equal(box.querySelector('.path5-type').hidden, false);
  assert.equal(box.querySelector('.path5-why').hidden, false);
  assert.equal(box.querySelector('.path5-why').textContent, 'The dashboard runs without a display, so no window can be opened. Type the path instead.');
  assert.equal(t.page.document.activeElement, box.querySelector('.path5-type input'));
  box.querySelector('.path5-type input').value = '  /lab/typed  ';
  await t.page.act(box.querySelector('[data-act="u5-path"]'));
  assert.equal(t.values().folder, '/lab/typed'); assert.equal(box.querySelector('.path5-type').hidden, true); assert.equal(box.querySelector('.path5-why').hidden, true);
  clean(t);
});

test('a dashboard that has no chooser route (an older one) opens the line too', async () => {
  const t = await load(() => { throw Object.assign(new Error('Not found'), {status: 404}); }); await t.page.open('register');
  const box = t.fld('folder');
  await t.page.act(box.querySelector('[data-act="u5-browse"]'));
  assert.equal(box.querySelector('.path5-type').hidden, false);
  assert.match(box.querySelector('.path5-why').textContent, /Type the path instead\.$/);
});

test('"Type a path" opens and closes the line without asking for the chooser', async () => {
  const t = await load(); await t.page.open('register');
  const box = t.fld('folder'), link = box.querySelector('[data-act="u5-type"]');
  assert.equal(link.textContent, 'Type a path'); assert.equal(box.querySelector('.path5-type').hidden, true);
  await t.page.act(link);
  assert.equal(box.querySelector('.path5-type').hidden, false); assert.equal(link.getAttribute('aria-expanded'), 'true'); assert.equal(box.querySelector('.path5-why').hidden, true);
  await t.page.act(link);
  assert.equal(box.querySelector('.path5-type').hidden, true); assert.equal(link.getAttribute('aria-expanded'), 'false');
  assert.deepEqual(t.posts, []);
  clean(t);
});

test('a local upload server with no folder known shows the placeholder, not an empty row', async () => {
  const t = await load(undefined, (fx) => { fx.servers.servers = []; }); await t.page.go('#/settings/servers'); await t.page.open('server');
  const live = t.page.window.Forms.of(t.$('#u5dialog')); live.form.values.protocol = 'local'; t.page.U.sync(live.root, live.form);
  const box = t.fld('localPath');
  assert.equal(box.querySelector('.lb5-val').textContent, 'Choose a folder…');
  const {rows, groups} = t.list('localPath');
  assert.deepEqual(rows, []); assert.deepEqual(groups, ['No folder listed yet: use Browse…']);
});
