/* What alhazen v3.10.0's dashboard did and this one does again: a session's rig changes and event lines, the question
 * before unsaved edits are left, the choice of what a library upload sends, the command that opens an rsync server's
 * connection, and whether the experiment's alhazen writes the experimenter, age and sex in session.json. */
import test from 'node:test';
import assert from 'node:assert/strict';
import {loadWorkspace, answersFrom, fixture} from './load_workspace.mjs';

const ORIGIN = {machine: 'laptop', changes: [
  {path: 'display.distance_cm', machine: 57, session: 60}, {path: 'devices.reward.port', absent: 'machine', session: 'COM3'},
  {path: 'devices.sync.event_lines.trial_start', machine: 1, session: 2}, {path: 'display.photodiode.events', machine: [], session: ['stim_on']}],
  events: {event_lines: {trial_start: 2, reward: 5}, photodiode_events: ['stim_on', 'stim_off']}};

async function load(change = () => {}, other) {
  const fx = fixture('current'), posts = []; change(fx);
  const page = await loadWorkspace({answer: answersFrom(fx, (path, body) => {
    if (body !== undefined) { posts.push({path, body}); return {ok: true}; }
    if (other) return other(path);
    throw Object.assign(new Error('Not found'), {status: 404});
  })});
  return {page, fx, posts, $: (q) => page.document.querySelector(q), $$: (q) => [...page.document.querySelectorAll(q)]};
}

test('a session record says what its rig changed from the machine’s config, and its event lines', async () => {
  const t = await load((fx) => { for (const s of fx.sessions.sessions) if (s.rig_origin) s.rig_origin = ORIGIN; });
  const html = t.page.B.rigOrigin(ORIGIN);
  assert.match(html, /<dt>Rig changes<\/dt>/); assert.match(html, /<dt>Event lines<\/dt>/);
  assert.ok(html.includes('display.distance_cm: 57 → 60'));
  assert.ok(html.includes('devices.reward.port: not set → COM3'));
  assert.ok(!html.includes('devices.sync.event_lines.trial_start:'), 'an event line is told under Event lines, not twice');
  assert.ok(html.includes('trial_start → 2, reward → 5, photodiode: stim_on, stim_off'));
  const s = t.page.K.sessions.find((x) => x.data && x.data.rig_origin);
  assert.ok(s, 'the session keeps its rig origin');
  assert.ok(t.page.B.sessionSetup(s).includes('display.distance_cm: 57 → 60'), 'the record draws it');
  const none = t.page.B.rigOrigin({machine: 'laptop', changes: [], events: {}});
  assert.match(none, /Nothing/); assert.match(none, /None/);
  assert.equal(t.page.B.rigOrigin(null), '', 'a session of an alhazen that records no origin shows neither line');
});

test('unsaved edits on a page: another page asks first, Stay keeps them, Discard and leave goes', async () => {
  const t = await load(); await t.page.go('#/general');
  const box = t.$('[name="exp-desc"]'); box.value = 'typed, not saved';
  assert.equal(t.page.U.dirty(), true);
  await t.page.go('#/sessions');
  assert.equal(t.page.window.location.hash.split('?')[0], '#/general', 'the page is not left');
  const bar = t.$('.leave5'); assert.ok(bar, 'the question is shown');
  assert.deepEqual([...bar.querySelectorAll('button')].map((b) => b.textContent), ['Stay', 'Discard and leave']);
  bar.dispatchEvent({type: 'click', target: bar.querySelector('[data-leave="stay"]'), stopPropagation() {}});
  assert.equal(t.$('.leave5'), null); assert.equal(t.$('[name="exp-desc"]').value, 'typed, not saved');
  await t.page.go('#/sessions');
  const again = t.$('.leave5');
  again.dispatchEvent({type: 'click', target: again.querySelector('[data-leave="go"]'), stopPropagation() {}}); await t.page.settle();
  assert.equal(t.page.window.location.hash.split('?')[0], '#/sessions');
  assert.equal(t.page.U.dirty(), false);
  assert.deepEqual(t.page.problems(), []);
});

test('a reload or a closed tab is warned of only while something is unsaved', async () => {
  const t = await load(); await t.page.go('#/general');
  const unload = () => { let warned = false; t.page.window.dispatchEvent({type: 'beforeunload', preventDefault() { warned = true; }}); return warned; };
  assert.equal(unload(), false);
  t.$('[name="exp-notes"]').value = 'x';
  assert.equal(unload(), true);
  await t.page.act(t.$('[data-do="meta-save"]'));
  assert.equal(unload(), false, 'saved: nothing to warn of');
});

test('unsaved edits in a dialog: closing it asks first; a dialog nothing was typed in closes', async () => {
  const t = await load(); await t.page.go('#/general');
  await t.page.open('subject'); t.page.close();
  assert.equal(t.page.dialog(), '', 'untouched: closed');
  await t.page.open('subject');
  const live = t.page.window.Forms.of(t.$('#u5dialog'));
  const k = Object.keys(live.form.values)[0]; live.form.values[k] = 'zz9';
  t.page.close();
  assert.ok(t.page.dialog(), 'still open');
  const bar = t.$('#u5dialog .leave5'); assert.ok(bar);
  assert.match(bar.textContent, /unsaved changes in this dialog/);
  bar.dispatchEvent({type: 'click', target: bar.querySelector('[data-leave="go"]'), stopPropagation() {}}); await t.page.settle();
  assert.equal(t.page.dialog(), '');
  assert.deepEqual(t.page.problems(), []);
});

const LIB = (pid) => ({configured: true, connected: true, items: [], uploads: {}, upload: {available: true}, local: {[pid]: {state: 'local'}}, source: {label: 'the lab platform'}});
const PREVIEW = (u) => ({kind: u ? 'folder' : 'commit', commit: 'abc1234def01', changes: 3, changed: ['a.py', 'b.yaml', 'c.md'], files: u ? 14 : 12, bytes: u ? 52000 : 40000, withheld: [{path: 'data/x.csv', reason: 'data'}], tooLarge: false});

test('a library upload chooses between the last commit and the folder with its uncommitted changes', async () => {
  const asked = [];
  const t = await load((fx) => { Object.assign(fx.library, LIB(fx.experiments.projects[0].id)); }, (path) => {
    if (path.startsWith('/api/library/upload')) { asked.push(path); return PREVIEW(/uncommitted=1/.test(path)); }
    throw Object.assign(new Error('Not found'), {status: 404}); });
  await t.page.go('#/general'); await t.page.open('library-upload'); await t.page.settle();
  const html = t.page.dialog();
  assert.ok(html.includes('Last commit (abc1234)'), html.slice(0, 600)); assert.ok(html.includes('Include uncommitted changes'));
  const radios = t.$$('#u5dialog input[name="lib-what"]');
  assert.deepEqual(radios.map((r) => r.value), ['0', '1']); assert.ok(radios[0].checked, 'the last commit is the default');
  radios[0].checked = false; radios[1].checked = true;
  await t.page.act(t.$('#u5dialog [data-do="library-upload"]'));
  assert.deepEqual(t.posts.find((x) => x.path === '/api/library/upload').body.uncommitted, true);
  assert.deepEqual(t.page.problems(), []);
});

test('an rsync server shows the exact command that opens its connection', async () => {
  const cmd = 'ssh -M -S ~/.ssh/alhazen-lab -fN operator@lab.example.org -p 2222';
  const t = await load((fx) => { fx.servers.servers = [{id: 'r1', name: 'Lab', protocol: 'rsync', host: 'lab.example.org', openCommand: cmd}, {id: 's1', name: 'Other', protocol: 'sftp', host: 'o.example.org'}]; });
  await t.page.go('#/settings/servers'); await t.page.settle();
  const all = t.page.document.body.innerHTML;
  assert.ok(all.includes(t.page.K.esc(cmd)), 'the command is on Upload servers');
  assert.equal(all.split('Open the connection once in a terminal').length - 1, 1, 'only for the rsync server');
});

test('Project settings say whether session.json gets the experimenter, age and sex, and say when that is not known', async () => {
  for (const [v, text] of [[true, 'Recorded'], [false, 'kept with each launch only'], [null, 'Not known: open Project settings and save']]) {
    const t = await load((fx) => { for (const p of fx.experiments.projects) { p.records_experimenter = v; p.records_demographics = v; } });
    await t.page.go('#/general');
    const m = t.page.main();
    assert.match(m, /Experimenter in session\.json/);
    assert.ok(m.includes(text), `${v}: ${text}`);
  }
  const t = await load((fx) => { for (const p of fx.experiments.projects) { p.records_experimenter = null; p.records_demographics = null; } });
  const who = {code: '001', age: 30, sex: 'F'};
  const line = t.page.S4.subjectFacts(who, {});
  assert.match(line, /records age and sex is not known: open Project settings and save to ask it/);
  assert.match(t.page.S4.subjectFacts(who, {experimenter: 'SS'}) + line, /age and sex is not known/);
});
