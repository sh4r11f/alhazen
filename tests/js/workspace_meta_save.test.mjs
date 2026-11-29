/* General, About this experiment: what is typed is what is saved, and what a reload reads back. */
import test from 'node:test';
import assert from 'node:assert/strict';
import {loadWorkspace, answersFrom, fixture} from './load_workspace.mjs';

test('About this experiment: type, Save, reload, read back the description and the notes', async () => {
  const fx = fixture('current'), posts = [];
  /* The launcher keeps what it is sent, as workspace.update_meta does. */
  /* Each answer is a fresh copy, as an answer over HTTP is. */
  const table = answersFrom(fx, (path, body) => {
    if (body === undefined) throw Object.assign(new Error('Not found'), {status: 404});
    posts.push({path, body});
    if (path === '/api/manage/meta') { const p = fx.experiments.projects.find((x) => x.id === body.project); p.meta = Object.assign({}, p.meta, body.fields); }
    return {ok: true};
  });
  const answer = (path, body) => structuredClone(table(path, body));
  const page = await loadWorkspace({answer});
  await page.go('#/general');
  const box = (n) => page.document.querySelector(`[name="${n}"]`);
  box('exp-desc').value = 'Dot probe, attention bias';
  box('exp-notes').value = 'Rig 2 only.\nSecond line.';
  await page.act(page.document.querySelector('[data-do="meta-save"]'));
  const sent = posts.find((x) => x.path === '/api/manage/meta');
  assert.deepEqual(sent.body.fields, {description: 'Dot probe, attention bias', notes: 'Rig 2 only.\nSecond line.'});
  /* A second Save in the same page changes one field and keeps the other as it was saved. */
  await page.go('#/sessions'); await page.go('#/general');
  assert.ok(page.main().includes('<textarea name="exp-desc">Dot probe, attention bias</textarea>'), 'the page draws what was saved');
  box('exp-notes').value = 'Rig 3 now.';
  await page.act(page.document.querySelector('[data-do="meta-save"]'));
  assert.deepEqual(posts.filter((x) => x.path === '/api/manage/meta')[1].body.fields, {description: 'Dot probe, attention bias', notes: 'Rig 3 now.'});
  const again = await loadWorkspace({answer});
  await again.go('#/general');
  const read = (n) => again.document.querySelector(`[name="${n}"]`).value;
  assert.equal(read('exp-desc'), 'Dot probe, attention bias');
  assert.equal(read('exp-notes'), 'Rig 3 now.');
});
